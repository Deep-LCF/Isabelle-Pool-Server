(* REPL.ML — the Isabelle/ML side of Isabelle Pool Server's read-only state queries.

   Loaded into every session via the generated wrapper theories
   (server/repl/thys/, see thy_init.py). Every query is a Query_Operation
   (Pure/PIDE/query_operation.ML): the Scala side (Backend_Probes via
   Document_Utils.overlay_query) attaches the registered print function as a
   temporary document OVERLAY on a host command, the function runs against
   that command's result Toplevel.state, and every `writeln_result` becomes
   one instance-tagged RESULT in the host's command_results. No text edit is
   ever made, so the document, rollback chain and command history stay
   untouched. (Until 2026-09-30 the state queries were `ML_val` probe
   commands inserted at the document tip whose replies came back through
   Scala.Fun_Strings channels — a probe leaked into the script whenever its
   reply timed out; see docs/DESIGN_CHOICES.md 1.10 and docs/ISSUES.md
   tracker REPL-1.)

   Registered operations (Scala passes "<name>_query" as the print function):
     isabelle_pool_server_goals         []                  one line per open subgoal
     isabelle_pool_server_in_proof      []                  "1" | "0" (Toplevel.is_proof)
     isabelle_pool_server_local_facts   []                  one line per proof-context fact
     isabelle_pool_server_global_facts  [limit]             one line per global fact, bounded
     isabelle_pool_server_state         []                  rendered proof state, one line per
                                                   chunk; empty outside a proof
     isabelle_pool_server_sledgehammer  [timeout_s, subgoal] every line sledgehammer prints;
                                                   error "Unknown proof context"
                                                   outside a proof; each found
                                                   method is checked (Q1 on its
                                                   subgoal, design A): "method="
                                                   names the first whose own theorem
                                                   holds no sorry; each other is a
                                                   "rests_on_sorry=<names>\t<method>"
                                                   or "unchecked=<line>\t<method>" line
     isabelle_pool_server_mem           []                  "pid=N" (where /proc exists) and
                                                   the Poly/ML statistics, one
                                                   "key=value" line each
     isabelle_pool_server_sledgehammer_fill
                                        [timeout_s, subgoal, max_proofs, provers, isar]
                                                   "subgoals=N", then every line
                                                   sledgehammer prints; an
                                                   "error=..." line instead of raising;
                                                   every fact resting on sorry is
                                                   sledgehammer's `del:`
     isabelle_pool_server_fill_probe    [try0_s, subgoal, nitpick_s]
                                                   "key=value" lines: subgoals, goal,
                                                   shape, split, try0, nitpick
     isabelle_pool_server_fill_check    [timeout_s, text]  the found proof `text` replayed at
                                                   the host on a goal of its own, and
                                                   Isabelle's oracles of the theorem
                                                   it closes (Q1, design A):
                                                   "checked=1|0", "skip_proof=1|0", one
                                                   "oracle=" line per oracle, one
                                                   "rests_on=" line per sorried theorem
                                                   the walk names, and "error=..." when
                                                   the proof failed at its host, or
                                                   when the reading raised ("could not
                                                   be read: ...")
     isabelle_pool_server_fact_records  [statement source]* one line per fact the theory stores;
                                                            then "statement\t<k>\t<names>" per arg
                                                   (Q3, design A): "fact\t<name>\t
                                                   <where>\t<oracles>\t<rests_on>" or
                                                   "failed\t<name>\t<where>\t<error>",
                                                   then "complete\t<n>" (n facts)
   Serves BOTH MCP workflows: the chunk-centric one queries the document tip,
   the LSP-like one hosts sledgehammer on the command at a given line, and the
   fill_sorries job hosts sledgehammer_fill / fill_probe on the command before
   each sorry. *)

signature REPL =
sig
  val open_subgoals: Toplevel.state -> string list
  val local_facts: Toplevel.state -> string list
  val global_facts: Toplevel.state -> int -> string list
  val proof_state: Toplevel.state -> string list
  val sledgehammer_results: int -> int -> Toplevel.state -> string list
  val sledgehammer_fill: int -> int -> int -> string -> bool -> Toplevel.state -> string list
  val fill_probe: int -> int -> int -> Toplevel.state -> string list
  val checked_methods: int -> Toplevel.state -> string list -> (string * (string * string)) list
  val fill_check: int -> string -> Toplevel.state -> string list
  val fact_records: Toplevel.state -> string list
  val goal_names: Toplevel.state -> string list -> string list
  val sorry_fact_override: Proof.state -> Sledgehammer_Fact.fact_override
  val mem_stats: unit -> string list
end;

structure Repl : REPL =
struct

(* YXML -> plain text: strip sendback/break/block markup so callers get plain
   strings (every query applies this before handing lines to Scala). *)
fun clean_string s = XML.content_of (YXML.parse_body s);

(* The sendback (pasteable) texts of a markup string, in order. Sledgehammer marks the
   method of a "Try this:" line with it (sledgehammer_proof_methods.ML:252), so the text
   never carries the preplay suffix such as "(> 1.0 s, timed out)" (REPL-29). *)
fun sendback_texts s =
  let
    fun collect (XML.Elem ((name, _), body)) acc =
          if name = Markup.sendbackN then XML.content_of body :: acc else fold collect body acc
      | collect (XML.Text _) acc = acc
  in rev (fold collect (YXML.parse_body s) []) end;

(* Sledgehammer's own outcome and the first method, as "key=value" lines after the
   printed lines (REPL-29, I-4 part b): "outcome=some|none|timeout|unknown|resources_out",
   "method=<sendback text>", and "preplay=timed_out" when the REPORTED proof's preplay
   timed out (the server still counts it as found, owner 2026-11-15 O4). The flag reads
   the first "Try this:" line that carries the reported method, not any timed-out line:
   with several provers another one's line may have timed out (REPL-37, IR-13e). *)
fun outcome_lines outcome methods printed =
  ["outcome=" ^ Sledgehammer.short_string_of_sledgehammer_outcome outcome] @
  (case methods of
    m :: _ =>
      ["method=" ^ m] @
      (case find_first (fn l => String.isSubstring "Try this:" l andalso String.isSubstring m l)
          printed of
        SOME l => if String.isSubstring "timed out)" l then ["preplay=timed_out"] else []
      | NONE => [])
  | [] => []);

(* === Isabelle's two records: a found proof's own theorem (Q1), the stored facts (Q3) ===

   Design (A) (owner, 2026-11-24: "Adapte A"; the first priority: "stick to the behaviour match
   the Isabelle"). IPS reads the two records Isabelle itself keeps, and builds no third one.
   - A `sorry` is the oracle `skip_proof` in a theorem's derivation (skip_proof.ML:28-29,
     36-42). Isabelle reads what a closed theorem rests on with Thm_Deps.all_oracles
     (thm_deps.ML:23-33), the function behind `thm_oracles` (Pure.thy:1385-1393).
   - Q1, a found proof (a fill row, an interactive suggestion): replayed at its host, it must
     close its goal, and the oracles of the theorem it closes are read. That theorem is the
     one Proof.conclude_goal makes (proof.ML:488-505: Thm.close_derivation, which solves the
     sort constraints, thm.ML:1210-1213; an `instance … sorry` arity enters there) and
     `local_qed` hands to the goal's after_qed (proof.ML:1119-1121). No hypothesis is read:
     an `obtain`ed fact, a case fact or a `subgoal` premise is an assumption, and what its
     rule rests on enters only the enclosing goal or the export (obtain.ML:53-71,
     assumption.ML:150-159), which Q3 reads at the lemma.
   - The host's own goal also holds what the steps before the found proof rest on (an earlier
     `apply`), which is not the found proof's. So the found proof runs on a goal of its own:
     Isabelle's `subgoal` (subgoal.ML:198-239) without its focus, i.e. Proof.internal_goal
     (proof.ML:1233-1235) of exactly the host's subgoals, in the host's context, with the
     host's chained facts (as `subgoal` passes them on). A fill row must close every subgoal
     of its host; an interactive suggestion closes subgoal i (its own `prefer k` runs first,
     and a last `apply m` is followed by `done`: Sledgehammer prints `apply m` for a subgoal
     it closes, sledgehammer_proof_methods.ML:230-232).
   - The replay runs with no parallel proofs (Interactive.setmp_parallel_proofs 0,
     interactive.ML:36-37): a PIDE query runs in an interactive worker (execution.ML:204-213),
     where a `by` would be forked (proof.ML:1347-1357), and a found proof that fails would fail
     only when read. Unforked, it fails at once with Isabelle's own error, in every mode. The
     oracles do not depend on forking; the hypotheses do (goal.ML:112-147), and are not read.
   - Reading joins every proof below the theorem (Thm.proof_body_of, thm.ML:823-842;
     proofterm.ML:274-287, 1998-2013): when the found proof uses a fact whose own proof failed,
     the reading raises, as `thm_oracles` says "Malformed proofs" (thm_deps.ML:38-49): "could not
     be read".
   - Q3, the facts a theory stores (the fill job's final check): the same reading of each one,
     in the last command's state. A theorem with no name is not stored (specification.ML:
     409-410), so an unnamed lemma has no record to read.
   - What rests on sorry is named by a walk of the same derivation (Isabelle has no function
     for it): the nearest named theorem above each `skip_proof` (a stored fact's node carries
     its name, global_theory.ML:327-336; a local fact of the host is named by the serial of its
     closed theorem's node). It never decides a verdict.
   Known limits: one list, client/fill_limits.py (FILL_CHECK_LIMITS). *)

(* the local facts of a proof context, not the theory's *)
fun local_facts thy ctxt =
  Facts.dest_static false [Global_Theory.facts_of thy] (Proof_Context.facts_of ctxt);

(* a theory fact's name without its theory's prefix *)
fun short_name thy name =
  the_default name (try (unprefix (Context.theory_base_name thy ^ Long_Name.separator)) name);

fun first_line exn =
  (case split_lines (XML.content_of (YXML.parse_body (Runtime.exn_message exn))) of
    l :: _ => translate_string (fn "\t" => " " | c => c) l
  | [] => "failed");

fun span_name span =
  (case Command_Span.kind span of Command_Span.Command_Span {name, ...} => name | _ => "");

fun parse_span thy = Outer_Syntax.parse_span thy (fn () => {skip_theory = false, theory = thy});

val skip_proof_oracle = \<^oracle_name>\<open>skip_proof\<close>;

(* The oracles below theorems (every one, IPS_Strict.walker's traversal, memoised by serial for
   the call) and the nearest named theorem above each `skip_proof`; `names`: names of unnamed
   nodes by serial; `own`: a stored fact's own name, so its node names what is below it *)
fun oracle_walker (names: string Inttab.table) =
  let
    val cache = Unsynchronized.ref (Inttab.empty: (string list * string list) Inttab.table);
    fun name_of (i, node) =
      (case #1 (Proofterm.thm_node_name node) of "" => Inttab.lookup names i | n => SOME n);
    fun add own t (os, ns) =
      let
        val (os', ns') = of_node t;
        val named =
          if not (member (op =) os' skip_proof_oracle) then []
          else (case name_of t of SOME n => if SOME n = own then ns' else [n] | NONE => ns');
      in (union (op =) os' os, union (op =) named ns) end
    and of_parts own (oracles, thms) =
      (Proofterm.join_thms thms;
       fold (add own) thms (distinct (op =) (map (#1 o #1) oracles), []))
    and of_node (i, node) =
      (case Inttab.lookup (! cache) i of
        SOME r => r
      | NONE =>
          let
            val Proofterm.PBody {oracles, thms, ...} = Future.join (Proofterm.thm_node_body node);
            val r = of_parts NONE (oracles, thms);
          in cache := Inttab.update (i, r) (! cache); r end);
  in
    fn own => fn ths =>
      fold (fn th => fn (os, ns) =>
        let
          val Proofterm.PBody {oracles, thms, ...} = Thm.proof_body_of th;
          val (os', ns') = of_parts own (oracles, thms);
        in (union (op =) os' os, union (op =) ns' ns) end) ths ([], [])
  end;

(* the host's local facts by the serial of their closed theorem's node: the one unnamed node of
   the fact's own derivation (Proof.conclude_goal closes the goal, then Goal.conclude adds
   Pure.protectD, proof.ML:500-501; a local fact's node has no name, thm.ML:1210-1213); a fact
   whose proof failed is left out *)
fun local_names thy ctxt =
  fold (fn (name, ths) =>
    if Long_Name.base_name name = Auto_Bind.thisN then I
    else fold (fn th =>
      (case Exn.result (Thm.proof_body_of o Thm.transfer thy) th of
        Exn.Res (Proofterm.PBody {thms, ...}) =>
          (case filter (fn (_, node) => #1 (Proofterm.thm_node_name node) = "") thms of
            [(i, _)] => Inttab.default (i, Long_Name.base_name name)
          | _ => I)
      | Exn.Exn _ => I)) ths) (local_facts thy ctxt) Inttab.empty;

(* Q1: the found proof `text` at host state `st` on a goal of its own (`whole`: every subgoal of
   the host, as a fill row must close them; else subgoal `i`): the theorems it closes *)
fun own_theorems whole i text st =
  let
    val thy = Proof_Context.theory_of (Toplevel.context_of st);
    val keywords = Thy_Header.get_keywords thy;
    fun spans_of s =
      Token.explode keywords Position.none s
      |> Outer_Syntax.parse_spans (Keyword.command_kind keywords)
      |> filter_out Command_Span.is_ignored;
    (* Sledgehammer's apply-style line is `using <facts> prefer i apply <method>`
       (sledgehammer_proof_methods.ML:230-245): its leading `using` and `prefer` run at the host,
       so `prefer i` sees every subgoal there; the goal of its own is then subgoal 1 (ROW8-1) *)
    val (lead, body) =
      chop_prefix (fn s => member (op =) ["using", "prefer"] (span_name s)) (spans_of text);
    val prefers = filter (fn s => span_name s = "prefer") lead;
    val _ = if null body then error "no proof text" else ();
    val body' =
      if not whole andalso span_name (List.last body) = "apply" then body @ spans_of "done"
      else body;
    val result = Unsynchronized.ref (NONE: thm list option);
    fun own_goal pst =
      let
        val {context = ctxt, facts, goal} = Proof.raw_goal pst;
        val n = Thm.nprems_of goal;
        val k = if null prefers then i else 1;
        val props =
          if whole then Thm.prems_of goal
          else if 1 <= k andalso k <= n then [Logic.nth_prem (k, Thm.prop_of goal)]
          else error ("No subgoal " ^ string_of_int k);
        val _ = if null props then error "no goal to prove" else ();
        val mode =
          if exists Term.is_schematic props then Proof_Context.mode_schematic
          else Proof_Context.get_mode ctxt;
        fun after_qed (_, results) = (result := SOME (flat results); I);
      in
        pst
        |> Proof.enter_forward
        |> Proof.using_facts []
        |> Proof.begin_block
        |> Proof.internal_goal (K (K ())) mode true "ips_check" NONE after_qed [] []
          [(Binding.empty_atts, map (rpair []) props)]
        |> #2
        |> Proof.using_facts facts
      end;
    fun run span = Toplevel.command_exception (parse_span thy (Command_Span.content span));
    val st1 =
      Toplevel.command_exception (Toplevel.proof Proof.enter_backward Toplevel.empty) st
      |> fold run lead;
    val _ =
      Interactive.setmp_parallel_proofs 0
        (fold run body' o Toplevel.command_exception (Toplevel.proof own_goal Toplevel.empty)) st1;
  in
    (case ! result of
      SOME ths => map Thm.solve_constraints ths
    | NONE => error "the proof does not close its goal")
  end;

datatype reading =
  Read of {skip_proof: bool, oracles: string list, rests_on: string list}
| Not_closed of string  (* the found proof failed at its host: Isabelle's line *)
| Unreadable of string;  (* the reading raised: a used fact whose own proof failed *)

(* Q1 within `timeout`: Isabelle's oracles of the found proof's own theorems
   (Thm_Deps.all_oracles); what rests on sorry is named only when `skip_proof` is there *)
fun row_reading timeout whole i text st =
  let
    val deadline = Time.now () + timeout;
    fun within f x =
      let val left = deadline - Time.now () in
        if Timeout.ignored left then error "no time was left" else Timeout.apply left f x
      end;
  in
    (case Exn.result (within (own_theorems whole i text)) st of
      Exn.Exn exn => Not_closed (first_line exn)
    | Exn.Res ths =>
        (case Exn.result (within (fn () =>
            let
              val thy = Proof_Context.theory_of (Toplevel.context_of st);
              val oracles = map (#1 o #1) (Thm_Deps.all_oracles ths);
              val skip = member (op =) oracles skip_proof_oracle;
              val rests_on =
                if not skip then []
                else
                  #2 (oracle_walker (local_names thy (Toplevel.context_of st)) NONE ths)
                  |> map (fn n => if Long_Name.is_qualified n then short_name thy n else n)
                  |> sort_strings;
            in
              Read {skip_proof = skip, oracles = sort_strings (distinct (op =)
                (map Long_Name.base_name oracles)), rests_on = rests_on}
            end)) () of
          Exn.Exn exn => Unreadable (first_line exn)
        | Exn.Res r => r))
  end;

fun bit b = if b then "1" else "0";

(* the fill job's check of one found text (query isabelle_pool_server_fill_check), one line per
   field of the Scala JSON (Document_Utils.fill_check_at_command_json) *)
fun fill_check timeout_s text st =
  if not (Toplevel.is_proof st) then ["checked=0", "error=Unknown proof context"]
  else
    (case row_reading (Time.fromSeconds timeout_s) true 1 text st of
      Read {skip_proof, oracles, rests_on} =>
        ["checked=1", "skip_proof=" ^ bit skip_proof] @ map (prefix "oracle=") oracles @
          map (prefix "rests_on=") rests_on
    | Not_closed msg => ["checked=0", "error=" ^ msg]
    | Unreadable msg => ["checked=1", "skip_proof=0", "error=could not be read: " ^ msg]);

(* The interactive check (CONTRACT §4; owner, ii = (a)): each method Sledgehammer found, Q1 on
   subgoal `i` of the host, within 10 s in all (the overlay budget's grace is at least 30 s):
   ("clean", "") when its own theorem holds no `skip_proof` (offered); ("rests_on_sorry", the names
   the walk gives, comma-separated, possibly none); ("unchecked", Isabelle's line: it did not close
   its subgoal, or its reading raised) *)
fun checked_methods i st methods =
  let
    val deadline = Time.now () + Time.fromSeconds 10;
    fun check m =
      (case row_reading (deadline - Time.now ()) false i m st of
        Read {skip_proof = false, ...} => ("clean", "")
      | Read {rests_on, ...} => ("rests_on_sorry", commas rests_on)
      | Not_closed msg => ("unchecked", msg)
      | Unreadable msg => ("unchecked", "could not be read: " ^ msg));
  in map (fn m => (m, check m)) (distinct (op =) methods) end;

(* "method=" (and "preplay=") for the first method offered; a "rests_on_sorry=<names>\t<method>"
   or "unchecked=<reason>\t<method>" line for each other *)
fun checked_outcome_lines outcome i st methods printed =
  let
    val checked = checked_methods i st methods;
    val clean = map #1 (filter (fn (_, (k, _)) => k = "clean") checked);
    val others = checked |> map_filter (fn (m, (k, why)) =>
      if k = "clean" then NONE else SOME (k ^ "=" ^ why ^ "\t" ^ m));
  in outcome_lines outcome clean printed @ others end;

(* Q3 (query isabelle_pool_server_fact_records): Isabelle's record of every fact the theory
   stores itself, concealed ones left out (a statement's fact is never concealed), read in state
   `st`, one walk for all (shared memo). One line per fact, tab-separated: "fact", its name,
   where its name was bound (a command id and offsets under PIDE, a line here), its oracles and
   the sorried theorems the walk names (comma-separated, short names); or "failed", its name,
   where, and the error of a proof it rests on that failed. Clean facts are listed too; the last
   line "complete\t<n>" says the list is whole (n facts) *)
fun fact_records st =
  let
    val thy = Proof_Context.theory_of (Toplevel.context_of st);
    val facts = Global_Theory.facts_of thy;
    val walk = oracle_walker Inttab.empty;
    fun where_ name =
      (case try (Name_Space.the_entry (Facts.space_of facts)) name of
        SOME entry =>
          Position.properties_of (Name_Space.entry_pos entry)
          |> filter (fn (k, _) => member (op =) ["id", "line", "offset", "end_offset"] k)
          |> map (fn (k, v) => k ^ ":" ^ v) |> space_implode ";"
      | NONE => "");
    fun record (name, ths) =
      (case Exn.result (walk (SOME name)) (map (Thm.transfer thy) ths) of
        Exn.Res (os, ns) =>
          space_implode "\t" ["fact", name, where_ name,
            space_implode "," (sort_strings (distinct (op =) (map Long_Name.base_name os))),
            space_implode "," (sort_strings (map (short_name thy) ns))]
      | Exn.Exn exn =>
          space_implode "\t" ["failed", name, where_ name, translate_string
            (fn "\t" => " " | c => c) (first_line exn)]);
    val records =
      Facts.dest_static false (map Global_Theory.facts_of (Theory.parents_of thy)) facts
      |> map record;
  in records @ ["complete\t" ^ string_of_int (length records)] end;

(* the names each statement source binds, read with Isabelle's own statement grammar
   (IPS_Strict.goal_names): one line "statement\t<k>\t<names, comma-separated>" per source,
   so a lemma whose proof failed is still called by its name (seventh round D4) *)
fun goal_names st srcs =
  let val thy = Proof_Context.theory_of (Toplevel.context_of st) in
    map_index (fn (k, src) =>
      "statement\t" ^ string_of_int k ^ "\t" ^
        space_implode "," (the_default [] (try (IPS_Strict.goal_names thy) src))) srcs
  end;

(* the facts sledgehammer is told to leave out (`del:`; E4 part 2, no solver time on a proof the
   job could not use): the theory's own facts and the proof's local facts whose record holds
   `skip_proof` (one walk for all), but `this`; a fact whose proof failed is left in. A target the
   job proved still holds its `sorry` in the job's document, so a proof that uses it reads
   skip_proof anyway: every sorried fact is left out (design A) *)
fun sorry_fact_override bwd_state =
  let
    val ctxt = Proof.context_of bwd_state;
    val thy = Proof.theory_of bwd_state;
    val walk = oracle_walker Inttab.empty NONE;
    fun rests ths =
      (case Exn.result walk (map (Thm.transfer thy) ths) of
        Exn.Res (oracles, _) => member (op =) oracles skip_proof_oracle
      | Exn.Exn _ => false);
    fun wanted (name, ths) =
      let val base = Long_Name.base_name name in
        base <> Auto_Bind.thisN andalso rests ths andalso
        can (Proof_Context.get_fact ctxt) (Facts.named name)
      end;
    val del = map (fn (name, _) => (Facts.named name, [])) (filter wanted
      (IPS_Strict.own_facts thy @ local_facts thy ctxt));
  in {add = [], del = del, only = false} end;

(* === Open subgoals === *)

fun open_subgoals state =
  if Toplevel.is_proof state then
    let
      val proof = Toplevel.proof_of state;
      val {context, goal, ...} = Proof.raw_goal proof;
      val num_goals = goal |> Thm.prop_of |> Logic.strip_horn |> #1 |> length;
      val pretty_goals = if num_goals > 0 then Goal_Display.pretty_goals context goal else [];
    in
      List.map (clean_string o Pretty.string_of) pretty_goals
    end
  else
    [];

(* === Local facts (facts visible in the proof context) === *)

fun pretty_local_facts verbose ctxt =
  let
    val facts = Proof_Context.facts_of ctxt;
    val props = map #1 (Facts.props facts);
    val local_facts =
      (if null props then [] else [("<unnamed>", props)]) @
      Facts.dest_static verbose [Global_Theory.facts_of (Proof_Context.theory_of ctxt)] facts;
  in
    if null local_facts then []
    else
      map #1 (sort_by (#1 o #2) (map (`(Proof_Context.pretty_fact ctxt)) local_facts))
      |> List.map (clean_string o Pretty.string_of)
  end;

fun local_facts state =
  if Toplevel.is_proof state then
    state |> Toplevel.proof_of |> Proof.context_of |> pretty_local_facts true
  else
    [];

(* === Global facts of the current theory, bounded by `limit` === *)

fun global_facts state limit =
  if not (Toplevel.is_toplevel state) then  (* at theory level too, not only in a proof (G4) *)
    let
      val ctxt = Toplevel.context_of state;
      val thy = Proof_Context.theory_of ctxt;
      val global_facts = Global_Theory.facts_of thy;

      (* A-17 (REPL-32): the theory's OWN facts first (those not in its parents' fact
         tables), then ancestors up to the limit. A plain fold met ancestors first, so a
         small limit could leave out every fact of the current theory. *)
      val own =
        Facts.dest_static false (map Global_Theory.facts_of (Theory.parents_of thy)) global_facts;
      val own_names = Symtab.make_set (map #1 own);

      fun collect_facts (name, thms) (count, acc) =
        if count >= limit orelse Symtab.defined own_names name then (count, acc)
        else (count + 1, (name, thms) :: acc);

      val (_, ancestors) = Facts.fold_static collect_facts global_facts (length own, []);
      val limited_facts = take limit own @ sort_by #1 ancestors;
    in
      limited_facts
      |> map (Proof_Context.pretty_fact ctxt)
      |> List.map (clean_string o Pretty.string_of)
    end
  else
    [];

(* === Rendered proof state (what jEdit's Output panel shows) === *)

fun proof_state state =
  if Toplevel.is_proof state then
    Toplevel.pretty_state state |> List.map (clean_string o Pretty.string_of)
  else
    [];

(* === Sledgehammer on subgoal `i` with an Isabelle-level budget of `timeout_s`
   seconds. Collects every line sledgehammer would normally print (e.g. "metis
   found a proof...", "Try this: by (metis ...)", "No proof found") via the
   output callback — the return value of run_sledgehammer is "" on success.
   Proof.enter_backward normalizes Forward ("state")-mode proof states (the
   state after an initial `proof (method)`), which run_sledgehammer rejects
   (Proof.assert_backward in sledgehammer.ML) — safe here because the query is
   read-only. Runs SYNCHRONOUSLY in the print task; the Scala overlay bracket
   bounds the wait and removes the overlay (cancelling the task) on expiry.
   Raises "Unknown proof context" outside a proof. === *)

fun sledgehammer_results timeout_s i state =
  (case try Toplevel.proof_of state of
    NONE => error "Unknown proof context"
  | SOME proof_state =>
      let
        val bwd_state = Proof.enter_backward proof_state;
        val ctxt = Proof.context_of bwd_state;
        val thy = Proof_Context.theory_of ctxt;
        (* default_params takes a theory; "timeout" is the Isabelle-level budget
           in seconds. ("blocking", _) was removed in recent Isabelle. *)
        val params = Sledgehammer_Commands.default_params thy
          [("timeout", string_of_int timeout_s)];
        val collected = Unsynchronized.ref ([] : string list);
        val methods = Unsynchronized.ref ([] : string list);
        fun on_output s =
          (collected := ! collected @ [clean_string s]; methods := ! methods @ sendback_texts s);
        val (_, (outcome, message)) =
          Sledgehammer.run_sledgehammer params Sledgehammer_Prover.Normal
            (SOME on_output) i Sledgehammer_Fact.no_fact_override bwd_state;
        val extra = if message = "" then [] else [clean_string message];
        val printed = ! collected @ extra;
      in printed @ checked_outcome_lines outcome i state (! methods) printed end);

(* === Sledgehammer for the server-side `fill_sorries` job (plan 2026-10-18 §1.1):
   like sledgehammer_results, hosted on the command BEFORE a `sorry`, but with
   `max_proofs` (1 = stop as soon as one proof is in; provers run concurrently,
   so a second "Try this" line may still arrive — the server takes the first)
   and an optional space-separated
   `provers` list passed through to default_params, and a first line
   "subgoals=N" (N = premises of the goal the sorry would close) so the server
   knows how many subgoals to attack. Outside a proof, or for a subgoal index
   beyond N, it answers "subgoals=0"/"subgoals=N" plus an "error=..." line
   instead of raising, so the server reports `error` rather than a timeout.
   Every fact resting on sorry is left out (`del:`, FILL2-10: no solver time on a proof the
   job could not use). === *)

fun sledgehammer_fill timeout_s i max_proofs provers isar state =
  (case try Toplevel.proof_of state of
    NONE => ["subgoals=0", "error=Unknown proof context"]
  | SOME proof_state =>
      let
        val bwd_state = Proof.enter_backward proof_state;
        val n = Thm.nprems_of (#goal (Proof.goal bwd_state));
      in
        if i < 1 orelse i > n then
          ["subgoals=" ^ string_of_int n, "error=No subgoal " ^ string_of_int i]
        else
          let
            val ctxt = Proof.context_of bwd_state;
            val thy = Proof_Context.theory_of ctxt;
            (* isar: a second, structured attempt for the fill job (2026-11-10) --
               the default "smart" setting never produced an Isar proof in 921
               fills, so when the one-liner fails the job asks explicitly. *)
            val extra =
              [("timeout", string_of_int timeout_s), ("max_proofs", string_of_int max_proofs)] @
              (if provers = "" then [] else [("provers", provers)]) @
              (if isar then [("isar_proofs", "true"), ("compress", "10")] else []);
            val params = Sledgehammer_Commands.default_params thy extra;
            val collected = Unsynchronized.ref ([] : string list);
            val methods = Unsynchronized.ref ([] : string list);
            fun on_output s =
              (collected := ! collected @ [clean_string s]; methods := ! methods @ sendback_texts s);
            val (_, (outcome, message)) =
              Sledgehammer.run_sledgehammer params Sledgehammer_Prover.Normal
                (SOME on_output) i (sorry_fact_override bwd_state) bwd_state;
            val extra_lines = if message = "" then [] else [clean_string message];
            val printed = ! collected @ extra_lines;
          in ("subgoals=" ^ string_of_int n) :: (printed @ outcome_lines outcome (! methods) printed) end
      end);

(* === Probe before the hammer, for the fill job (2026-11-10): one "key=value"
   line each -- "subgoals=N"; "goal=<subgoal i, one line>"; "shape=conj|all|imp|
   iff|ball|atom" (the top connective of the conclusion, for mechanical
   splitting with `intro conjI impI allI ballI iffI`) and "split=K" (the number
   of leaves that intro step leaves); "try0=<command>|none" (Isabelle's try0
   schedule -- simp, auto, blast, fastforce, force, linarith, presburger, ... --
   with try0_s per method; a found command closes every remaining goal, so it
   is a complete replacement for the sorry); and, only when try0 failed and
   nitpick_s > 0, "nitpick=genuine|quasi_genuine|potential|none|unknown[:text]"
   on subgoal i. Outside a proof: "subgoals=0" + "error=...". === *)

fun shape_of t =
  (case t of
    Const ("HOL.conj", _) $ _ $ _ => "conj"
  | Const ("HOL.All", _) $ _ => "all"
  | Const ("HOL.implies", _) $ _ $ _ => "imp"
  | Const ("HOL.eq", Type ("fun", [Type ("HOL.bool", []), _])) $ _ $ _ => "iff"
  | Const ("Set.Ball", _) $ _ $ _ => "ball"
  | _ => "atom");

fun split_leaves t =
  (case t of
    Const ("HOL.conj", _) $ a $ b => split_leaves a + split_leaves b
  | Const ("HOL.All", _) $ Abs (_, _, body) => split_leaves body
  | Const ("HOL.implies", _) $ _ $ b => split_leaves b
  | Const ("HOL.eq", Type ("fun", [Type ("HOL.bool", []), _])) $ a $ b => split_leaves b + split_leaves a
  | Const ("Set.Ball", _) $ _ $ Abs (_, _, body) => split_leaves body
  | _ => 1);

val one_line = String.translate (fn #"\n" => " " | c => str c);

(* try0 reports the fastest method that made progress; only a method whose
   resulting state has no goal left is a complete replacement for the sorry *)
fun try0_line timeout_s st =
  let
    fun closes {state, ...} = Thm.nprems_of (#goal (Proof.goal state)) = 0;
    val results = (case try (Try0.try0 (SOME (Time.fromSeconds timeout_s)) Try0.empty_facts) st of
      SOME rs => rs | NONE => []);
  in
    (case List.find closes results of
      SOME {command, ...} => "try0=" ^ one_line (clean_string command)
    | NONE => "try0=none")
  end;

fun nitpick_line timeout_s i bwd_state =
  let
    val thy = Proof_Context.theory_of (Proof.context_of bwd_state);
    val params = Nitpick_Commands.default_params thy
      [("timeout", string_of_int timeout_s), ("verbose", "false"), ("debug", "false"),
       ("show_all", "false"), ("max_threads", "1")];
    val cut = fn s => if size s > 400 then String.substring (s, 0, 400) ^ "..." else s;
  in
    (case try (Nitpick.pick_nits_in_subgoal bwd_state params Nitpick.Normal i) 0 of
      SOME (outcome, msgs) =>
        "nitpick=" ^ outcome ^
        (case msgs of [] => "" | m :: _ => ":" ^ cut (one_line (clean_string m)))
    | NONE => "nitpick=error")
  end;

fun fill_probe try0_s i nitpick_s state =
  (case try Toplevel.proof_of state of
    NONE => ["subgoals=0", "error=Unknown proof context"]
  | SOME proof_state =>
      let
        val bwd_state = Proof.enter_backward proof_state;
        val goal = #goal (Proof.goal bwd_state);
        val n = Thm.nprems_of goal;
      in
        if i < 1 orelse i > n then
          ["subgoals=" ^ string_of_int n, "error=No subgoal " ^ string_of_int i]
        else
          let
            val ctxt = Proof.context_of bwd_state;
            val prem = Logic.nth_prem (i, Thm.prop_of goal);
            val concl0 = Logic.strip_imp_concl prem;
            val concl = (case try HOLogic.dest_Trueprop concl0 of SOME c => c | NONE => concl0);
            val goal_s = one_line (clean_string (Pretty.string_of (Syntax.pretty_term ctxt prem)));
            val t0 = try0_line try0_s bwd_state;
            val nit =
              if nitpick_s > 0 andalso t0 = "try0=none" then [nitpick_line nitpick_s i bwd_state] else [];
          in
            ["subgoals=" ^ string_of_int n, "goal=" ^ goal_s, "shape=" ^ shape_of concl,
             "split=" ^ string_of_int (split_leaves concl), t0] @ nit
          end
      end);

(* === Memory facts of THIS ML process, one "key=value" line each: its OS pid
   and the Poly/ML runtime statistics (size_heap, size_heap_free_last_GC,
   size_heap_free_last_full_GC, ...; the same source Isabelle's own
   ML_Statistics monitor reads). The server maps the pid to the process's
   resident size in /proc; the heap figures come straight from the runtime.
   The pid is read from /proc/self: PolyML.ml_pid and Posix are hidden from
   user-level ML by the sanitized name space (only Pure's bootstrap sees
   them), while readLink on /proc/self is not. Where /proc is absent (a
   non-Linux host) the pid line is simply omitted. === *)

fun mem_stats () =
  let
    fun proc_stat_pid () =
      hd (String.tokens Char.isSpace (File.read (Path.explode "/proc/self/stat")));
    val pid_lines =
      (case try OS.FileSys.readLink "/proc/self" of
        SOME pid => ["pid=" ^ pid]
      | NONE =>
          (case try proc_stat_pid () of
            SOME pid => ["pid=" ^ pid]
          | NONE => []));
  in pid_lines @ map (fn (k, v) => k ^ "=" ^ v) (ML_Statistics.get ()) end;

end;

(* === Query_Operation registrations ===

   Registered when this file is loaded (the wrapper's ML_file), so every
   session — draft-wrapper and (Stage 3) heap-backed alike — has them. One
   `writeln_result` per line: each call is a separate instance-tagged RESULT,
   which the Scala side collects into a List[String] in order (a single
   `writelns_result` would glue every line into one result body). The print
   function receives the HOST command's result state, i.e. the current
   toplevel state when hosted on the document's last command. *)

val _ =
  Query_Operation.register {name = "isabelle_pool_server_goals", pri = 0}
    (fn {state = st, writeln_result, ...} =>
      List.app writeln_result (Repl.open_subgoals st));

val _ =
  Query_Operation.register {name = "isabelle_pool_server_in_proof", pri = 0}
    (fn {state = st, writeln_result, ...} =>
      writeln_result (if Toplevel.is_proof st then "1" else "0"));

val _ =
  Query_Operation.register {name = "isabelle_pool_server_local_facts", pri = 0}
    (fn {state = st, writeln_result, ...} =>
      List.app writeln_result (Repl.local_facts st));

val _ =
  Query_Operation.register {name = "isabelle_pool_server_global_facts", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val limit =
          (case args of
            a :: _ => the_default 100 (Int.fromString a)
          | [] => 100);
      in List.app writeln_result (Repl.global_facts st limit) end);

val _ =
  Query_Operation.register {name = "isabelle_pool_server_state", pri = 0}
    (fn {state = st, writeln_result, ...} =>
      List.app writeln_result (Repl.proof_state st));

val _ =
  Query_Operation.register {name = "isabelle_pool_server_sledgehammer", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val timeout_s = the_default 30 (Int.fromString (nth args 0));
        val i = the_default 1 (Int.fromString (nth args 1));
      in List.app writeln_result (Repl.sledgehammer_results timeout_s i st) end);

val _ =
  Query_Operation.register {name = "isabelle_pool_server_mem", pri = 0}
    (fn {writeln_result, ...} => List.app writeln_result (Repl.mem_stats ()));

val _ =
  Query_Operation.register {name = "isabelle_pool_server_sledgehammer_fill", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val timeout_s = the_default 30 (Int.fromString (nth args 0));
        val i = the_default 1 (Int.fromString (nth args 1));
        val max_proofs = the_default 1 (Int.fromString (nth args 2));
        val provers = (case drop 3 args of [] => "" | p :: _ => p);
        val isar = (case drop 4 args of [] => false | f :: _ => f = "1");
      in List.app writeln_result (Repl.sledgehammer_fill timeout_s i max_proofs provers isar st) end);

val _ =
  Query_Operation.register {name = "isabelle_pool_server_fill_check", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val timeout_s = the_default 30 (Int.fromString (nth args 0));
        val text = (case drop 1 args of [] => "" | t :: _ => t);
      in List.app writeln_result (Repl.fill_check timeout_s text st) end);

val _ =
  Query_Operation.register {name = "isabelle_pool_server_fact_records", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      List.app writeln_result (Repl.fact_records st @ Repl.goal_names st args));

val _ =
  Query_Operation.register {name = "isabelle_pool_server_fill_probe", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val try0_s = the_default 5 (Int.fromString (nth args 0));
        val i = the_default 1 (Int.fromString (nth args 1));
        val nitpick_s = the_default 0 (Int.fromString (nth args 2));
      in List.app writeln_result (Repl.fill_probe try0_s i nitpick_s st) end);

(* U16 (SRV-33): the strict door and the oracle walk of a step (IPS_Strict.ML, loaded by the
   wrapper theory before this file). `strict_before` runs on the command before a step (args:
   strict flag, the step's text, the step's token): in the strict mode the door findings of
   the text, refused before anything runs; it keeps the names of the facts the theory holds
   under the token, in the prover (IR-37). `strict_after` runs on the step's last command
   (args: strict flag, the door text, the token).
   Its door text is the step's own commands as PIDE parsed them, or the whole node for a
   document (round 3 review IR-19), so the door, the `unnamed` and `sorry` flags agree with
   what Isabelle ran. It reports the door findings (strict), the flags, the facts the step
   added that rest on an oracle (`oracle` rows) or whose proof, or a proof they use, failed
   (`failed` rows: the walk does not raise, IR-21), and in the permissive mode, for an
   unnamed goal, whether the theory holds a fact resting on `sorry` or on a failed proof
   (O13). One line per item, tab-separated. *)

fun ips_strict_theory st = Proof_Context.theory_of (Toplevel.context_of st);
fun ips_flag args i = (case drop i args of x :: _ => x = "1" | [] => false);
fun ips_arg args i = (case drop i args of x :: _ => x | [] => "");
fun ips_bit b = if b then "1" else "0";

val _ =
  Query_Operation.register {name = "isabelle_pool_server_strict_before", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val thy = ips_strict_theory st;
        val findings =
          if ips_flag args 0
          then IPS_Strict.step_findings (Thy_Header.get_keywords thy)
            (IPS_Strict.text_tokens thy (ips_arg args 1))
          else [];
      in
        List.app (fn f => writeln_result ("finding\t" ^ f)) findings;
        if ips_arg args 2 <> "" then IPS_Strict.remember (ips_arg args 2) thy else ()
      end);

val _ =
  Query_Operation.register {name = "isabelle_pool_server_strict_after", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val thy = ips_strict_theory st;
        val strict = ips_flag args 0;
        val keywords = Thy_Header.get_keywords thy;
        val toks = IPS_Strict.text_tokens thy (ips_arg args 1);
        val findings = if strict then IPS_Strict.step_findings keywords toks else [];
        val unnamed = not (null (IPS_Strict.unnamed_goals keywords toks));
        val rows = IPS_Strict.new_fact_rows thy (IPS_Strict.recall (ips_arg args 2));
        fun row (name, IPS_Strict.Oracles os) = "oracle\t" ^ name ^ "\t" ^ commas os
          | row (name, IPS_Strict.Failed msg) =
              "failed\t" ^ name ^ "\t" ^ translate_string (fn "\t" => " " | c => c) msg;
      in
        List.app (fn f => writeln_result ("finding\t" ^ f)) findings;
        writeln_result ("unnamed\t" ^ ips_bit unnamed);
        writeln_result ("sorry\t" ^ ips_bit (IPS_Strict.has_sorry_command toks));
        List.app (writeln_result o row) rows;
        if not strict andalso unnamed
        then writeln_result ("theory_sorry\t" ^ ips_bit (IPS_Strict.rests_on_sorry thy))
        else ()
      end);

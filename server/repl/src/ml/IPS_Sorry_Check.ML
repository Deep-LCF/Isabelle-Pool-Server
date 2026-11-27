(* IPS_Sorry_Check.ML — the sorry check: what a found proof's own theorem rests on (Q1), and what
   each fact a theory stores rests on (Q3), read from Isabelle's own records. The interactive
   Sledgehammer offers only the methods checked_methods finds clean (checked_outcome_lines), and
   the fill job's Sledgehammer leaves out the facts sorry_fact_override names (IPS_Sledgehammer.ML).

   Queries (run as IPS_State_Queries.ML describes):
     isabelle_pool_server_fill_check    [timeout_s, text]  the found proof `text` replayed at
                                                   the host on a goal of its own, and
                                                   Isabelle's oracles of the theorem
                                                   it closes (Q1):
                                                   "checked=1|0", "skip_proof=1|0", one
                                                   "oracle=" line per oracle, one
                                                   "rests_on=" line per sorried theorem
                                                   the walk names, and "error=..." when
                                                   the proof failed at its host, or
                                                   when the reading raised ("could not
                                                   be read: ...")
     isabelle_pool_server_fact_records  [statement source]* one line per fact the theory stores;
                                                            then "statement\t<k>\t<names>" per arg
                                                   (Q3): "fact\t<name>\t
                                                   <where>\t<oracles>\t<rests_on>" or
                                                   "failed\t<name>\t<where>\t<error>",
                                                   then "complete\t<n>" (n facts) *)

signature IPS_SORRY_CHECK =
sig
  val checked_methods: int -> Toplevel.state -> string list -> (string * (string * string)) list
  val checked_outcome_lines: Sledgehammer.sledgehammer_outcome -> int -> Toplevel.state ->
    string list -> string list -> string list
  val fill_check: int -> string -> Toplevel.state -> string list
  val fact_records: Toplevel.state -> string list
  val goal_names: Toplevel.state -> string list -> string list
  val sorry_fact_override: Proof.state -> Sledgehammer_Fact.fact_override
end;

structure IPS_Sorry_Check : IPS_SORRY_CHECK =
struct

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
  in IPS_Text.outcome_lines outcome clean printed @ others end;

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

end;

(* === Query_Operation registrations (as IPS_State_Queries.ML describes them) === *)

val _ =
  Query_Operation.register {name = "isabelle_pool_server_fill_check", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val timeout_s = the_default 30 (Int.fromString (nth args 0));
        val text = (case drop 1 args of [] => "" | t :: _ => t);
      in List.app writeln_result (IPS_Sorry_Check.fill_check timeout_s text st) end);

val _ =
  Query_Operation.register {name = "isabelle_pool_server_fact_records", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      List.app writeln_result (IPS_Sorry_Check.fact_records st @ IPS_Sorry_Check.goal_names st args));

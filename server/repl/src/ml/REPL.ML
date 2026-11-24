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
                                        [timeout_s, subgoal, max_proofs, provers, isar, keep]
                                                   "subgoals=N", then every line
                                                   sledgehammer prints; an
                                                   "error=..." line instead of raising;
                                                   the facts resting on sorry, but
                                                   `keep`, are sledgehammer's `del:`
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
     isabelle_pool_server_fact_records  []                  one line per fact the theory stores
                                                   (Q3, design A): "fact\t<name>\t
                                                   <where>\t<oracles>\t<rests_on>" or
                                                   "failed\t<name>\t<where>\t<error>"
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
  val sledgehammer_fill:
    int -> int -> int -> string -> bool -> string list -> Toplevel.state -> string list
  val fill_probe: int -> int -> int -> Toplevel.state -> string list
  val sorry_culprits: bool -> int -> string -> Toplevel.state -> string list
  val checked_methods: int -> Toplevel.state -> string list -> (string * (string * string)) list
  val checked_methods_v5: int -> Toplevel.state -> string list -> (string * (string * string)) list
  val fill_check: int -> string -> Toplevel.state -> string list
  val fill_check_v5: int -> string -> Toplevel.state -> string list
  val fact_records: Toplevel.state -> string list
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

(* === The check of a found proof (FILL2-10; owner, 2026-11-21: "a lemma should never be
   proven by some lemma that contains sorry"; round 2 fixes E4, second fix round A1) ===

   The check reads Isabelle's record of the theorem's dependencies, not the proof's text.
   A found proof is replayed from the state it continues (its host), and the theorem it
   CLOSES is walked: every `sorry` is the oracle `skip_proof`, and the walk names the closest
   named theorem above it ("?" when no named theorem is above it).
   - The host goal is first replaced by a hypothesis of its own statement (`Thm.assume`), so
     the closed theorem's derivation holds what the proof itself uses and nothing the host
     goal already rested on (an earlier `apply` step's lemma, a `subgoal sorry` sibling): the
     same lemma reused by the proof is still the proof's (SORRY3-1). What the host goal and
     its blocks rested on is reported apart ("prior=", the lemma still rests on it). A goal
     with schematic variables cannot be assumed: then the real goal is used, and only the
     theorem nodes and oracles it did not already hold are walked; when that goal already
     rests on sorry, a node of it the proof uses again would be unseen, so the check says it
     cannot tell (an error: the row is not proved, owner Q2 (ii)).
   - The closed theorem's sort constraints are solved (`Thm.solve_constraints`, as
     `Thm.close_derivation` does when Proof.conclude_goal closes a proof, Isabelle2026
     proof.ML:488-505, thm.ML:1073-1092): an arity or class relation from an
     `instance … sorry` enters there (SORRY3-4). This is needed: the simplifier, `OF` and
     `instantiate` solve the constraints they make, but `rule`, `fact` and the classical
     reasoner resolve through `Thm.bicompose`, which only inserts them (thm.ML:2556-2558), so
     the open goal would miss the arity (the record's `rule`/`fact` cases).
   - A fact obtained by `obtain … sorry` is an assumption until its block exports a result
     (Isabelle2026 obtain.ML:42-71: `obtain_export` COMPs the obtain's rule into every result
     it exports, used or not): so every assumption the closed theorem uses is looked up in the
     proof's open blocks (Proof.map_contexts), and the block that assumed it exports a
     theorem `True` through its own assumptions; when that rests on sorry, the assumption is
     reported ("sorry_hyp=", with the fact that states it and where it was bound) (SORRY3-2).
     A plain `assume`, a `case` (proof.ML:786-801: `assume`) or a `subgoal` premise adds no
     oracle. A `consider … sorry` rule (obtain.ML:144-174: a `have thesis if …`) enters the
     ENCLOSING goal at `proof cases`, and so does a `cases`/`induct` rule or a `using` fact
     before `proof`: every enclosing goal is read by closing the goals inside it with a probe
     (`enclosing_goals`), and what it rests on is reported as "prior=" (third fix round A3).
     An assumption the proof uses that is EQUAL to a case premise of an enclosing goal (a
     premise of a case's subgoal as instantiated there, up to the case's parameters:
     `case_instance`) rests on the rule that made the case when that rule rests on sorry, and
     is reported as "sorry_hyp=", as an obtained fact is (owner, 2026-11-23, decision 4 and
     Q2 (a): every rule, in Isar and apply style: a `consider … sorry` case, a `cases` or
     `induct` rule, `proof (rule r)` with `fix`/`assume`, `f.induct` after `termination sorry`,
     a rule stated with `∀`/`⟶`, `subgoal premises` after `apply (cases rule: r)` or `induct`;
     fourth fix round A4, SORRY5-2, SORRY5-3). The rule is the enclosing goal's theorem node
     whose premise has the case premise's shape; an earlier sibling case's own `sorry`, also
     in the enclosing goal, is not one.
   - Where Isabelle records the link, it is followed (fifth fix round A2, SORRY6-4; owner,
     2026-11-24, Q2 (a)): an `obtain`'s or `consider`'s rule, proved from an assumption that
     rests on sorry, holds that assumption as a hypothesis (a theorem closed with hypotheses
     records them as premises, proofterm.ML:2093), so the fact it gives rests on it too, as the
     same fact by `have` does: the level's export and the case's rule are read for the
     assumptions of the open blocks they hold.
   - Through a theorem Isabelle proved in parallel the link is not known (RV6-1; owner,
     2026-11-24, Q8-3 (i) and the first priority: "stick to the behaviour match the Isabelle";
     known limit 6): Goal.future_result (goal.ML:112-147) lists EVERY assumption of the block
     as its hypotheses, used or not. An assumption resting on sorry that reaches the proof only
     through such theorems is named ("may_rest_on=", with the theorem it came through), and the
     proof is used, as Isabelle accepts it. A direct use by the proof (the host's assumption
     facts are renamed for the check, `assm_mark`, so a use by name, as `this` or chained is a
     node), a theorem not proved in parallel that holds the assumption, and an oracle are
     refused as before.
   - A proof around the target that failed (fourth fix round A3, SORRY5-1): in a session's
     document a local `by` is forked (proof.ML:1347-1359), its failure is raised again when the
     walk joins it (execution.ML:160-183), and an enclosing goal holds every earlier sibling's
     result. Isabelle2026 reads what a theorem rests on only as a whole: `Thm.proof_body_of`
     and `Thm.thm_deps` consolidate the whole derivation and raise when any node in it failed
     (thm.ML:829-837, 1186-1191; proofterm.ML:274-283, 1998-2000; lazy.ML:122), and no
     accessor of a theorem's nodes skips that (thm.ML:114-125). So the host goal's blocks and
     the enclosing goals are walked guarded (`sorry_parts true`), theorem by theorem: one that
     holds a failed proof anywhere reads as "prior=a proof that failed" as a whole, and what
     else it holds is not seen (known limit 1). The proof's own theorem is walked unguarded:
     the check is an error when the proof itself uses a `have` fact whose proof failed, but a
     fact of an `obtain` whose proof failed, or a case premise in a goal that holds a failed
     proof, reads as no sorry (known limit 1). A host goal with schematic variables is walked
     unguarded as well (known limit 11). The interactive check reads no "prior=".
   - Known limits: the ONE list (fifth fix round A1, EVAL6-4; CLAUDE.md, docs/ISSUES.md, the
     LSP's `isabelle_fill_sorries` docstring and client/execution.py point here or copy it).
     Not seen (a proof that rests on sorry may read proved):
     (1) A goal or block level that holds a proof that failed (SORRY6-1; owner, 2026-11-24,
         Q1 (b): as Isabelle shows it). Such a level is read as one theorem (above), so a sorry
         there, a sorry rule's case premise and an `obtain … sorry` fact at that level are not
         seen, and "prior=" names only "a proof that failed": the row reads proved with
         `lemma_rests_on: ["a proof that failed"]`, and the interactive check offers the
         suggestion. A fact of an `obtain` whose own proof failed is no sorry either (C8). Once
         the failed proof is fixed, the sorry is seen: by this check, and by a step's or a
         document's `used_sorry` and `oracles` (the reviewer's live check, 2026-11-24). An
         earlier sibling's `sorry` is in "prior=" only when no proof in that goal failed.
     (2) What an enclosing goal receives AFTER the target (a later sibling's proof, its
         `sorry`): not in "prior=".
     (3) Goals above the 16th enclosing one.
     (4) In apply style, a premise of a subgoal that a sorry rule made, used by a proof inside
         that subgoal without `subgoal premises` (it is no assumption): only "prior=" names the
         rule.
     (5) A rule whose premise has not the shape of the case premise it made (a method that
         rewrites the case beyond `∀`/`⟶`).
     Named as unknown (proved, "may_rest_on="; owner, 2026-11-24, Q8-3 (i), Q2 and the first
     priority: Isabelle accepts the step, and IPS does not build around it):
     (6) An assumption resting on sorry (an `obtain`/`consider` fact, a case premise of a rule
         resting on sorry) that reaches the proof only through the assumption list of a theorem
         Isabelle proved in parallel (Goal.future_result, goal.ML:112-147: every assumption of
         its block, used or not; RV6-1). In a session's document that is every local `by`, a
         forked Isar proof, the proof of an `obtain` or a `consider`, and a `by` inside a found
         Isar proof (the check's replay runs in parallel as the document does). The row is
         proved and `may_rest_on` names the assumption; the suggestion is offered with the same
         note. Cost (accepted): a fact really derived from the assumption in a live document
         reads proved, the assumption named as unknown; so does the obtain chain of SORRY6-4
         (an `obtain` whose proof uses `hk`), which is refused when the document is not forked.
     Counted although not used (a clean proof may be refused):
     (7) An assumption at the level of an `obtain … sorry`, or of an `obtain` whose proof used
         an assumption resting on sorry (a plain `assume` there is not told apart: the level's
         export is read as one; forked, that `obtain` names the assumption as unknown instead).
     (8) Another theorem node of the same enclosing goal whose premise has the case premise's
         shape (a sorry fact given by `using` before `proof`) counts as its rule.
     (9) An assumption EQUAL to a case premise up to the case's parameters but made elsewhere
         (an `obtain`ed, `define`d or `presume`d fact, a `have … if … for`, a premise of an open
         sibling case): it counts as that case premise. Only such an equal fact; any other
         obtained, defined or presumed fact of the case is no case premise.
     Named as unknown although it may be a direct use (proved, "may_rest_on="):
     (10) A use of the assumption through the context's own premises (the `assumption` or
         `fact` method, a tool that reads Assumption.all_prems_of: no renamed fact is used)
         beside a theorem proved in parallel that lists it. And a theorem proved in parallel is
         recognised by the statement Goal.future_result gives it (no free variable, an
         unprotected conclusion; goal.ML:126-142 against Proof.conclude_goal's protected one,
         proof.ML:500-501): a tool's internal theorem of that shape (a Goal.prove result with
         no free variable) that holds the assumption counts as one, also when not forked.
     An error, never an answer (the row is not proved):
     (11) A host goal with schematic variables (it cannot be assumed) that already rests on
         sorry, or that holds a proof that failed (its walk is unguarded).
   The proof's commands run as Isar transitions, except the last: a `by` is applied as
   `apply` and the finishing step of `qed`; `done` and a bare `qed` finish the goal as they
   do. The local facts of the host's proof context that `sorry` closed get named derivations
   first ("ips_local:<name>"), so a proof that uses one by name, as `this` or as a chained
   fact, can name it; through the simpset it stays "?". Quickcheck's generator equations
   (cheat_tac by construction) are skipped (IPS_Strict, IR-36). The facts are walked as
   IPS_Strict walks them: memoised by serial, so the library below a proof is walked once per
   call (measured: 5-90 ms per check, HOL). *)

val local_mark = "ips_local:";
val generator_heads =
  ["Quickcheck_Exhaustive.full_exhaustive_class.full_exhaustive",
   "Quickcheck_Narrowing.narrowing_class.narrowing"];

fun is_sorry_oracle (((name, _), _): Proofterm.oracle) = Long_Name.base_name name = "skip_proof";

fun eq_lhs_head t =
  (case t of
    Const ("Pure.eq", _) $ l $ _ => SOME (Term.head_of l)
  | Const ("HOL.Trueprop", _) $ (Const ("HOL.eq", _) $ l $ _) => SOME (Term.head_of l)
  | _ => NONE);

(* IPS_Strict.is_generator_equation on a theorem node: the name shape and the left-hand head *)
fun generator_node node =
  (case rev (Long_Name.explode (#1 (Proofterm.thm_node_name node))) of
    "simps" :: g :: t :: _ =>
      (g = "full_exhaustive_" ^ t orelse g = "narrowing_" ^ t) andalso
      (case eq_lhs_head (Proofterm.thm_node_prop node) of
        SOME (Const (c, _)) => member (op =) generator_heads c
      | _ => false)
  | _ => false);

(* a theorem node whose proof failed: in a session's document a local `by` is forked (Isabelle2026
   proof.ML:1347-1359), and its failure is raised again when its body is joined (execution.ML:
   160-183, proofterm.ML:271-272). The guarded walk names it so, apart from every sorry (fourth fix
   round A3, SORRY5-1) *)
val failed_mark = "!";
val not_failed = filter_out (fn n => n = failed_mark);

(* the closest named theorems above every `sorry` under a derivation's oracles and theorem
   nodes; one cache per call. `guarded`: a node whose body cannot be joined is `failed_mark`
   (the rest is walked); else that failure is raised. Reached only for a theorem whose own body
   could be read: `Thm.proof_body_of` already raises when any node below failed (known limit 1),
   and `walker_of` then reads the whole theorem as `failed_mark` *)
fun sorry_parts guarded =
  let
    val cache = Unsynchronized.ref (Inttab.empty: string list Inttab.table);
    fun of_parts (oracles, thms) =
      let
        val _ =
          if guarded then ignore (Exn.result Proofterm.join_thms thms)
          else ignore (Proofterm.join_thms thms);
        val direct = if exists is_sorry_oracle oracles then ["?"] else [];
      in fold (fn th => union (op =) (of_node th)) thms direct end
    and of_node (i, node) =
      (case Inttab.lookup (! cache) i of
        SOME r => r
      | NONE =>
          let
            val r =
              (case Exn.result Future.join (Proofterm.thm_node_body node) of
                Exn.Exn exn => if guarded then [failed_mark] else Exn.reraise exn
              | Exn.Res (Proofterm.PBody {oracles, thms, ...}) =>
                  let
                    val below = of_parts (oracles, thms);
                    val sorry = not_failed below;
                    val name = #1 (Proofterm.thm_node_name node);
                    val named =
                      if null sorry orelse generator_node node then []
                      else if name = "" then sorry
                      else [name];
                  in named @ (if length sorry < length below then [failed_mark] else []) end);
          in cache := Inttab.update (i, r) (! cache); r end);
  in of_parts end;

fun body_parts thy th =
  let val Proofterm.PBody {oracles, thms, ...} = Thm.proof_body_of (Thm.transfer thy th)
  in (oracles, thms) end;

(* `guarded`: a theorem whose own body cannot be joined is `failed_mark` *)
fun walker_of guarded of_parts =
  fn thy => fn ths => fold (fn th => union (op =)
    (case Exn.result (body_parts thy) th of
      Exn.Res parts => of_parts parts
    | Exn.Exn exn => if guarded then [failed_mark] else Exn.reraise exn)) ths [];

fun sorry_walker () = walker_of false (sorry_parts false);

fun local_facts thy ctxt =
  Facts.dest_static false [Global_Theory.facts_of thy] (Proof_Context.facts_of ctxt);

(* A local fact's identity: where its name was bound (the statement's token: a command id and
   offsets under PIDE). Two proofs may both have an `h1`; the fill job matches a local lemma a
   proof uses to the target whose statement binds it by this key, never by the name alone. *)
fun local_key ctxt name =
  (case try (Name_Space.the_entry (Facts.space_of (Proof_Context.facts_of ctxt))) name of
    SOME entry =>
      Position.properties_of (Name_Space.entry_pos entry)
      |> filter (fn (k, _) => member (op =) ["id", "file", "line", "offset", "end_offset"] k)
      |> map (fn (k, v) => k ^ ":" ^ v) |> space_implode ";"
  | NONE => "");

fun short_name thy name =
  the_default name (try (unprefix (Context.theory_base_name thy ^ Long_Name.separator)) name);

(* a fact whose proof failed makes the walk raise (IPS_Strict, IR-21): no answer for it *)
fun walk_of walk thy ths = (case Exn.result (walk thy) ths of Exn.Res r => SOME r | Exn.Exn _ => NONE);

(* an assumption itself, as `assume`, `obtain`, `consider`'s `case`, `subgoal premises` or
   `define` bind it (Thm.assume): its one hypothesis is its statement and its derivation holds no
   theorem and no oracle. A fact derived from it may have the same hypothesis and statement (a
   `have` of the same proposition) but holds the theorem its proof closed *)
fun is_assumption thy th =
  (case Thm.hyps_of th of [h] => h aconv Thm.prop_of th | _ => false) andalso
  (case Exn.result (Thm.proof_body_of o Thm.transfer thy) th of
    Exn.Res (Proofterm.PBody {oracles = [], thms = [], ...}) => true
  | _ => false);

(* the mark of an assumption fact renamed for the check (fifth fix round A2): a proof that uses it
   by name, as `this` or as a chained fact holds this theorem node, so its own use is seen apart
   from the assumption lists of the theorems it uses *)
val assm_mark = "ips_assm:";

(* the host's local facts that `sorry` closed and its assumption facts, renamed in its context,
   `this` and its chained facts; the backward mode as the sledgehammer query has it *)
fun mark_locals walk st =
  let
    val ctxt = Proof.context_of st;
    val thy = Proof.theory_of st;
    val marked =
      local_facts thy ctxt |> map_filter (fn (name, ths) =>
        let
          val base = Long_Name.base_name name;
          fun mark tag j th =
            Thm.name_derivation ((tag ^ base ^ "\t" ^ local_key ctxt name, j + 1), Position.none)
              (Thm.transfer thy th);
        in
          if base = Auto_Bind.thisN then NONE
          else if exists (is_assumption thy) ths then
            SOME (base, ths, map_index (fn (j, th) =>
              if is_assumption thy th then mark assm_mark j th else th) ths)
          else if walk_of walk thy ths <> SOME ["?"] then NONE
          else SOME (base, ths, map_index (fn (j, th) => mark local_mark j th) ths)
        end);
    val pairs = maps (fn (_, ths, ths') => ths ~~ ths') marked;
    (* an assumption fact and a fact derived from it with the same statement are equal theorems
       (Thm.eq_thm): only the assumption itself becomes the marked one *)
    fun rename th =
      (case find_first (fn (a, _) =>
          Thm.eq_thm (a, th) andalso is_assumption thy a = is_assumption thy th) pairs of
        SOME (_, b) => b
      | NONE => th);
    val this_name = Long_Name.localN ^ Long_Name.separator ^ Auto_Bind.thisN;
    val ctxt' = fold (fn (base, _, ths') => Proof_Context.put_thms false (base, SOME ths')) marked ctxt;
    val ctxt'' =
      (case Facts.lookup (Context.Proof ctxt) (Proof_Context.facts_of ctxt) this_name of
        SOME {thms, dynamic = false} =>
          Proof_Context.put_thms false (Auto_Bind.thisN, SOME (map rename thms)) ctxt'
      | _ => ctxt');
  in
    st |> Proof.enter_backward |> Proof.map_context (K ctxt'')
    |> Proof.using_facts (map rename (#facts (Proof.raw_goal st)))
  end;

fun span_name span =
  (case Command_Span.kind span of Command_Span.Command_Span {name, ...} => name | _ => "");

fun parse_span thy = Outer_Syntax.parse_span thy (fn () => {skip_theory = false, theory = thy});

fun goal_of st = #goal (Proof.raw_goal (Toplevel.proof_of st));

(* `done` / a bare `qed`: the finishing step they apply, then no goal may be left *)
fun finished immed st =
  let
    val p =
      Toplevel.proof_of st
      |> Proof.refine (Method.finish_text (NONE, immed))
      |> Seq.the_result "the proof does not close the goal";
    val g = #goal (Proof.raw_goal p);
  in if Thm.no_prems g then g else error "the proof does not close the goal" end;

(* the goal thm of the proof's last command, once it has run; `closed`: the proof must close
   the host goal (the fill job); else it may leave goals (an interactive suggestion for
   subgoal `i`, which is tried first). Interactively, a last `apply` runs as the command it is
   and its goal is read, open or not: Sledgehammer prints `apply m` and `prefer i apply m` for
   a goal with two or more subgoals (Isabelle2026 sledgehammer_proof_methods.ML:230-232), the
   `prefer` running before it as the text's own command (third fix round A2, SORRY4-2) *)
fun closing closed i st span =
  let
    val toks = filter Token.is_proper (Command_Span.content span);
    val thy = Proof_Context.theory_of (Toplevel.context_of st);
  in
    (case span_name span of
      "apply" =>
        if closed then error "cannot check a proof that ends with \"apply\""
        else goal_of (Toplevel.command_exception (parse_span thy (Command_Span.content span)) st)
    | _ =>
    (case span_name span of
      "by" =>
        let
          val (m1, m2) =
            (case Scan.read Token.stopper (Method.parse -- Scan.option Method.parse) (tl toks) of
              SOME ms => ms
            | NONE => error "malformed `by`");
          val p =
            Toplevel.proof_of st |> (if i > 1 then Proof.prefer i else I)
            |> Proof.apply m1
            |> Seq.maps_results (Proof.refine (Method.finish_text (Option.map #1 m2, true)))
            |> Seq.the_result "the proof's methods failed";
          val g = #goal (Proof.raw_goal p);
        in
          if not closed orelse Thm.no_prems g then g
          else error "the proof does not close the goal"
        end
    | "done" => finished false st
    | "qed" =>
        if length toks = 1 then finished true st
        else error "cannot check a proof that ends with `qed <method>`"
    | name => error ("cannot check a proof that ends with " ^ quote name)))
  end;

(* every context of the proof's open blocks, outermost first: each one's assumptions extend
   the one before it (Proof.map_contexts visits every level of the block structure) *)
fun block_contexts pst =
  let
    val acc = Unsynchronized.ref ([]: Proof.context list);
    val _ = Proof.map_contexts (fn ctxt => (acc := ctxt :: ! acc; ctxt)) pst;
  in sort (int_ord o apply2 (length o Assumption.all_assms_of)) (! acc) end;

(* each level of the open blocks: the assumptions it adds, the theorem `True` exported through
   them (an `obtain`'s rule enters at this export, used or not, with the hypotheses its proof
   holds: the assumptions of outer levels it used), and what that export rests on ("?" when the
   export fails; `failed_mark` when the obtain's own proof failed: the walk is guarded) *)
fun block_levels guarded thy pst =
  let
    val ctxts = block_contexts pst;
    fun level (outer, inner) =
      let
        val assms = the_default [] (try (Assumption.local_assms_of inner) outer);
        val export =
          if null assms then NONE
          else try (Assumption.export inner outer) (Thm.transfer' inner @{thm TrueI});
        val rests =
          if null assms then []
          else (case export of SOME th => guarded thy [th] | NONE => ["?"]);
      in {assms = assms, rests = rests, export = export} end;
  in map level (fst (split_last ctxts) ~~ tl ctxts) handle List.Empty => [] end;

(* the local fact that states assumption `A` (an assumption itself, not a fact derived from
   one, `is_assumption`): its name and where it was bound; ("", "") when no fact names it *)
fun assumption_fact thy ctxt A =
  let
    fun is_assm th = Thm.prop_of th aconv A andalso is_assumption thy th;
    val named = local_facts thy ctxt |> filter (fn (name, ths) =>
      Long_Name.base_name name <> Auto_Bind.thisN andalso exists is_assm ths);
  in
    (case named of
      (name, _) :: _ => (Long_Name.base_name name, local_key ctxt name)
    | [] => ("", ""))
  end;

(* The enclosing goals of a proof state, innermost first (third fix round A3, SORRY4-3; fourth
   fix round A4, SORRY5-2): each is read once the goal inside it is closed by a probe theorem,
   since Isabelle2026 exports no accessor of an enclosing goal (Pure/Isar/proof.ML, the PROOF
   signature; `find_goal`, proof.ML:356, stops at the innermost). The probe is a `skip_proof`
   theorem of the goal's own conclusion under a derivation named `probe_name` (its index the
   climb's step), so a walk of the enclosing goal can leave it out; `Proof.proof` opens the block
   a backward goal needs and `Proof.local_qed` closes it, running the goal's own `after_qed` (a
   `show` refines the enclosing goal, proof.ML:1271-1274, 471-486; a `subgoal` its main goal,
   subgoal.ML:215-230). A raw block `{ … }` (proof.ML:873-877: two nodes with no goal) makes
   `local_qed` find no goal (proof.ML:315-320): it is closed first (`Proof.end_block`,
   proof.ML:886-893; its facts are reset, not exported). The climb stops at the outermost goal
   (`local_qed` and `end_block` refuse the bottom, proof.ML:219-224) or after 16 goals. The
   results are not printed (Proof_Display.show_results); a `show` run interactively still prints
   its rule (proof.ML:1258-1264), to the overlay's output, which the query does not read
   (Document_Utils takes the instance's results only).
   Each level: the goal, its context, and its case premises as instantiated in it, the case's
   parameters as schematic variables: the hypotheses of its open subgoals, and, when the goal
   inside was a `show` or a `subgoal` that refined it at this step (the step's probe is in its
   derivation), the premises of that goal's result as its `after_qed` exports it (protected:
   the assumptions the case block discharged, `case`, `assume`, a `subgoal`'s premises, a
   `show … if`; refine_goals resolves each with a hypothesis of the subgoal it refines,
   proof.ML:440-486) and the hypotheses of its conclusion. An `obtain`ed or `define`d fact is
   eliminated by its own export and a `presume`d one stays unprotected (assumption.ML:48-58,
   obtain.ML:42-71): neither is a case premise (SORRY5-3), unless its statement EQUALS one up to
   the case's parameters (known limit 9). Subgoals and conclusions are read rulified: a case
   stated with `∀`/`⟶` (a rule's premise that induct leaves as it is: Isabelle2026
   src/Tools/induct.ML:560-575 rulifies only Induct_Args.rulify's connectives) has the
   hypotheses a proof below it assumes (`intro allI impI`, then `fix`/`assume`). *)
val probe_name = "ips_probe";

fun close_with_probe k st =
  let
    fun probe _ g =
      Thm.name_derivation ((probe_name, k), Position.none)
        (Skip_Proof.make_thm_cterm (Drule.strip_imp_concl (Thm.cprop_of g)));
    val st1 = Proof.refine_primitive probe st;
    val st2 =
      if can Proof.assert_backward st1
      then Seq.the_result "" (Proof.proof (SOME (Method.succeed_text, Position.no_range)) st1)
      else st1;
  in Proof.local_qed (NONE, false) st2 end;

fun climb_step k st =
  (case try (close_with_probe k) st of
    SOME st' => SOME st'
  | NONE =>
      (case try (Proof.end_block o Proof.reset_facts) st of
        SOME st' => climb_step k st'
      | NONE => NONE));

(* a goal's direct theorem nodes. `Thm.thm_deps` first consolidates the whole derivation
   (thm.ML:1186-1191 via `proof_of`, :837): a goal that holds a proof that failed gives [], so no
   rule of it is found (known limit 1) *)
fun goal_nodes goal = the_default [] (try Thm.thm_deps goal);

(* `∀`/`⟶` as `⋀`/`⟹` (Object_Logic.rulify_term): a case stated with them (a rule's premise
   `ALL n. P n --> P (Suc n)`, which induct leaves as it is) has its hypotheses as premises *)
fun rulified ctxt t = the_default t (try (Object_Logic.rulify_term ctxt) t);

(* a subgoal's hypotheses, rulified, its parameters as schematic variables above index `idx` *)
fun subgoal_hyps ctxt idx S0 =
  let
    val S = rulified ctxt S0;
    val vars = map_index (fn (j, (x, T)) => Var ((x, idx + 1 + j), T)) (Logic.strip_params S);
  in map (fn h => Term.subst_bounds (rev vars, h)) (Logic.strip_assums_hyp S) end;

(* the case premises of the subgoal a goal of `concl` refined, read from its result as its
   `after_qed` exports it from `inner` to `outer` as a goal: the protected premises, and the
   hypotheses of the conclusion, rulified *)
fun shown_premises inner outer concl =
  let
    val E =
      Thm.cterm_of inner concl |> Skip_Proof.make_thm_cterm |> single
      |> Proof_Context.export_goal inner outer |> hd |> Thm.prop_of;
  in
    map_filter (try Logic.unprotect) (Logic.strip_imp_prems E) @
    subgoal_hyps outer (Term.maxidx_of_term E) (Logic.strip_imp_concl E)
  end;

fun enclosing_goals pst =
  let
    fun up 0 _ acc = acc
      | up k st acc =
          (case (try Proof.raw_goal st, climb_step k st) of
            (SOME {context = inner_ctxt, goal = inner, ...}, SOME st') =>
              (case try Proof.raw_goal st' of
                NONE => acc
              | SOME {context = goal_ctxt, goal, ...} =>
                  let
                    val refined = goal_nodes goal |> exists (fn (_, node) =>
                      Proofterm.thm_node_name node = (probe_name, k));
                    val concl = Thm.concl_of inner;
                    val shown =
                      if not refined then []
                      else
                        the_default [] (try (shown_premises inner_ctxt goal_ctxt)
                          (the_default concl (try Logic.unprotect concl)));
                    val open_hyps =
                      maps (subgoal_hyps goal_ctxt (Thm.maxidx_of goal)) (Thm.prems_of goal);
                    val level = {goal = goal, ctxt = goal_ctxt, cases = shown @ open_hyps};
                  in up (k - 1) st' (level :: acc) end)
          | _ => acc);
  in rev (up 16 (Proof.map_contexts (Config.put Proof_Display.show_results false) pst) []) end;

(* `A` equals the case premise `h` up to the case's parameters: each schematic variable of `h`
   stands for a variable the case fixed (distinct, none fixed in the goal's context), unless it
   is one of the goal's own schematic variables (owner, 2026-11-23, Q2 (a): "an assumption equal
   to a case premise", SORRY5-3) *)
fun case_instance ctxt goal h A =
  (case try (Pattern.first_order_match (Proof_Context.theory_of ctxt) (h, A))
      (Vartab.empty, Vartab.empty) of
    NONE => false
  | SOME (_, tenv) =>
      let
        val own = Term.add_var_names (Thm.prop_of goal) [];
        val params =
          Vartab.dest tenv |> filter_out (fn (xi, _) => member (op =) own xi) |> map (#2 o #2);
      in
        forall (fn Free (x, _) => not (Variable.is_fixed ctxt x) | _ => false) params andalso
        not (has_duplicates (op aconv) params)
      end);

(* the rule behind a case premise `A`: a theorem node whose statement, rulified (`∀`/`⟶` as
   `⋀`/`⟹`, Object_Logic.rulify_term), has `A`'s shape as a premise of a premise (a `consider`'s
   `(A ==> thesis) ==> ...`, an induction rule's hypothesis); a rule parameter or schematic
   variable stands for any term *)
fun states_case_premise ctxt prop A =
  let
    fun m (Bound _, _) = true
      | m (Var _, _) = true
      | m (Abs (_, _, t), Abs (_, _, u)) = m (t, u)
      | m (t1 $ t2, u1 $ u2) = m (t1, u1) andalso m (t2, u2)
      | m (Const (a, _), Const (b, _)) = a = b
      | m (Free (a, _), Free (b, _)) = a = b
      | m _ = false;
    val rule = the_default prop (try (Object_Logic.rulify_term ctxt) prop);
  in exists (fn H => m (H, A)) (maps Logic.strip_assums_hyp (Logic.strip_assums_hyp rule)) end;

(* === How an assumption enters a theorem (fifth fix round A2: SORRY6-4, RV6-1; owner,
   2026-11-24, Q2 (a), Q8-3 (i) and the first priority: refuse only what Isabelle's records show)

   A theorem closed with hypotheses records them as premises of its node's statement
   (proofterm.ML:2093, `Logic.list_implies (hyps, concl)`), so the record shows which theorem a
   hypothesis came through, but not whether a proof also assumed it directly: a direct use leaves
   no node (Thm.assume). The check therefore renames the host's assumption facts (`assm_mark`,
   `mark_locals`): the proof's own use of one by name, as `this` or chained, is a node too.
   A theorem Isabelle proved in parallel (Goal.future_result, goal.ML:112-147: a forked `by`, a
   forked Isar proof, the proof of an `obtain` or `consider`, a tool's Goal.prove) lists EVERY
   assumption of its block as a hypothesis, used or not; its node states `⋀xs. As ⟹ C` with every
   free variable generalised and C as stated (goal.ML:114-131), while a proof closed by
   Proof.conclude_goal records its conclusion protected and its free variables free
   (proof.ML:500-501). Through such a theorem the link is not known: IPS names it, never refuses
   on it (`Parallel`). *)
datatype link = Direct | Parallel of int list | Absent;

fun join_link (Direct, _) = Direct
  | join_link (_, Direct) = Direct
  | join_link (Parallel a, Parallel b) = Parallel (union (op =) a b)
  | join_link (Absent, l) = l
  | join_link (l, Absent) = l;

(* a theorem node's statement with its outer parameters fixed again, by their own names *)
fun node_statement node =
  let val t = Proofterm.thm_node_prop node
  in Term.subst_bounds (rev (map Free (Term.strip_all_vars t)), Term.strip_all_body t) end;

(* the node holds `A` among its premises (its theorem's hypotheses are premises there); types
   are not compared: a parallel theorem's are generalised (goal.ML:129) *)
fun node_holds A node =
  exists (fn H => Term.aconv_untyped (H, A)) (Logic.strip_imp_prems (node_statement node));

(* a theorem Isabelle proved in parallel, by the statement Goal.future_result gives it: unnamed,
   no free variable, an unprotected conclusion *)
fun parallel_node node =
  #1 (Proofterm.thm_node_name node) = "" andalso
  null (Term.add_frees (Proofterm.thm_node_prop node) []) andalso
  not (can Logic.unprotect (Logic.strip_imp_concl (node_statement node)));

(* how assumption `A` enters a derivation whose direct theorem nodes are `nodes`: Direct through a
   marked assumption fact, or a theorem not proved in parallel that holds it and has no node below
   that explains it (its proof assumed it); Parallel (the serials) when only theorems proved in
   parallel bring it; Absent when no node holds it. A body that cannot be joined brings nothing
   that can be read (known limit 1) *)
fun link_of A nodes =
  let
    val cache = Unsynchronized.ref (Inttab.empty: link Inttab.table);
    fun of_nodes ns = fold (fn n => fn acc => join_link (acc, of_node n)) ns Absent
    and of_node (i, node) =
      (case Inttab.lookup (! cache) i of
        SOME l => l
      | NONE =>
          let
            val name = #1 (Proofterm.thm_node_name node);
            val l =
              if not (node_holds A node) then Absent
              else if String.isPrefix assm_mark name then Direct
              else if name <> "" then Absent
              else if parallel_node node then Parallel [i]
              else
                (case Exn.result Future.join (Proofterm.thm_node_body node) of
                  Exn.Res (Proofterm.PBody {thms, ...}) =>
                    (case of_nodes thms of Absent => Direct | l' => l')
                | Exn.Exn _ => Absent);
          in cache := Inttab.update (i, l) (! cache); l end);
  in of_nodes nodes end;

(* what an assumption rests on: `sure`, the names a link Isabelle records reaches; `maybe`,
   (assumption, the theorem proved in parallel it came through) where only such a theorem links
   it to one that rests on sorry *)
val no_rests = {sure = [] : string list, maybe = [] : (term * string) list};
fun no_rests_in ({sure, maybe}: {sure: string list, maybe: (term * string) list}) =
  null sure andalso null maybe;
fun merge_rests ({sure = s1, maybe = m1}, {sure = s2, maybe = m2}) =
  {sure = union (op =) s2 s1,
   maybe = union (fn ((a, v), (b, w)) => a aconv b andalso v = w) m2 m1};

(* The check of `text` at host state `st`: {own, hyps, may, prior}.
   own: the walk of the proof's closed theorem; hyps: (fact, key, what its block rests on) for
   each assumption it uses whose block rests on sorry, or that equals a case premise of an
   enclosing goal whose rule rests on sorry (owner, 2026-11-23, decision 4, Q2 (a): any rule,
   Isar or apply style), followed through the hypotheses of the level's export and of the rule
   (an `obtain` or `consider` that used an assumption resting on sorry rests on it too; fifth fix
   round A2, SORRY6-4); may: (fact, key, via) for each assumption resting on sorry that reaches
   the proof only through a theorem Isabelle proved in parallel (`via`; RV6-1, owner Q8-3 (i):
   proved, named as unknown); prior (only `with_prior`, the fill job's check): what the host goal,
   its blocks and every enclosing goal already rested on (the lemma still rests on it, whatever
   the proof). Only `own` (and a schematic host goal's walk, known limit 11) may fail on a proof
   that failed: what the goals around the proof hold is walked guarded, theorem by theorem, and
   one that holds a proof that failed (a forked sibling's error) is reported in `prior` as
   `failed_mark` as a whole, never as a sorry (fourth fix round A3, SORRY5-1; known limit 1). *)
fun check_proof with_prior closed i text st =
  let
    val thy = Proof_Context.theory_of (Toplevel.context_of st);
    val keywords = Thy_Header.get_keywords thy;
    val spans =
      Token.explode keywords Position.none text
      |> Outer_Syntax.parse_spans (Keyword.command_kind keywords)
      |> filter_out Command_Span.is_ignored;
    val _ = if null spans then error "no proof text" else ();
    val (init, last) = split_last spans;
    val of_parts = sorry_parts false;
    val walk = walker_of false of_parts;
    val gparts = sorry_parts true;
    val guarded = walker_of true gparts;
    val pst = Toplevel.proof_of st;
    val g0 = goal_of st;
    val hyp = try Thm.assume (Thm.cprop_of g0);
    fun prepare p =
      (case hyp of
        SOME h => mark_locals walk p |> Proof.refine_primitive (fn _ => fn _ => h)
      | NONE => mark_locals walk p);
    val st0 = Toplevel.command_exception (Toplevel.proof prepare Toplevel.empty) st;
    val st1 = fold (Toplevel.command_exception o parse_span thy o Command_Span.content) init st0;
    val g = Thm.solve_constraints (closing closed i st1 last);
    val thy1 = Proof_Context.theory_of (Toplevel.context_of st1);
    val own =
      (case hyp of
        SOME _ => walk thy1 [g]
      | NONE =>
          let
            val (o0, t0) = body_parts thy1 g0;
            val (os, ts) = body_parts thy1 g;
            val old = Inttab.make_set (map #1 t0);
          in
            (* a node the host goal holds may be used again by the proof, unseen: when the host
               goal rests on sorry, the check cannot tell what the proof itself uses (Q2 (ii)).
               A host goal that holds a proof that failed never reaches the guarded walk below:
               `body_parts thy1 g0` raises first, and the check is an error (known limit 11) *)
            if not (null (not_failed (gparts (o0, t0)))) then
              error "the host goal has schematic variables and already rests on sorry: the check \
                \cannot tell whether the proof itself uses a sorry"
            else of_parts (filter_out (member (op =) o0) os, filter_out (Inttab.defined old o #1) ts)
          end);
    val levels = block_levels guarded thy pst;
    val no_probe = filter_out (fn n => n = probe_name);
    val p0 = Thm.prop_of g0;
    val used = Thm.hyps_of g |> filter_out (fn A => A aconv p0);
    (* the enclosing goals are climbed only when something reads them *)
    val climbed = if with_prior orelse not (null used) then enclosing_goals pst else [];
    val ctxt = Proof.context_of pst;
    val open_assms = distinct (op aconv) (maps (map Thm.term_of o #assms) levels);
    fun fact_of A = #1 (assumption_fact thy ctxt A);
    fun nodes_of th = (case Exn.result (body_parts thy) th of Exn.Res (_, ts) => ts | Exn.Exn _ => []);
    (* each hypothesis H of a theorem (a level's export, a rule) with its link: a recorded link
       carries what H rests on; a link only through a theorem proved in parallel names H, `via` *)
    fun follow seen via links =
      fold (fn (H, l) => fn acc =>
        (case l of
          Direct => merge_rests (acc, rests_of seen H)
        | Parallel _ =>
            if no_rests_in (rests_of seen H) then acc
            else merge_rests (acc, {sure = [], maybe = [(H, via)]})
        | Absent => acc)) links no_rests
    (* what assumption A rests on: its level's export (an obtain's rule enters there, and its node
       holds the assumptions its proof used, of this level or an outer one) and the rules that made
       a case premise equal to A; a level that holds a proof that failed is read as before, as a
       whole (known limit 1) *)
    and rests_of seen A =
      if exists (fn B => B aconv A) seen then no_rests
      else
        let
          val seen' = A :: seen;
          val by_level =
            (case find_first (fn {assms, ...} => exists (fn ct => Thm.term_of ct aconv A) assms)
                levels of
              NONE => no_rests
            | SOME {rests, export, ...} =>
                let val own_rests = {sure = not_failed rests, maybe = []} in
                  (case export of
                    SOME E =>
                      if member (op =) rests failed_mark then own_rests
                      else
                        let
                          val nodes = nodes_of E;
                          (* a hypothesis the export keeps comes through some node, or directly *)
                          fun link H =
                            (case link_of H nodes of
                              Absent => if member (op aconv) (Thm.hyps_of E) H then Direct else Absent
                            | l => l);
                        in
                          merge_rests (own_rests,
                            follow seen' (case fact_of A of "" => "an obtain" | n => "the obtain of " ^ n)
                              (map (fn H => (H, link H)) (filter_out (fn H => H aconv A) open_assms)))
                        end
                  | NONE => own_rests)
                end);
        in fold (fn c => fn acc => merge_rests (acc, rule_rests seen' c A)) climbed by_level end
    (* for an assumption equal to a case premise of an enclosing goal, what the rules applied to
       that goal rest on (its direct theorem nodes that state the premise), with the assumptions of
       that goal's context they hold; a rule whose proof failed is no sorry (A3) *)
    and rule_rests seen {goal, ctxt = goal_ctxt, cases} A =
      if not (exists (fn h => case_instance goal_ctxt goal h A) cases) then no_rests
      else
        let
          val nodes =
            goal_nodes goal |> filter (fn (_, node) =>
              #1 (Proofterm.thm_node_name node) <> probe_name andalso
              states_case_premise goal_ctxt (Proofterm.thm_node_prop node) A);
          val links =
            map (fn H => (H, link_of H nodes)) (map Thm.term_of (Assumption.all_assms_of goal_ctxt));
        in
          merge_rests ({sure = not_failed (gparts ([], nodes)), maybe = []},
            follow seen (case fact_of A of "" => "a rule" | n => "the rule behind " ^ n) links)
        end;
    val g_nodes = (case Exn.result (body_parts thy1) g of Exn.Res (_, ts) => ts | Exn.Exn _ => []);
    (* the host's facts the proof used that Isabelle proved in parallel: those whose derivation
       reaches one of `serials` through unnamed theorem nodes *)
    fun parallel_facts serials =
      let
        fun reaches depth nodes =
          depth > 0 andalso nodes |> exists (fn (i, node) =>
            member (op =) serials i orelse
              (#1 (Proofterm.thm_node_name node) = "" andalso
                (case Exn.result Future.join (Proofterm.thm_node_body node) of
                  Exn.Res (Proofterm.PBody {thms, ...}) => reaches (depth - 1) thms
                | Exn.Exn _ => false)));
        val names =
          local_facts thy ctxt |> filter (fn (name, ths) =>
            Long_Name.base_name name <> Auto_Bind.thisN andalso
            exists (fn th => not (is_assumption thy th) andalso reaches 3 (nodes_of th)) ths)
          |> map (Long_Name.base_name o #1);
      in if null names then "a fact this proof proves" else commas names end;
    val judged =
      used |> map (fn A => (A, case link_of A g_nodes of Absent => Direct | l => l, rests_of [] A));
    val hyps =
      judged |> map_filter (fn (A, l, {sure, ...}) =>
        if l <> Direct orelse null sure then NONE
        else let val (name, key) = assumption_fact thy ctxt A in SOME (name, key, sure) end)
      |> distinct (op =);
    val may =
      judged |> maps (fn (A, l, r as {sure, maybe}) =>
        (case l of
          Direct => if null sure then maybe else []
        | Parallel serials => if no_rests_in r then [] else [(A, parallel_facts serials)]
        | Absent => []))
      |> map (fn (H, via) => let val (name, key) = assumption_fact thy ctxt H in (name, key, via) end)
      |> distinct (op =);
    val prior =
      if not with_prior then []
      else
        fold (union (op =) o #rests) levels (guarded thy [Thm.solve_constraints g0])
        |> fold (fn {goal, ...} => union (op =) (no_probe (guarded thy [Thm.solve_constraints goal])))
          climbed;
  in {own = own, hyps = hyps, may = may, prior = prior} end;

(* the interactive answers' names of everything a proof rests on; an assumption is named as one
   ("ips_hyp:<fact>\t<key>"), not as a lemma (third fix round A2, SORRY4-2 (b)) *)
val hyp_mark = "ips_hyp:";

fun culprit_names ({own, hyps, ...}: {own: string list, hyps: (string * string * string list) list,
    may: (string * string * string) list, prior: string list}) =
  own @ map (fn (name, key, _) => hyp_mark ^ name ^ "\t" ^ key) hyps;

fun sorry_culprits closed i text st = culprit_names (check_proof false closed i text st);

fun first_line exn =
  (case split_lines (XML.content_of (YXML.parse_body (Runtime.exn_message exn))) of
    l :: _ => translate_string (fn "\t" => " " | c => c) l
  | [] => "failed");

(* "sorry=<name>\t<short name>", "sorry_local=<name>\t<key>", "sorry_unnamed=1" *)
fun culprit_line thy name =
  if name = "?" then "sorry_unnamed=1"
  else if String.isPrefix local_mark name then "sorry_local=" ^ unprefix local_mark name
  else "sorry=" ^ name ^ "\t" ^ short_name thy name;

(* "sorry_hyp=<fact>\t<key>\t<name>\t<short>…": an assumption the proof uses whose block rests
   on sorry, the fact that states it ("" when none does), where that fact was bound, and the
   (qualified, short) names its block rests on ("?" for an unnamed sorry) *)
fun hyp_line thy (name, key, rests) =
  "sorry_hyp=" ^ space_implode "\t"
    ([name, key] @ maps (fn n => if n = "?" then ["?", "?"] else [n, short_name thy n]) rests);

fun culprit_name thy name =
  if name = "?" then "a fact proved by sorry that has no name"
  else if String.isPrefix hyp_mark name then
    (case hd (space_explode "\t" (unprefix hyp_mark name)) of
      "" => "an assumption with no name"
    | fact => "assumption " ^ fact)
  else if String.isPrefix local_mark name then hd (space_explode "\t" (unprefix local_mark name))
  else short_name thy name;

(* "may_rest_on=<fact>\t<key>\t<via>": an assumption resting on sorry that reaches the proof only
   through a theorem Isabelle proved in parallel (`via`), so the check cannot tell whether the
   proof uses it: the proof is used, and the row names it (fifth fix round A2, owner Q8-3 (i)) *)
fun may_line (name, key, via) = "may_rest_on=" ^ space_implode "\t" [name, key, via];

(* "prior=<label>": what the lemma already rested on before the target; a proof there that
   failed is named as one, never as a sorry (A3) *)
fun prior_line thy name =
  "prior=" ^
    (if name = "?" then "an unnamed sorry"
     else if name = failed_mark then "a proof that failed"
     else culprit_name thy name);

(* The names the host's statement stores, read by closing it with `sorry` here (not the proof:
   an unnamed lemma stores none): "proves=<name>\t<short name>" for a theory fact,
   "proves_local=<name>\t<key>" for a local one. The fill job credits a later proof that uses
   one of them to this target once this target is proved (owner, i = (a)). *)
fun statement_names st =
  let
    val thy = Proof_Context.theory_of (Toplevel.context_of st);
    val sorry_tr = (case Outer_Syntax.parse_text thy (fn () => {skip_theory = false, theory = thy})
        Position.none "sorry" of [tr] => tr | _ => error "no sorry command");
    val st' = Interactive.setmp true (Toplevel.command_exception sorry_tr) st;
  in
    if Toplevel.is_proof st' then
      let
        val ctxt = Proof.context_of (Toplevel.proof_of st);
        val ctxt' = Proof.context_of (Toplevel.proof_of st');
        val before_facts = local_facts thy ctxt;
        fun is_new (name, ths) =
          Long_Name.base_name name <> Auto_Bind.thisN andalso
          (case AList.lookup (op =) before_facts name of
            SOME ths0 => not (eq_list Thm.eq_thm (ths0, ths))
          | NONE => true);
      in
        local_facts (Proof.theory_of (Toplevel.proof_of st')) ctxt' |> filter is_new
        |> map (fn (name, _) =>
          "proves_local=" ^ Long_Name.base_name name ^ "\t" ^ local_key ctxt' name)
      end
    else
      let
        val thy' = Toplevel.theory_of st';
        val old = Symtab.make_set (map #1 (IPS_Strict.own_facts thy));
      in
        IPS_Strict.own_facts thy' |> map #1 |> filter_out (Symtab.defined old)
        |> map (fn name => "proves=" ^ name ^ "\t" ^ short_name thy' name)
      end
  end;

(* the fifth round's check of one found text (the old harness only, until the removal, A6):
   the statement's names (when they can be read), then the walk's answer, then "may_rest_on=",
   then "prior=" *)
fun fill_check_v5 timeout_s text st =
  if not (Toplevel.is_proof st) then ["error=Unknown proof context"]
  else
    let
      val thy = Proof_Context.theory_of (Toplevel.context_of st);
      val proves = (case Exn.result statement_names st of Exn.Res ls => ls | Exn.Exn _ => []);
      val answer =
        (case Exn.result (fn () =>
            Timeout.apply (Time.fromSeconds timeout_s) (check_proof true true 1 text) st) () of
          Exn.Res {own, hyps, may, prior} =>
            (if null own andalso null hyps then ["check=ok"]
             else map (culprit_line thy) (sort_strings own) @ map (hyp_line thy) hyps) @
            map may_line may @ map (prior_line thy) (sort_strings prior)
        | Exn.Exn exn => ["error=" ^ first_line exn]);
    in proves @ answer end;

(* the fifth round's interactive check (the old harness only, until the removal, A6): each found method, replayed from the host
   state on subgoal `i` (it need not close the goal), within 10 s in all: the grace of the
   overlay budget is at least 30 s. "clean"; "may_rest_on" (offered: its only links to an
   assumption resting on sorry are theorems proved in parallel; `why` holds "<fact>\t<via>" for
   each, tab-separated; fifth fix round A2); "rests_on_sorry"; "unchecked" *)
val may_kind = "may_rest_on";

fun checked_methods_v5 i st methods =
  let
    val thy = Proof_Context.theory_of (Toplevel.context_of st);
    val deadline = Time.now () + Time.fromSeconds 10;
    fun check m =
      let val left = deadline - Time.now () in
        if left <= Time.zeroTime then ("unchecked", "no time was left to check it")
        else
          (case Exn.result (fn () => Timeout.apply left (check_proof false false i m) st) () of
            Exn.Res (r as {may, ...}) =>
              (case culprit_names r of
                [] =>
                  if null may then ("clean", "")
                  else (may_kind, space_implode "\t" (maps (fn (name, _, via) => [name, via]) may))
              | names =>
                  ("rests_on_sorry", commas (distinct (op =) (map (culprit_name thy) (sort_strings names)))))
          | Exn.Exn exn => ("unchecked", first_line exn))
      end;
  in map (fn m => (m, check m)) (distinct (op =) methods) end;

(* the facts sledgehammer is told to leave out (`del:`; E4 part 2, no solver time on a proof the
   job could not use): the theory's own facts and the proof's local facts that rest on sorry,
   but those named in `keep` (the targets the fill job proved) and `this` *)
fun sorry_fact_override keep bwd_state =
  let
    val ctxt = Proof.context_of bwd_state;
    val thy = Proof.theory_of bwd_state;
    val walk = sorry_walker ();
    val kept = Symtab.make_set keep;
    fun wanted (name, ths) =
      let val base = Long_Name.base_name name in
        base <> Auto_Bind.thisN andalso not (Symtab.defined kept base) andalso
        not (null (the_default [] (walk_of walk thy ths))) andalso
        can (Proof_Context.get_fact ctxt) (Facts.named name)
      end;
    val del = map (fn (name, _) => (Facts.named name, [])) (filter wanted
      (IPS_Strict.own_facts thy @ local_facts thy ctxt));
  in {add = [], del = del, only = false} end;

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
    val (prefers, body) = chop_prefix (fn s => span_name s = "prefer") (spans_of text);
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
      |> fold run prefers;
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
   where, and the error of a proof it rests on that failed *)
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
  in
    Facts.dest_static false (map Global_Theory.facts_of (Theory.parents_of thy)) facts
    |> map record
  end;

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
   `keep`: the fill job's proved targets; every other fact resting on sorry is left out
   (`del:`, FILL2-10: no solver time on a proof the job could not use). === *)

fun sledgehammer_fill timeout_s i max_proofs provers isar keep state =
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
                (SOME on_output) i (sorry_fact_override keep bwd_state) bwd_state;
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
        val keep = (case drop 5 args of [] => [] | k :: _ => space_explode " " k |> filter_out (fn s => s = ""));
      in List.app writeln_result (Repl.sledgehammer_fill timeout_s i max_proofs provers isar keep st) end);

val _ =
  Query_Operation.register {name = "isabelle_pool_server_fill_check", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val timeout_s = the_default 30 (Int.fromString (nth args 0));
        val text = (case drop 1 args of [] => "" | t :: _ => t);
      in List.app writeln_result (Repl.fill_check timeout_s text st) end);

val _ =
  Query_Operation.register {name = "isabelle_pool_server_fact_records", pri = 0}
    (fn {state = st, writeln_result, ...} => List.app writeln_result (Repl.fact_records st));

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

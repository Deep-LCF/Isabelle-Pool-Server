(* IPS_State_Queries.ML — the read-only state queries: the open subgoals, whether a proof is
   open, the local and global facts, the rendered proof state. The chunk-centric workflow asks
   them on the document tip.

   How every IPS query runs (here and in IPS_Sorry_Check.ML, IPS_Sledgehammer.ML,
   IPS_Fill_Probe.ML and IPS_Strict_Queries.ML; every session loads these files through the
   theory it starts on, made from server/repl/thys/init.thy, see thy_init.py):
   every query is a Query_Operation (Pure/PIDE/query_operation.ML): the Scala side
   (Backend_Probes via Document_Utils.overlay_query) attaches the registered print function as a
   temporary document OVERLAY on a host command, the function runs against that command's result
   Toplevel.state, and every `writeln_result` becomes one instance-tagged RESULT in the host's
   command_results. No text edit is ever made, so the document, rollback chain and command
   history stay untouched. Scala passes "<name>_query" as the print function.

   Queries:
     isabelle_pool_server_goals         []                  one line per open subgoal
     isabelle_pool_server_in_proof      []                  "1" | "0" (Toplevel.is_proof)
     isabelle_pool_server_local_facts   []                  one line per proof-context fact
     isabelle_pool_server_global_facts  [limit]             one line per global fact, bounded
     isabelle_pool_server_state         []                  rendered proof state, one line per
                                                   chunk; empty outside a proof *)

signature IPS_STATE_QUERIES =
sig
  val open_subgoals: Toplevel.state -> string list
  val local_facts: Toplevel.state -> string list
  val global_facts: Toplevel.state -> int -> string list
  val proof_state: Toplevel.state -> string list
end;

structure IPS_State_Queries : IPS_STATE_QUERIES =
struct

(* === Open subgoals === *)

fun open_subgoals state =
  if Toplevel.is_proof state then
    let
      val proof = Toplevel.proof_of state;
      val {context, goal, ...} = Proof.raw_goal proof;
      val num_goals = goal |> Thm.prop_of |> Logic.strip_horn |> #1 |> length;
      val pretty_goals = if num_goals > 0 then Goal_Display.pretty_goals context goal else [];
    in
      List.map (IPS_Text.clean_string o Pretty.string_of) pretty_goals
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
      |> List.map (IPS_Text.clean_string o Pretty.string_of)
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
      |> List.map (IPS_Text.clean_string o Pretty.string_of)
    end
  else
    [];

(* === Rendered proof state (what jEdit's Output panel shows) === *)

fun proof_state state =
  if Toplevel.is_proof state then
    Toplevel.pretty_state state |> List.map (IPS_Text.clean_string o Pretty.string_of)
  else
    [];

end;

(* === Query_Operation registrations ===

   Registered when this file is loaded (every theory a session starts on loads it: init.thy's
   ML_file lines), so every session, draft-wrapper and heap-backed alike, has them. One
   `writeln_result` per line: each call is a separate instance-tagged RESULT, which the Scala
   side collects into a List[String] in order (a single `writelns_result` would glue every line
   into one result body). The print function receives the HOST command's result state, i.e. the
   current toplevel state when hosted on the document's last command. *)

val _ =
  Query_Operation.register {name = "isabelle_pool_server_goals", pri = 0}
    (fn {state = st, writeln_result, ...} =>
      List.app writeln_result (IPS_State_Queries.open_subgoals st));

val _ =
  Query_Operation.register {name = "isabelle_pool_server_in_proof", pri = 0}
    (fn {state = st, writeln_result, ...} =>
      writeln_result (if Toplevel.is_proof st then "1" else "0"));

val _ =
  Query_Operation.register {name = "isabelle_pool_server_local_facts", pri = 0}
    (fn {state = st, writeln_result, ...} =>
      List.app writeln_result (IPS_State_Queries.local_facts st));

val _ =
  Query_Operation.register {name = "isabelle_pool_server_global_facts", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val limit =
          (case args of
            a :: _ => the_default 100 (Int.fromString a)
          | [] => 100);
      in List.app writeln_result (IPS_State_Queries.global_facts st limit) end);

val _ =
  Query_Operation.register {name = "isabelle_pool_server_state", pri = 0}
    (fn {state = st, writeln_result, ...} =>
      List.app writeln_result (IPS_State_Queries.proof_state st));

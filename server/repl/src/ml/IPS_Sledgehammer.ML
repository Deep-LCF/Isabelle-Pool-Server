(* IPS_Sledgehammer.ML — Sledgehammer as a query: the interactive one, whose found methods are
   checked (IPS_Sorry_Check.checked_outcome_lines), and the fill job's, which leaves out every
   fact resting on sorry (IPS_Sorry_Check.sorry_fact_override). The LSP-like workflow hosts the
   interactive one on the command at a given line; the fill_sorries job hosts sledgehammer_fill
   on the command before each sorry.

   Queries (run as IPS_State_Queries.ML describes):
     isabelle_pool_server_sledgehammer  [timeout_s, subgoal] every line sledgehammer prints;
                                                   error "Unknown proof context"
                                                   outside a proof; each found
                                                   method is checked (Q1 on its
                                                   subgoal): "method="
                                                   names the first whose own theorem
                                                   holds no sorry; each other is a
                                                   "rests_on_sorry=<names>\t<method>"
                                                   or "unchecked=<line>\t<method>" line
     isabelle_pool_server_sledgehammer_fill
                                        [timeout_s, subgoal, max_proofs, provers, isar]
                                                   "subgoals=N", then every line
                                                   sledgehammer prints; an
                                                   "error=..." line instead of raising;
                                                   every fact resting on sorry is
                                                   sledgehammer's `del:` *)

signature IPS_SLEDGEHAMMER =
sig
  val sledgehammer_results: int -> int -> Toplevel.state -> string list
  val sledgehammer_fill: int -> int -> int -> string -> bool -> Toplevel.state -> string list
end;

structure IPS_Sledgehammer : IPS_SLEDGEHAMMER =
struct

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
          (collected := ! collected @ [IPS_Text.clean_string s]; methods := ! methods @ IPS_Text.sendback_texts s);
        val (_, (outcome, message)) =
          Sledgehammer.run_sledgehammer params Sledgehammer_Prover.Normal
            (SOME on_output) i Sledgehammer_Fact.no_fact_override bwd_state;
        val extra = if message = "" then [] else [IPS_Text.clean_string message];
        val printed = ! collected @ extra;
      in printed @ IPS_Sorry_Check.checked_outcome_lines outcome i state (! methods) printed end);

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
              (collected := ! collected @ [IPS_Text.clean_string s]; methods := ! methods @ IPS_Text.sendback_texts s);
            val (_, (outcome, message)) =
              Sledgehammer.run_sledgehammer params Sledgehammer_Prover.Normal
                (SOME on_output) i (IPS_Sorry_Check.sorry_fact_override bwd_state) bwd_state;
            val extra_lines = if message = "" then [] else [IPS_Text.clean_string message];
            val printed = ! collected @ extra_lines;
          in ("subgoals=" ^ string_of_int n) :: (printed @ IPS_Text.outcome_lines outcome (! methods) printed) end
      end);

end;

(* === Query_Operation registrations (as IPS_State_Queries.ML describes them) === *)

val _ =
  Query_Operation.register {name = "isabelle_pool_server_sledgehammer", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val timeout_s = the_default 30 (Int.fromString (nth args 0));
        val i = the_default 1 (Int.fromString (nth args 1));
      in List.app writeln_result (IPS_Sledgehammer.sledgehammer_results timeout_s i st) end);

val _ =
  Query_Operation.register {name = "isabelle_pool_server_sledgehammer_fill", pri = 0}
    (fn {state = st, args, writeln_result, ...} =>
      let
        val timeout_s = the_default 30 (Int.fromString (nth args 0));
        val i = the_default 1 (Int.fromString (nth args 1));
        val max_proofs = the_default 1 (Int.fromString (nth args 2));
        val provers = (case drop 3 args of [] => "" | p :: _ => p);
        val isar = (case drop 4 args of [] => false | f :: _ => f = "1");
      in List.app writeln_result (IPS_Sledgehammer.sledgehammer_fill timeout_s i max_proofs provers isar st) end);

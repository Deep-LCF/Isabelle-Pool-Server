(* The rows (Q1): IPS_Sorry_Check.fill_check, the fill job's check query, on each case's found
   proof at its host, in every mode: the answer lines the Scala JSON is made of
   (Document_Utils.fill_check_at_command_json). And the test that the check's own goal changes no
   found proof ("wrap"): the found proof run as Isar commands at the host itself, as the document
   would run it (no parallel proofs, as the check runs it): accepted or not, and, at an Isar host
   (`have`, `show`), Isabelle's oracles of `this` after it (Thm_Deps.all_oracles). *)

fun row_answer text st = space_implode " | " (IPS_Sorry_Check.fill_check 20 text st);

fun direct_answer (c: case_) st =
  let
    val thy = Proof_Context.theory_of (Toplevel.context_of st);
    val trs = Outer_Syntax.parse_text thy (fn () => {skip_theory = false, theory = thy})
      Position.none (#text c);
  in
    (case Exn.result (Interactive.setmp_parallel_proofs 0 (fold Toplevel.command_exception trs)) st of
      Exn.Exn exn => "direct=failed: " ^ message exn
    | Exn.Res st' =>
        "direct=ok" ^
          (if not (#isar c) then ""
           else
             " | this=" ^
               (case Exn.result (fn () =>
                   Proof_Context.get_fact (Toplevel.context_of st') (Facts.named "this")
                   |> Thm_Deps.all_oracles |> map (Long_Name.base_name o #1 o #1)
                   |> distinct (op =) |> sort_strings |> space_implode ",") () of
                 Exn.Res s => s
               | Exn.Exn exn => "RAISED " ^ message exn)))
  end;

val _ = cases |> List.app (fn (c: case_) =>
  modes |> List.app (fn mode =>
    (with_state "row" (#label c) mode (#host c) (checking mode (row_answer (#text c)));
     with_state "wrap" (#label c) mode (#host c) (checking mode (direct_answer c)))));

val _ = Execution.reset ();

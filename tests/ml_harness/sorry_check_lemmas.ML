(* The lemmas (Q3): IPS_Sorry_Check.fact_records, the final check's query, on each case's whole
   text (host, found proof, rest), in every mode: the record of each of the case's facts ("<fact>:
   oracles=… rests_on=…", or "failed=<error>", or "no record" when the theory stores no such fact).
   Each record's oracles are checked against Isabelle's own Thm_Deps.all_oracles of the same fact
   (thm_deps.ML:23-33; "DISAGREES isabelle=…" otherwise; a reading that raises must raise in both).
   A case with no facts lists the facts its text stored ("stored: …"). The list must end with
   "complete\t<n>", n the number of facts listed ("INCOMPLETE" otherwise). *)

fun lemma_answer (c: case_) st =
  let
    val thy = Proof_Context.theory_of (Toplevel.context_of st);
    val (lines0, last) = split_last (IPS_Sorry_Check.fact_records st);
    val records =
      lines0 |> map (fn l =>
        (case space_explode "\t" l of
          kind :: name :: rest =>
            (the_default name (try (unprefix "Scratch.") name), (name, kind, rest))
        | _ => ("", ("", "", []))));
    val complete =
      last = "complete\t" ^ string_of_int (length records) andalso
      forall (fn (_, (_, kind, _)) => kind = "fact" orelse kind = "failed") records;
    fun isabelle name =
      (case Exn.result (fn () => Global_Theory.get_thms thy name |> Thm_Deps.all_oracles
          |> map (Long_Name.base_name o #1 o #1) |> distinct (op =) |> sort_strings
          |> space_implode ",") () of
        Exn.Res s => SOME s
      | Exn.Exn _ => NONE);
    fun one fact =
      (case AList.lookup (op =) records fact of
        NONE => fact ^ ": no record"
      | SOME (name, "fact", [where_, os, ns]) =>
          fact ^ " " ^ scrub where_ ^ ": oracles=" ^ os ^ " rests_on=" ^ ns ^
            (if isabelle name = SOME os then "" else " DISAGREES isabelle=" ^
              the_default "RAISED" (isabelle name))
      | SOME (name, "failed", [where_, msg]) =>
          fact ^ " " ^ scrub where_ ^ ": failed=" ^ msg ^
            (if is_none (isabelle name) then "" else " DISAGREES isabelle=" ^ the (isabelle name))
      | SOME _ => fact ^ ": malformed record");
    val common_facts = ["m2_false", "bad", "good"];
  in
    (if null (#facts c) then
      "stored: " ^
        (case filter_out (member (op =) common_facts) (map #1 records) of
          [] => "none"
        | names => space_implode "," names)
    else space_implode " | " (map one (#facts c))) ^
    (if complete then "" else " INCOMPLETE")
  end;

val _ = cases |> List.app (fn (c: case_) =>
  modes |> List.app (fn mode =>
    with_state "lemma" (#label c) mode (lines [#host c, #text c, #rest c])
      (checking mode (lemma_answer c))));

(* the names each statement source binds (seventh round D4): Isabelle's own statement grammar
   (IPS_Strict.goal_names), as the final check asks for them with its records; an unnamed
   statement binds none, a source that is no statement none *)
val statement_sources = [
  "lemma fa: \"(1::nat) + 1 = 2\"",
  "lemma \"(1::nat) + 1 = 2\"",
  "lemma \"\": \"(1::nat) + 1 = 2\"",
  "theorem t [simp]: \"(0::nat) + 0 = 0\"",
  "lemma shows a: \"(1::nat) = 1\" and b: \"(2::nat) = 2\"",
  "lemma c: assumes h: \"(x::nat) = 1\" shows \"x + 0 = 1\"",
  "schematic_goal s: \"?x = (1::nat)\"",
  "corollary (in order) d: \"x <= x\"",
  "proposition p_1': \"True\"",
  "by simp"];
val _ = modes |> List.app (fn mode =>
  with_state "statement" "names of statement sources" mode "lemma sn: \"True\" by simp"
    (checking mode (fn st =>
      IPS_Sorry_Check.goal_names st statement_sources
      |> map (fn l => (case space_explode "\t" l of [_, k, ns] => k ^ ":" ^ ns | _ => "malformed"))
      |> space_implode " | ")));

val _ = Execution.reset ();

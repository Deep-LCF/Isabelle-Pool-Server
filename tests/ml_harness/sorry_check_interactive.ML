(* The interactive check (CONTRACT §4): IPS_Sorry_Check.checked_methods on suggestions, as the
   sledgehammer query checks each method it found ("<kind>=<why>\t<method>": clean, rests_on_sorry
   with the names, unchecked with Isabelle's line), and IPS_Sledgehammer.sledgehammer_results with
   try0's simp as the only prover (sledgehammer_params; no solver runs), its structured lines only
   (the timings vary). The hammer cases select facts with MePo and learn nothing: the default
   filter's MaSh part learns across runs (sledgehammer_commands.ML:63-64), so its suggestions drift
   between records. Every case in every mode. With each checked case, the wrap test: each
   suggestion run as Isar commands at the host itself ("ok" when it ran and, for a last `apply`,
   closed a subgoal, as Sledgehammer means it to), which the check's verdict must follow (checked
   or not). *)

fun checked_answer i methods st =
  IPS_Sorry_Check.checked_methods i st methods
  |> map (fn (m, (k, why)) => k ^ "=" ^ why ^ "\t" ^ m) |> space_implode " | ";

fun direct_methods methods st =
  let
    val thy = Proof_Context.theory_of (Toplevel.context_of st);
    fun nprems s = Thm.nprems_of (#goal (Proof.raw_goal (Toplevel.proof_of s)));
    fun run m =
      let
        val trs = Outer_Syntax.parse_text thy (fn () => {skip_theory = false, theory = thy})
          Position.none m;
        val last_apply = Toplevel.name_of (List.last trs) = "apply";
      in
        (case Exn.result (Interactive.setmp_parallel_proofs 0 (fold Toplevel.command_exception trs)) st of
          Exn.Exn exn => "failed: " ^ message exn
        | Exn.Res st' =>
            if last_apply andalso not (Toplevel.is_proof st' andalso nprems st' < nprems st)
            then "failed: no subgoal closed" else "ok")
      end;
  in methods |> map (fn m => run m ^ "\t" ^ m) |> space_implode " | " end;

fun checked_case label host i methods =
  modes |> List.app (fn mode =>
    (with_state "checked" label mode host (checking mode (checked_answer i methods));
     with_state "wrap checked" label mode host (checking mode (direct_methods methods))));

(* "may_rest_on=" is kept in the filter as a guard: the removed answer's line would show in the
   record, and tests/test_sorry_check_record.py fails on it (RMV8-4) *)
fun hammer_answer_at i st =
  IPS_Sledgehammer.sledgehammer_results 20 i st
  |> filter (fn l => exists (fn p => String.isPrefix p l)
      ["outcome=", "method=", "rests_on_sorry=", "unchecked=", "may_rest_on="])
  |> space_implode " | ";

val hammer_answer = hammer_answer_at 1;

fun hammer_case_with provers i label host =
  modes |> List.app (fn mode =>
    with_state "hammer" label mode
      (lines ["sledgehammer_params [provers = \"" ^ provers ^ "\", fact_filter = mepo, learn = false]",
        host])
      (checking mode (hammer_answer_at i)));
val hammer_case = hammer_case_with "simp" 1;

val two_sub = lines ["lemma ap: \"f 3 = 0 & True\"", "  apply (rule conjI)"];
val _ = checked_case "two subgoals: apply, prefer 2 apply, a method that fails" two_sub 1
  ["apply simp", "prefer 2 apply simp", "apply (rule TrueI)"];
val _ = checked_case "a last qed with a method" two_sub 1 ["qed simp"];
val _ = checked_case "an obtained fact used" (obtain_host "io" "EX n. n > (100::nat)" []) 1
  ["using hk by blast", "by blast"];
val _ = checked_case "a have sorry fact used"
  (lines ["lemma ih: \"(1::nat) + 1 = 2 & True\"", "proof -", "  have h: \"(1::nat) + 1 = 2\" sorry",
    "  show ?thesis"]) 1 ["using h by simp", "by simp"];
val _ = checked_case "an instance arity" (inst_body "it") 1 ["by (rule add.commute)"];
val _ = checked_case "a sorry rule's hypothesis used directly"
  (lines [my_ind, "lemma ir: \"(m::nat) + 0 = m\"", "proof (induct m rule: my_ind)",
    "  case 1 show ?case by simp", "next", "  case (2 n)", "  show ?case"]) 1 ["using 2 by simp"];
val _ = checked_case "a fact whose proof failed"
  (lines ["lemma ifp: \"(1::nat) + 1 = 2 & True\"", "proof -",
    "  have h: \"(1::nat) + 1 = 2\" by (rule conjI)", "  show ?thesis"]) 1 ["using h by simp"];
(* SORRY5-1's shape: an earlier case whose proof failed; the later case's own proof does not use it *)
val _ = checked_case "a failed earlier case, the later case's clean proof"
  (lines ["lemma lfs: \"(m::nat) + 0 = m\"", "proof (induct m)", "  case 0",
    "  show ?case by (rule conjI)", "next", "  case (Suc m)", "  show ?case"]) 1 ["by simp"];

(* ROW8-1 (seventh round): Sledgehammer's line for subgoal i >= 2 with a `using` clause is
   `using <facts> prefer i apply <method>` (sledgehammer_proof_methods.ML:230-245). Its leading
   `using` and `prefer` run at the host, where `prefer 2` sees both subgoals; each closes subgoal 2
   and rests on no sorry, as the wrap says *)
val two_using = lines ["lemma r8u: assumes h: \"(x::nat) = y\" shows \"True & x = y\"",
  "  apply (rule conjI)"];
val _ = checked_case "subgoal 2, using before prefer" two_using 2
  ["using h prefer 2 apply blast", "using h prefer 2 apply metis", "prefer 2 apply (simp add: h)"];
val _ = checked_case "subgoal 1, a using clause, no prefer" two_using 1
  ["apply (rule TrueI)", "using h apply simp"];
(* Sledgehammer with blast as its prover on subgoal 2: with no preplay, the tactic prover prints
   try0's own command (sledgehammer_prover_tactic.ML:68-98, 119-121), and try0 ran on the state's
   first subgoal, so the line is `apply blast` with no `prefer 2`; on subgoal 2 alone it fails, and
   the check says so (unchecked), as Isabelle would fail it there *)
val _ = hammer_case_with "blast" 2 "blast only, subgoal 2, try0's line names no subgoal" two_using;

(* the fill hammer's `del:` (sledgehammer_fill): the theory's own facts and the host's local facts
   whose record holds `skip_proof`, but `this` *)
fun del_answer st =
  #del (IPS_Sorry_Check.sorry_fact_override (Proof.enter_backward (Toplevel.proof_of st)))
  |> map (Facts.ref_name o #1) |> sort_strings |> space_implode "," |> prefix "del=";
fun del_case label host =
  modes |> List.app (fn mode =>
    with_state "del" label mode host (checking mode del_answer));
val del_host = lines ["lemma dh: \"(1::nat) + 1 = 2 & True\"", "proof -",
  "  have h: \"(1::nat) + 1 = 2\" sorry", "  have h2: \"(2::nat) + 2 = 4\" by simp", "  show ?thesis"];
val _ = del_case "the sorried facts of the theory and the host" del_host;

val _ = hammer_case "simp only, two subgoals"
  (lines ["lemma ah: \"rev [] = ([]::nat list) & True\"", "  apply (rule conjI)"]);
val _ = hammer_case "simp only, two subgoals, a simp sorry lemma"
  (lines ["lemma ah2: \"f 3 = 0 & True\"", "  apply (rule conjI)"]);
val _ = hammer_case "simp only, an unrelated have chained beside an obtain sorry"
  (obtain_host "oh" "(y::nat) + 0 = y" ["  have h5: \"(5::nat) + 0 = 5\" by simp"] ^ " using h5");
(* the reviewer's live Rv63Over text at each host /sledgehammer_at can give it *)
val rv63 = lines ["lemma bad_ind2: \"P (0::nat) ==> (!!n. P n ==> P (Suc (Suc n))) ==> P m\" sorry",
  "lemma t: \"(m::nat) + 0 = m\"", "proof (induct m rule: bad_ind2)", "  case 1", "  show ?case by simp",
  "next", "  case (2 n)", "  define k where \"k = Suc (Suc n)\"", "  have hk: \"k + 0 = k\" by simp",
  "  show ?case"];
val _ = hammer_case "simp only, Rv63Over, host show ?case" rv63;
val _ = hammer_case "simp only, Rv63Over, host using hk k_def" (lines [rv63, "  using hk k_def"]);
val _ = hammer_case "simp only, Rv63Over, host using 2" (lines [rv63, "  using 2"]);

val _ = Execution.reset ();

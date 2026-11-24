(* The fill check's answers on fixed cases, run offline (no server, no session build): a theory
   body is run command by command on the HOL heap, and Repl.fill_check / Repl.sorry_culprits are
   asked at the last state. Each answer is printed as one line "CASE <label> => <answers>", which
   tests/fixtures/fill_check_walk.txt records for the host test (tests/test_fill_check_walk.py).
   Run: see tests/ml_harness/README (isabelle process_theories, quick_and_dirty). *)

val thy0 = Theory.begin_theory ("Scratch", Position.none) [\<^theory>];

fun states_of body =
  let
    val trs = Outer_Syntax.parse_text thy0 (fn () => {skip_theory = false, theory = thy0})
      Position.start body;
    fun step tr (st, acc) = let val st' = Toplevel.command_exception tr st in (st', st' :: acc) end;
  in rev (#2 (fold step trs (Toplevel.make_state (SOME (Context.Theory thy0)), []))) end;

val common = cat_lines [
  "consts f :: \"nat => nat\"",
  "lemma m2_false: \"(1::nat) = 2\" sorry",
  "lemma bad [simp]: \"f x = 0\" sorry",
  "lemma good: \"(0::nat) + 0 = 0\" by simp"];

fun last_state body = List.last (states_of (common ^ "\n" ^ body));

(* the "key" part of a local fact's answer names a command by id (PIDE) or by line (here):
   the line is kept, the offsets are not printed, so the record does not move with the text *)
fun scrub s =
  let
    fun one f = if String.isPrefix "offset:" f orelse String.isPrefix "end_offset:" f then NONE else SOME f;
    fun field t = space_implode ";" (map_filter one (space_explode ";" t));
  in space_implode "\t" (map field (space_explode "\t" s)) end;

fun show_answer label res =
  writeln ("CASE " ^ label ^ " => " ^ space_implode " | " (map scrub res));

(* PIDE forks a local `by` (Isabelle2026 proof.ML:1347-1359: Future.proofs_enabled 3, which needs a
   worker task and Interactive.parallel_proofs () >= 3, future.ML:603-604; interactive.ML: 3 in the
   interactive mode when parallel_proofs > 0). A body run in the interactive mode inside a worker
   task forks its local proofs the same way: a proof that fails stays a failed future in the goal
   that encloses it, as in a session's document (fourth fix round A3, SORRY5-1). The task runs in
   a group of its own, so the failed proofs do not fail the harness theory *)
fun forked_last_state body =
  (singleton o Future.forks)
    {name = "forked_last_state", group = SOME (Future.new_group NONE), deps = [], pri = 0,
      interrupts = true}
    (fn () => Interactive.setmp true last_state body)
  |> Future.join;

fun gen_check state_of label body text =
  (case Exn.result (fn () => Repl.fill_check_v5 20 text (state_of body)) () of
    Exn.Res res => show_answer label res
  | Exn.Exn exn => writeln ("CASE " ^ label ^ " => RAISED " ^ Runtime.exn_message exn));

fun gen_tip state_of label body text =
  (case Exn.result (fn () => Repl.sorry_culprits false 1 text (state_of body)) () of
    Exn.Res res => show_answer ("tip " ^ label) (sort_strings res)
  | Exn.Exn exn => writeln ("CASE tip " ^ label ^ " => RAISED " ^ Runtime.exn_message exn));

(* the interactive check of each suggestion, as the sledgehammer query answers it (A2) *)
fun gen_checked state_of label body i methods =
  (case Exn.result (fn () => Repl.checked_methods_v5 i (state_of body) methods) () of
    Exn.Res res =>
      show_answer ("checked " ^ label) (map (fn (m, (k, why)) => k ^ "=" ^ why ^ "\t" ^ m) res)
  | Exn.Exn exn => writeln ("CASE checked " ^ label ^ " => RAISED " ^ Runtime.exn_message exn));

val case_check = gen_check last_state;
val case_tip = gen_tip last_state;
val case_checked = gen_checked last_state;

(* -- the earlier E4 cases -- *)
val _ = case_check "M2 using m2_false by auto" "lemma t1: \"(1::nat) = 2 | False\"" "using m2_false by auto";
val _ = case_check "simp-sorry by auto" "lemma t2: \"f 3 = 0\"" "by auto";
val _ = case_check "ok rev" "lemma t3: \"rev (rev xs) = xs\"" "by simp";
val _ = case_check "ok using good" "lemma t3b: \"(0::nat) + 0 = 0 & True\"" "using good by simp";
val _ = case_check "isar proof resting on m2_false" "lemma t1: \"(1::nat) = 2 | False\""
  "proof -\n  have \"(1::nat) = 2\" using m2_false by simp\n  then show ?thesis by simp\nqed";
val _ = case_check "apply chain ok" "lemma t6: \"rev [] = ([]::nat list) & True\""
  "apply (rule conjI)\napply simp\napply simp\ndone";

val local_body = cat_lines [
  "lemma t4: \"(P::bool) --> P & P\"",
  "proof",
  "  assume p: P",
  "  have h1: \"P\" sorry",
  "  show \"P & P\""];
val _ = case_check "local using h1" local_body "using h1 by simp";
val _ = case_check "local using p ok" local_body "using p by simp";

(* -- SORRY3-2: a fact obtained by `obtain … sorry` -- *)
val obtain_body = cat_lines [
  "lemma e: \"EX n. n < (0::nat)\"",
  "proof -",
  "  obtain k :: nat where hk: \"k < 0\" sorry",
  "  show ?thesis using hk"];
val _ = case_check "SORRY3-2 obtain: show using hk, by blast" obtain_body "by blast";
val _ = case_tip "SORRY3-2 obtain: by blast" obtain_body "by blast";
val _ = case_check "SORRY3-2 obtain: the proof uses hk itself"
  (cat_lines ["lemma e2: \"EX n. n < (0::nat)\"", "proof -",
    "  obtain k :: nat where hk: \"k < 0\" sorry", "  show ?thesis"]) "using hk by blast";
val _ = case_check "obtain: a proof that does not use the obtained fact"
  (cat_lines ["lemma e3: \"EX n. n = (0::nat)\"", "proof -",
    "  obtain k :: nat where hk: \"k < 0\" sorry", "  show ?thesis"]) "by blast";
val _ = case_check "obtain: unnamed obtained fact, chained"
  (cat_lines ["lemma e4: \"EX n. n < (0::nat)\"", "proof -",
    "  obtain k :: nat where \"k < 0\" sorry", "  then show ?thesis"]) "by blast";
val _ = case_check "obtain: a clean proof of the obtain that uses m2_false"
  (cat_lines ["lemma e5: \"EX n. n < (0::nat)\"", "proof -",
    "  obtain k :: nat where hk: \"k < 0\" using m2_false by simp", "  show ?thesis using hk"])
  "by blast";
val _ = case_check "obtain + assume at one level: the plain assumption is not told apart"
  (cat_lines ["lemma e6: \"(P::bool) --> P\"", "proof", "  assume p: P",
    "  obtain k :: nat where hk: \"k < 0\" sorry", "  show P"]) "using p by simp";
val _ = case_check "statement names of an obtain host"
  (cat_lines ["lemma e7: \"EX n. n < (0::nat)\"", "proof -",
    "  obtain k :: nat where hk: \"k < 0\""]) "by blast";

(* -- SORRY3-4: an instance … sorry enters at the close (solve_constraints) -- *)
val inst_body = cat_lines [
  "typedecl foo",
  "instantiation foo :: plus begin",
  "definition plus_foo :: \"foo => foo => foo\" where \"plus_foo x y = x\"",
  "instance ..",
  "end",
  "instance foo :: ab_semigroup_add sorry",
  "declare add.commute [simp]",
  "lemma ti: \"(x::foo) + y = y + x\""];
val _ = case_check "SORRY3-4 instance sorry, by simp" inst_body "by simp";
val _ = case_tip "SORRY3-4 instance sorry, by simp" inst_body "by simp";
val _ = case_check "SORRY3-4 instance sorry, by (rule add.commute)" inst_body "by (rule add.commute)";
val _ = case_check "SORRY3-4 instance sorry, apply (rule add.commute) done" inst_body "apply (rule add.commute)\ndone";
val _ = case_check "SORRY3-4 instance sorry, by (fact add.commute)" inst_body "by (fact add.commute)";
val _ = case_check "SORRY3-4 instance sorry, an Isar proof"
  inst_body "proof -\n  show ?thesis by (rule add.commute)\nqed";

(* -- SORRY3-1: what the host goal already rested on is not the proof's, a reuse is -- *)
val prior_body = cat_lines [
  "consts g :: \"nat => nat\"",
  "lemma b: \"g x = 0\" sorry",
  "lemma a: \"g 1 = 0 & g 2 = 0\"",
  "  apply (rule conjI)",
  "  apply (simp add: b)"];
val _ = case_check "SORRY3-1b reuse of the host's sorry lemma" prior_body "by (simp add: b)";
val _ = case_check "SORRY3-1b a clean proof after a sorry lemma's step"
  (cat_lines ["consts g2 :: \"nat => nat\"", "lemma b2: \"g2 x = 0\" sorry",
    "lemma a2: \"g2 1 = 0 & True\"", "  apply (rule conjI)", "  apply (simp add: b2)"]) "by simp";
val _ = case_check "SORRY3-1a after a subgoal sorry sibling"
  (cat_lines ["lemma a3: \"(1::nat) = 2 & True\"", "  apply (rule conjI)", "  subgoal sorry"])
  "by simp";
val _ = case_check "SORRY3-1c a new unnamed [simp] sorry fact after a subgoal sorry"
  (cat_lines ["consts h :: \"nat => nat\"", "lemma [simp]: \"h 7 = 3\" sorry",
    "lemma a4: \"(1::nat) = 2 & h 7 = 3\"", "  apply (rule conjI)", "  subgoal sorry"]) "by simp";

(* -- SORRY3-3: unnamed facts, calculation, inner sorries -- *)
val _ = case_check "SORRY3-3a unnamed have then show"
  (cat_lines ["lemma p: \"(1::nat) = 1 & True\"", "proof -", "  have \"(1::nat) = 1\" sorry",
    "  then show ?thesis"]) "by simp";
val _ = case_check "SORRY3-3 calculation"
  (cat_lines ["lemma cc: \"(1::nat) = 1 & (2::nat) = 2\"", "proof -", "  have \"(1::nat) = 1\" sorry",
    "  moreover have \"(2::nat) = 2\" by simp", "  ultimately show ?thesis"]) "by simp";

(* -- consider … sorry with proof cases: the rule enters the enclosing goal before the target;
   its case fact is refused like an obtain's (owner, decision 4), and prior names the rule -- *)
val _ = case_check "consider sorry, case a, using a"
  (cat_lines ["lemma q: \"(1::nat) = 2\"", "proof -", "  consider (a) \"(1::nat) = 2\" | (b) \"False\" sorry",
    "  then show ?thesis", "  proof cases", "    case a", "    show ?thesis"]) "using a by simp";
val _ = case_tip "consider sorry, case a, using a"
  (cat_lines ["lemma q0: \"(1::nat) = 2\"", "proof -", "  consider (a) \"(1::nat) = 2\" | (b) \"False\" sorry",
    "  then show ?thesis", "  proof cases", "    case a", "    show ?thesis"]) "using a by simp";
val _ = case_check "consider sorry, case b, a proof that does not use the case fact"
  (cat_lines ["lemma q2: \"(1::nat) = 1\"", "proof -", "  consider (a) \"(1::nat) = 2\" | (b) \"True\" sorry",
    "  then show ?thesis", "  proof cases", "    case b", "    show ?thesis"]) "by simp";
val _ = case_check "consider proved, case a, using a"
  (cat_lines ["lemma q3: \"(n::nat) = n\"", "proof -", "  consider (a) \"n = 0\" | (b) \"n > 0\" by blast",
    "  then show ?thesis", "  proof cases", "    case a", "    show ?thesis"]) "using a by simp";

(* -- enclosing goals: what entered them before the target is the lemma's (prior), not the
   proof's; an earlier sibling's sorry does not make a later case's fact rest on it -- *)
val _ = case_check "induct, a sorry base case, the step uses its hypothesis"
  (cat_lines ["lemma ind: \"(m::nat) + 0 = m\"", "proof (induct m)", "  case 0 show ?case sorry",
    "next", "  case (Suc m)", "  show ?case"]) "using Suc by simp";
val _ = case_check "a sorry induction rule, the step uses its hypothesis"
  (cat_lines ["lemma my_ind: \"P (0::nat) ==> (!!n. P n ==> P (Suc n)) ==> P m\" sorry",
    "lemma ind2: \"(m::nat) + 0 = m\"", "proof (induct m rule: my_ind)", "  case 1 show ?case by simp",
    "next", "  case (2 n)", "  show ?case"]) "using 2 by simp";
val _ = case_check "using a sorry lemma, proof -"
  (cat_lines ["lemma u: \"(1::nat) = 2 --> True\"", "  using m2_false", "proof -", "  show ?thesis"]) "by simp";

(* -- a schematic host goal: the real goal, only what is new is walked -- *)
val _ = case_check "schematic goal"
  (cat_lines ["lemma s: \"EX x::nat. x = 1 & (1::nat) = 2\"", "  apply (rule exI)",
    "  apply (rule conjI)", "  prefer 2", "  apply (rule m2_false)"]) "by (rule refl)";
val _ = case_check "schematic goal, the proof uses m2_false"
  (cat_lines ["lemma s2: \"EX x::nat. x = 1 & (1::nat) = 2\"", "  apply (rule exI)",
    "  apply (rule conjI)"]) "apply (rule refl)\napply (rule m2_false)\ndone";
val _ = case_check "schematic goal with a clean prior"
  (cat_lines ["lemma s3: \"EX x::nat. x = 1 & True\"", "  apply (rule exI)",
    "  apply (rule conjI)"]) "apply (rule refl)\napply (rule TrueI)\ndone";

(* -- subgoal premises are plain -- *)
val _ = case_check "subgoal leaf with premises"
  (cat_lines ["lemma sg: \"(A::bool) --> A & True\"", "  apply (intro impI conjI)", "  subgoal premises prems"])
  "using prems by simp";

(* -- third fix round A2 (SORRY4-2): Sledgehammer's `apply` / `prefer i apply` suggestions on a
   goal with two or more subgoals are checked interactively; an assumption is named as one -- *)
val two_body = cat_lines ["lemma ap: \"rev [] = ([]::nat list) & True\"", "  apply (rule conjI)"];
val _ = case_tip "apply on the first of two subgoals" two_body "apply simp";
val _ = case_tip "prefer 2 apply" two_body "prefer 2 apply simp";
val _ = case_tip "apply resting on a simp sorry lemma"
  (cat_lines ["lemma ap2: \"f 3 = 0 & True\"", "  apply (rule conjI)"]) "apply simp";
val _ = case_checked "apply suggestions on two subgoals"
  (cat_lines ["lemma ap3: \"f 3 = 0 & True\"", "  apply (rule conjI)"]) 1
  ["apply simp", "prefer 2 apply simp", "apply (rule TrueI)"];
val _ = case_checked "an obtained fact is named as an assumption" obtain_body 1 ["by blast"];
val _ = case_checked "a last qed with a method is not checked"
  two_body 1 ["qed simp"];
val _ = case_check "fill: a last apply is not a closed proof" two_body "apply simp";

(* -- the interactive sledgehammer query on such a goal, with try0's methods as its only provers
   (sledgehammer_params; no solver runs): what the live test tests/live/test_sledgehammer_apply_live.py
   asks the server; only the structured lines are printed (the timings vary) -- *)
fun case_hammer label body =
  (case Exn.result (fn () => Repl.sledgehammer_results 20 1 (last_state body)) () of
    Exn.Res res =>
      show_answer ("hammer " ^ label)
        (filter (fn l => exists (fn p => String.isPrefix p l)
          ["outcome=", "method=", "rests_on_sorry=", "unchecked="]) res)
  | Exn.Exn exn => writeln ("CASE hammer " ^ label ^ " => RAISED " ^ Runtime.exn_message exn));
val _ = case_hammer "simp only, two subgoals"
  (cat_lines ["sledgehammer_params [provers = \"simp\"]",
    "lemma ah: \"rev [] = ([]::nat list) & True\"", "  apply (rule conjI)"]);
val _ = case_hammer "simp only, two subgoals, a simp sorry lemma"
  (cat_lines ["sledgehammer_params [provers = \"simp\"]",
    "lemma ah2: \"f 3 = 0 & True\"", "  apply (rule conjI)"]);

(* -- fourth fix round A3 (SORRY5-1): an earlier sibling whose forked proof failed is in the goal
   that encloses a later case. It never makes the check fail: the proof is judged as usual, and
   the failure is reported apart ("prior=a proof that failed"), never as a sorry; the interactive
   check reads no prior. Its control: the same text with the sibling's proof fixed -- *)
fun failed_case0 proof = cat_lines ["lemma lf: \"(m::nat) + 0 = m\"", "proof (induct m)",
  "  case 0", "  show ?case " ^ proof, "next", "  case (Suc m)", "  show ?case"];
val _ = gen_check forked_last_state "forked: a failed earlier case, the later case's clean proof"
  (failed_case0 "by (rule conjI)") "by simp";
val _ = gen_tip forked_last_state "forked: a failed earlier case, the later case's clean proof"
  (failed_case0 "by (rule conjI)") "by simp";
val _ = gen_checked forked_last_state "forked: a failed earlier case, the later case's clean proof"
  (failed_case0 "by (rule conjI)") 1 ["by simp"];
val _ = gen_check forked_last_state "forked: the earlier case proved, the later case's clean proof"
  (failed_case0 "by simp") "by simp";
val _ = gen_checked forked_last_state "forked: the earlier case proved, the later case's clean proof"
  (failed_case0 "by simp") 1 ["by simp"];
val _ = gen_check forked_last_state "forked: a failed obtain, a proof that uses its fact"
  (cat_lines ["lemma ef: \"EX n. n < (0::nat)\"", "proof -",
    "  obtain k :: nat where hk: \"k < 0\" by simp", "  show ?thesis using hk"]) "by blast";
fun gen_hammer state_of label body =
  (case Exn.result (fn () => Repl.sledgehammer_results 20 1 (state_of body)) () of
    Exn.Res res =>
      show_answer ("hammer " ^ label)
        (filter (fn l => exists (fn p => String.isPrefix p l)
          ["outcome=", "method=", "rests_on_sorry=", "unchecked=", "may_rest_on="]) res)
  | Exn.Exn exn => writeln ("CASE hammer " ^ label ^ " => RAISED " ^ Runtime.exn_message exn));
val _ = gen_hammer forked_last_state "simp only, forked: a failed earlier case"
  ("sledgehammer_params [provers = \"simp\"]\n" ^ failed_case0 "by (rule conjI)");
(* the forked proofs are registered with the batch execution (execution.ML, `fork`), which reports
   the failed ones when the session ends (build.ML: Execution.reset); they are the cases' own: drop
   them, so the harness session ends as it did *)
val _ = Execution.reset ();

(* -- fourth fix round A4 (SORRY5-2, SORRY5-3; owner Q2 (a), decision 4 for every rule that rests
   on sorry, in Isar and apply style): a case premise is an assumption EQUAL to a premise of the
   case's subgoal as instantiated in the enclosing goal; the rule behind it is a theorem node of
   that goal whose premise states it. Run as before (not forked), and again forked at the end
   of this file (fifth fix round A2: a session's document forks) -- *)
val a4_cases = Unsynchronized.ref ([]: (bool * string * string * string) list);
fun a4_check label body text = (case_check label body text; a4_cases := (false, label, body, text) :: ! a4_cases);
fun a4_tip label body text = (case_tip label body text; a4_cases := (true, label, body, text) :: ! a4_cases);
val my_ind = "lemma my_ind: \"P (0::nat) ==> (!!n. P n ==> P (Suc n)) ==> P m\" sorry";
(* SORRY5-2 (1): a raw block between the target and the case *)
fun raw_consider rule_proof = cat_lines ["lemma rb: \"(x::nat) = x\"", "proof -",
  "  consider (a) \"(x::nat) = 0\" | (b) \"(x::nat) = 1\" " ^ rule_proof, "  then show ?thesis",
  "  proof cases", "    case a", "    show ?thesis", "    proof -", "      { have h: \"x = (0::nat)\""];
val _ = a4_check "raw block: consider sorry, case a, using a" (raw_consider "sorry") "using a by simp";
val _ = a4_tip "raw block: consider sorry, case a, using a" (raw_consider "sorry") "using a by simp";
val _ = a4_check "raw block: consider proved, case a, using a"
  (cat_lines ["lemma rc: \"(x::nat) = x\"", "proof -",
    "  consider (a) \"(x::nat) = 0\" | (b) \"(x::nat) > 0\" by blast", "  then show ?thesis",
    "  proof cases", "    case a", "    show ?thesis", "    proof -", "      { have h: \"x = (0::nat)\""])
  "using a by simp";
(* SORRY5-2 (2): a rule stated with object-level connectives: induct leaves its case as
   `ALL n. ... --> ...` (induct.ML rulifies only its own connectives), proved by `intro allI impI`
   below it: the hypothesis is a premise of the case once rulified *)
val my_ind2 = "lemma my_ind2: \"P (0::nat) ==> (ALL n. P n --> P (Suc n)) ==> P m\" sorry";
val _ = a4_check "a sorry induction rule with ALL and -->, the step uses its hypothesis"
  (cat_lines [my_ind2, "lemma ia: \"(m::nat) + 0 = m\"", "proof (induct m rule: my_ind2)",
    "  case 1 show ?case by simp", "next", "  case 2", "  show ?case", "  proof (intro allI impI)",
    "    fix n :: nat", "    assume ih: \"n + 0 = n\"", "    show \"Suc n + 0 = Suc n\""])
  "using ih by simp";
val _ = a4_check "apply induct rule with ALL and -->: a sorry rule, subgoal premises"
  (cat_lines [my_ind2, "lemma ia2: \"(m::nat) + 0 = m\"", "  apply (induct m rule: my_ind2)",
    "   apply simp", "  apply (intro allI impI)", "  subgoal premises p"]) "using p by simp";
(* SORRY5-2 (3): apply style, the premise through `subgoal premises` *)
val _ = a4_check "apply induct rule: a sorry rule, subgoal premises"
  (cat_lines [my_ind, "lemma ib: \"(m::nat) + 0 = m\"", "  apply (induct m rule: my_ind)",
    "   apply simp", "  subgoal premises p"]) "using p by simp";
val _ = a4_check "apply cases rule: a sorry rule, subgoal premises"
  (cat_lines ["lemma my_cases: \"(P ==> Q) ==> (~ P ==> Q) ==> Q\" sorry",
    "lemma ic: \"(x::nat) = x\"", "  apply (cases rule: my_cases[of \"x = 0\"])",
    "  subgoal premises p"]) "using p by simp";
val _ = a4_check "apply induct, a clean rule, subgoal premises"
  (cat_lines ["lemma id0: \"(m::nat) + 0 = m\"", "  apply (induct m)", "   apply simp",
    "  subgoal premises p"]) "using p by simp";
(* `proof (rule r)`, its premise assumed by `fix`/`assume` *)
val _ = a4_check "proof (rule r), a sorry rule, fix and assume"
  (cat_lines [my_ind, "lemma ie: \"(m::nat) + 0 = m\"",
    "proof (rule my_ind[of \"%x. x + 0 = x\"])", "  show \"(0::nat) + 0 = 0\" by simp", "next",
    "  fix n :: nat", "  assume ih: \"n + 0 = n\"", "  show \"Suc n + 0 = Suc n\""]) "using ih by simp";
(* inside the case, a `have` before the `show`: the subgoal is still open *)
val _ = a4_check "a sorry induction rule, a have inside the case uses its hypothesis"
  (cat_lines [my_ind, "lemma ig: \"(m::nat) + 0 = m\"", "proof (induct m rule: my_ind)",
    "  case 1 show ?case by simp", "next", "  case (2 n)", "  have h: \"Suc n + 0 = Suc n\""])
  "using 2 by simp";
(* SORRY5-3: an obtained fact of the case block is no case premise *)
val _ = a4_check "a sorry induction rule, an obtained fact of the case is no case premise"
  (cat_lines [my_ind, "lemma ih: \"(m::nat) + 0 = m\"", "proof (induct m rule: my_ind)",
    "  case 1 show ?case by simp", "next", "  case (2 n)",
    "  obtain k :: nat where hk: \"k = 0\" by blast", "  show ?case"]) "using hk by simp";
(* f.induct after `termination sorry`: the step's hypothesis rests on the termination's sorry
   (blast, not simp: g.simps rest on it too) *)
val _ = a4_check "f.induct after termination sorry, the step uses its hypothesis"
  (cat_lines ["function g :: \"nat => nat\" where \"g 0 = 0\" | \"g (Suc n) = g n\"",
    "  by pat_completeness auto", "termination sorry", "lemma ij: \"g n = g n\"",
    "proof (induct n rule: g.induct)", "  case 1 show ?case by blast", "next", "  case (2 n)",
    "  show ?case"]) "using 2 by blast";

(* -- fifth fix round A1 (SORRY6-1, a known limit; owner, 2026-11-24, Q1 (b): kept as Isabelle shows
   it): a goal or block level that holds a proof that failed is read as one theorem (Isabelle2026
   thm.ML:829-837, 1186-1191; proofterm.ML:274-283, 1998-2000: Thm.proof_body_of and Thm.thm_deps
   consolidate the whole derivation and raise when any node failed), so a sorry there is not seen:
   the answers name only "a proof that failed". The reviewer's cases (a)-(d), forked as in a
   session's document, and the controls of (a) and (b) (the earlier case proved: refused) -- *)
fun failed_case1 proof = cat_lines [my_ind, "lemma lfi: \"(m::nat) + 0 = m\"",
  "proof (induct m rule: my_ind)", "  case 1 show ?case " ^ proof, "next", "  case (2 n)", "  show ?case"];
val _ = gen_check forked_last_state "SORRY6-1 forked: a failed case 1, a sorry rule, the step uses its hypothesis"
  (failed_case1 "by (rule conjI)") "using 2 by simp";
val _ = gen_tip forked_last_state "SORRY6-1 forked: a failed case 1, a sorry rule, the step uses its hypothesis"
  (failed_case1 "by (rule conjI)") "using 2 by simp";
val _ = gen_checked forked_last_state "SORRY6-1 forked: a failed case 1, a sorry rule, the step uses its hypothesis"
  (failed_case1 "by (rule conjI)") 1 ["using 2 by simp"];
val _ = gen_check forked_last_state "SORRY6-1 control forked: case 1 proved, a sorry rule, the step uses its hypothesis"
  (failed_case1 "by simp") "using 2 by simp";
val _ = gen_checked forked_last_state "SORRY6-1 control forked: case 1 proved, a sorry rule, the step uses its hypothesis"
  (failed_case1 "by simp") 1 ["using 2 by simp"];
fun consider_failed_a proof = cat_lines ["lemma qf: \"(x::nat) = x\"", "proof -",
  "  consider (a) \"(x::nat) = 0\" | (b) \"(x::nat) > 0\" sorry", "  then show ?thesis",
  "  proof cases", "    case a show ?thesis " ^ proof, "  next", "    case b", "    show ?thesis"];
val _ = gen_check forked_last_state "SORRY6-1 forked: consider sorry, a failed case a, case b uses b"
  (consider_failed_a "by (rule conjI)") "using b by simp";
val _ = gen_checked forked_last_state "SORRY6-1 forked: consider sorry, a failed case a, case b uses b"
  (consider_failed_a "by (rule conjI)") 1 ["using b by simp"];
val _ = gen_check forked_last_state "SORRY6-1 control forked: consider sorry, case a proved, case b uses b"
  (consider_failed_a "by simp") "using b by simp";
val _ = gen_check forked_last_state "SORRY6-1 forked: a failed obtain and an obtain sorry at one level"
  (cat_lines ["lemma eo: \"EX n. n < (0::nat)\"", "proof -",
    "  obtain j :: nat where hj: \"j = j\" by (rule conjI)",
    "  obtain k :: nat where hk: \"k < 0\" sorry", "  show ?thesis using hk"]) "by blast";
val _ = gen_check forked_last_state "SORRY6-1 forked: a sorry case a, a failed case b, case c clean"
  (cat_lines ["lemma q3f: \"(x::nat) = x\"", "proof -",
    "  consider (a) \"(x::nat) = 0\" | (b) \"(x::nat) = 1\" | (c) \"(x::nat) > 1\" by fastforce",
    "  then show ?thesis", "  proof cases", "    case a show ?thesis sorry", "  next",
    "    case b show ?thesis by (rule conjI)", "  next", "    case c", "    show ?thesis"]) "by simp";
val _ = Execution.reset ();

(* -- fifth fix round A2 (SORRY6-4, RV6-1; owner, 2026-11-24, Q2 (a), Q8-3 (i) and the first
   priority: refuse only what Isabelle's records show). Each case in both modes: [forked] as a
   session's document runs it (a local `by`, an obtain's or consider's proof are proved in
   parallel, Goal.future_result lists every assumption of the block), [not forked] (each theorem
   holds only what its proof used). A sorry assumption that reaches the proof only through a
   theorem proved in parallel is named ("may_rest_on="), never refused; a direct use, a theorem
   not proved in parallel and an oracle are refused -- *)
fun both_check label body text =
  (gen_check forked_last_state (label ^ " [forked]") body text;
   gen_check last_state (label ^ " [not forked]") body text);
fun both_checked label body methods =
  (gen_checked forked_last_state (label ^ " [forked]") body 1 methods;
   gen_checked last_state (label ^ " [not forked]") body 1 methods);
(* RV6-1: the reviewer's cases, an `obtain … sorry` block and its `have … sorry` counterpart *)
fun blk intro tail = cat_lines (["lemma ob: \"(y::nat) + 0 = y\"", "proof -", intro] @ tail @ ["  show ?thesis"]);
val obt = "  obtain k :: nat where hk: \"k > 100\" sorry";
val hav = "  have hk: \"(7::nat) > 100\" sorry";
val unrel = ["  have h5: \"(5::nat) + 0 = 5\" by simp"];
val _ = both_check "RV6-1 obtain sorry, an unrelated have h5 used" (blk obt unrel) "using h5 by simp";
val _ = both_checked "RV6-1 obtain sorry, an unrelated have h5 used" (blk obt unrel) ["using h5 by simp"];
val _ = both_check "RV6-1 have sorry, an unrelated have h5 used" (blk hav unrel) "using h5 by simp";
val _ = both_check "RV6-1 obtain sorry, h5 derived from hk" (blk obt ["  have h5: \"k > 50\" using hk by simp"])
  "using h5 by simp";
val _ = both_checked "RV6-1 obtain sorry, h5 derived from hk"
  (blk obt ["  have h5: \"k > 50\" using hk by simp"]) ["using h5 by simp"];
val _ = both_check "RV6-1 have sorry, h5 derived from hk"
  (blk hav ["  have h5: \"(7::nat) > 50\" using hk by simp"]) "using h5 by simp";
val _ = both_check "RV6-1 obtain sorry, hk used directly" (blk obt []) "using hk by simp";
val _ = both_check "RV6-1 have sorry, hk used directly" (blk hav []) "using hk by simp";
val _ = both_check "RV6-1 obtain sorry, hk used directly beside h5" (blk obt unrel) "using hk h5 by simp";
val _ = both_checked "RV6-1 obtain sorry, hk used directly beside h5" (blk obt unrel) ["using hk h5 by simp"];
(* RV6-1 in a case of a sorry rule (the reviewer's live Rv63Over shape) *)
fun rule_case tail = cat_lines ([my_ind, "lemma lo: \"(m::nat) + 0 = m\"", "proof (induct m rule: my_ind)",
  "  case 1 show ?case by simp", "next", "  case (2 n)"] @ tail @ ["  show ?case"]);
val _ = both_check "RV6-1 sorry rule, an unrelated have used"
  (rule_case ["  have hk: \"(5::nat) + 0 = 5\" by simp"]) "using hk by simp";
val _ = both_checked "RV6-1 sorry rule, an unrelated have used"
  (rule_case ["  have hk: \"(5::nat) + 0 = 5\" by simp"]) ["using hk by simp"];
val _ = both_check "RV6-1 sorry rule, a have derived from the hypothesis"
  (rule_case ["  have hk: \"Suc n + 0 = Suc n\" using 2 by simp"]) "using hk by simp";
val _ = both_check "RV6-1 sorry rule, the hypothesis used directly" (rule_case []) "using 2 by simp";
(* SORRY6-4: a fact an obtain or a consider derives from a fact resting on sorry *)
fun chain inner = cat_lines ["lemma oc: \"EX n. n < (0::nat)\"", "proof -",
  "  obtain k :: nat where hk: \"k < 0\" sorry", "  show ?thesis", "  proof -", inner, "    show ?thesis"];
val _ = both_check "SORRY6-4 obtain chain: a nested obtain uses hk, the target uses hj"
  (chain "    obtain j :: nat where hj: \"j < 0\" using hk by blast") "using hj by blast";
val _ = both_checked "SORRY6-4 obtain chain: a nested obtain uses hk, the target uses hj"
  (chain "    obtain j :: nat where hj: \"j < 0\" using hk by blast") ["using hj by blast"];
val _ = both_check "SORRY6-4 the same fact by have"
  (chain "    have hj: \"k < 0\" using hk by blast") "using hj by blast";
val _ = both_check "SORRY6-4 a nested obtain that does not use hk"
  (cat_lines ["lemma oz: \"EX n. n = (0::nat)\"", "proof -",
    "  obtain k :: nat where hk: \"k < 0\" sorry", "  show ?thesis", "  proof -",
    "    obtain j :: nat where hj: \"j = 0\" by blast", "    show ?thesis"]) "using hj by blast";
val _ = both_check "SORRY6-4 a consider derived from hk, its case fact used"
  (cat_lines ["lemma qh: \"EX n. n ~= (0::nat)\"", "proof -",
    "  obtain k :: nat where hk: \"k > 5\" sorry", "  consider (a) \"k ~= 0\" using hk by auto",
    "  then show ?thesis", "  proof cases", "    case a", "    show ?thesis"]) "using a by blast";
val _ = both_check "SORRY6-4 decision 4: an obtain in the case uses the hypothesis, the target uses its fact"
  (rule_case ["  obtain j :: nat where hj: \"j + 0 = n\" using 2 by blast"]) "using hj by simp";
(* the interactive query, try0's simp as its only prover, on the RV6-1 shape with h5 chained: the
   suggestion is offered and named ("may_rest_on=<fact>\t<via>\t<method>") *)
fun hammer_h5 state_of mode =
  gen_hammer state_of ("simp only, RV6-1 obtain sorry, an unrelated have h5 chained [" ^ mode ^ "]")
    (cat_lines ["sledgehammer_params [provers = \"simp\"]", "lemma obh: \"(y::nat) + 0 = y\"", "proof -",
      obt, "  have h5: \"(5::nat) + 0 = 5\" by simp", "  show ?thesis using h5"]);
val _ = hammer_h5 forked_last_state "forked";
val _ = hammer_h5 last_state "not forked";
(* the check itself in a worker, interactive, as the server's query runs (a print function of the
   document): a `by` inside a found Isar proof is proved in parallel too, so its fact is judged as
   any theorem proved in parallel (known limit 6) *)
fun worker_check label body text =
  (case Exn.result (fn () =>
      (singleton o Future.forks)
        {name = "worker_check", group = SOME (Future.new_group NONE), deps = [], pri = 0,
          interrupts = true}
        (fn () => Interactive.setmp true (fn () => Repl.fill_check_v5 20 text (last_state body)) ())
      |> Future.join) () of
    Exn.Res res => show_answer (label ^ " [checked in a worker]") res
  | Exn.Exn exn => writeln ("CASE " ^ label ^ " [checked in a worker] => RAISED " ^ Runtime.exn_message exn));
fun isar_inner have_line =
  "proof -\n  " ^ have_line ^ "\n  then show ?thesis by simp\nqed";
val _ = worker_check "RV6-1 obtain sorry, a found Isar proof whose have is unrelated" (blk obt [])
  (isar_inner "have h6: \"(6::nat) + 0 = 6\" by simp");
val _ = gen_check last_state "RV6-1 obtain sorry, a found Isar proof whose have is unrelated [not forked]"
  (blk obt []) (isar_inner "have h6: \"(6::nat) + 0 = 6\" by simp");
val _ = worker_check "RV6-1 obtain sorry, a found Isar proof whose have uses hk" (blk obt [])
  (isar_inner "have h6: \"k > 50\" using hk by simp");
val _ = gen_check last_state "RV6-1 obtain sorry, a found Isar proof whose have uses hk [not forked]"
  (blk obt []) (isar_inner "have h6: \"k > 50\" using hk by simp");
(* the fourth round's A4 cases, forked (A2: they were recorded not forked only) *)
val _ = List.app (fn (tip, label, body, text) =>
    if tip then gen_tip forked_last_state (label ^ " [forked]") body text
    else gen_check forked_last_state (label ^ " [forked]") body text)
  (rev (! a4_cases));
(* the interactive query on the reviewer's live Rv63Over text (a sorry rule's case, `define k`, an
   unrelated `have hk … by simp`), at each host the case can give it. `/sledgehammer_at` hosts on
   the command at a line's first non-blank column (Document_Utils.command_containing_line), so for
   the line `  show ?case using hk k_def` that is `show ?case`, before the `using` command: there
   the goal `Suc (Suc n) + 0 = Suc (Suc n)` needs no fact and `by simp` uses none (clean, as on
   76b802d); after `using hk k_def` the chained facts are used (forked: the case premise `2` is
   named through hk's parallel proof); after `using 2` it is a direct use (refused) *)
val rv63 = ["sledgehammer_params [provers = \"simp\"]",
  "lemma bad_ind2: \"P (0::nat) ==> (!!n. P n ==> P (Suc (Suc n))) ==> P m\" sorry",
  "lemma t: \"(m::nat) + 0 = m\"", "proof (induct m rule: bad_ind2)", "  case 1", "  show ?case by simp",
  "next", "  case (2 n)", "  define k where \"k = Suc (Suc n)\"", "  have hk: \"k + 0 = k\" by simp",
  "  show ?case"];
fun hammer_rv63 label tail =
  (gen_hammer forked_last_state (label ^ " [forked]") (cat_lines (rv63 @ tail));
   gen_hammer last_state (label ^ " [not forked]") (cat_lines (rv63 @ tail)));
val _ = hammer_rv63 "simp only, Rv63Over, host show ?case (the line's first command)" [];
val _ = hammer_rv63 "simp only, Rv63Over, host using hk k_def" ["  using hk k_def"];
val _ = hammer_rv63 "simp only, Rv63Over, host using 2" ["  using 2"];
val _ = Execution.reset ();

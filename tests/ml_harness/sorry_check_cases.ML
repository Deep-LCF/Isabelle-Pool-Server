(* The sorry check's offline harness (design A, round 2 fixes 6): the modes, the helpers and the
   cases. Every case runs in three modes, which must give the same answer:
   [plain]                         the document run with no parallel proofs, as a session with
                                   ISABELLE_PARALLEL_PROOFS=0 runs it (interactive, parallel_proofs
                                   0: nothing forks, interactive.ML:30-38, future.ML:594-604); the
                                   check in the harness's thread;
   [parallel]                      the document run in an interactive worker task, as a session's
                                   document runs by default: a local or global `by` is proved in
                                   parallel (proof.ML:1347-1369, Goal.future_result goal.ML:
                                   112-147); the check in the harness's thread;
   [parallel, check in a worker]   as [parallel], and the check run in an interactive worker task,
                                   as a PIDE query's print function runs (execution.ML:204-213).
   Every case text starts with `declare [[quick_and_dirty = false]]`, as a session runs
   (prover/prover_sessions.scala, REPL-33): `sorry` is allowed by the interactive mode (method.ML:155-158),
   and no package proof cheats (Goal.prove_sorry, goal.ML:245-250). The answers are printed as
   "CASE <kind> <label> [<mode>] => <answer>"; tests/test_sorry_check_record.py asserts every line
   of the record (tests/fixtures/sorry_check_record.txt). Run: tests/ml_harness/run_in_container.sh
   (isabelle process_theories on the HOL heap, no build). *)

val thy0 = Theory.begin_theory ("Scratch", Position.none) [\<^theory>];

fun states_of body =
  let
    val trs = Outer_Syntax.parse_text thy0 (fn () => {skip_theory = false, theory = thy0})
      Position.start body;
    fun step tr (st, acc) = let val st' = Toplevel.command_exception tr st in (st', st' :: acc) end;
  in rev (#2 (fold step trs (Toplevel.make_state (SOME (Context.Theory thy0)), []))) end;

(* lines 1-5; a case's own text starts at line 6 *)
val common = cat_lines [
  "consts f :: \"nat => nat\"",
  "lemma m2_false: \"(1::nat) = 2\" sorry",
  "lemma bad [simp]: \"f x = 0\" sorry",
  "lemma good: \"(0::nat) + 0 = 0\" by simp",
  "declare [[quick_and_dirty = false]]"];

datatype mode = Plain | Parallel | Worker;
val modes = [Plain, Parallel, Worker];
fun mode_name Plain = "plain"
  | mode_name Parallel = "parallel"
  | mode_name Worker = "parallel, check in a worker";

fun in_worker f x =
  (singleton o Future.forks)
    {name = "sorry_check_harness", group = SOME (Future.new_group NONE), deps = [], pri = 0,
      interrupts = true}
    (fn () => f x)
  |> Future.join;

(* the document's last state in a mode *)
fun last_state mode body =
  let val run = Interactive.setmp true (fn b => List.last (states_of (common ^ "\n" ^ b))) in
    (case mode of
      Plain => Interactive.setmp_parallel_proofs 0 run body
    | _ => in_worker run body)
  end;

(* a check run as the mode runs it *)
fun checking mode f x =
  (case mode of
    Worker => in_worker (Interactive.setmp true f) x
  | _ => f x);

fun one_line s = translate_string (fn "\n" => " " | "\t" => " " | c => c) s;

fun message exn =
  (case split_lines (XML.content_of (YXML.parse_body (Runtime.exn_message exn))) of
    l :: _ => l
  | [] => "failed");

(* where a name was bound: the line only (offsets move with the text) *)
fun scrub field =
  space_implode ";" (filter (String.isPrefix "line:") (space_explode ";" field));

fun print_case kind label mode answer =
  writeln ("CASE " ^ kind ^ " " ^ label ^ " [" ^ mode_name mode ^ "] => " ^ one_line answer);

(* each mode's document, or the error at which a document with no parallel proofs stops *)
fun with_state kind label mode body f =
  (case Exn.result (last_state mode) body of
    Exn.Exn exn => print_case kind label mode ("document stops: " ^ message exn)
  | Exn.Res st =>
      print_case kind label mode (case Exn.result f st of
        Exn.Res s => s
      | Exn.Exn exn => "RAISED " ^ message exn));

(* the mode facts: which mode forks *)
fun mode_facts () =
  "proofs_level=" ^ string_of_int (Proofterm.get_proofs_level ()) ^
  " interactive=" ^ Bool.toString (Interactive.enabled ()) ^
  " parallel_proofs()=" ^ string_of_int (Interactive.parallel_proofs ()) ^
  " worker=" ^ Bool.toString (is_some (Future.worker_task ())) ^
  " fork_by=" ^ Bool.toString (Future.proofs_enabled 3);

val _ = modes |> List.app (fn mode =>
  (print_case "mode" "document" mode
    ((case mode of
        Plain => Interactive.setmp true (Interactive.setmp_parallel_proofs 0 mode_facts) ()
      | _ => in_worker (Interactive.setmp true mode_facts) ()));
   print_case "mode" "check" mode (checking mode mode_facts ())));


(* === the cases: each a row (the found proof `text` checked at the host, the state after `host`)
   and a lemma (the record of `facts` after host, text and rest) === *)

type case_ = {label: string, host: string, text: string, rest: string, facts: string list,
  isar: bool};

fun lines ls = cat_lines ls;
val my_ind = "lemma my_ind: \"P (0::nat) ==> (!!n. P n ==> P (Suc n)) ==> P m\" sorry";
fun inst_body name = lines [
  "typedecl foo",
  "instantiation foo :: plus begin",
  "definition plus_foo :: \"foo => foo => foo\" where \"plus_foo x y = x\"",
  "instance ..",
  "end",
  "instance foo :: ab_semigroup_add sorry",
  "declare add.commute [simp]",
  "lemma " ^ name ^ ": \"(x::foo) + y = y + x\""];
fun obtain_host name stmt more = lines ([
  "lemma " ^ name ^ ": \"" ^ stmt ^ "\"", "proof -",
  "  obtain k :: nat where hk: \"k > 100\" sorry"] @ more @ ["  show ?thesis"]);
fun consider_host name extra stmt a b =
  lines (extra @ ["lemma " ^ name ^ ": \"" ^ stmt ^ "\"", "proof -",
    "  consider (a) \"" ^ a ^ "\" | (b) \"" ^ b ^ "\" sorry", "  then show ?thesis",
    "  proof cases", "    case a", "    show ?thesis"]);
fun consider_rest b_proof = lines ["  next", "    case b", "    show ?thesis " ^ b_proof, "  qed", "qed"];
fun isar_proof have_line = "proof -\n  " ^ have_line ^ "\n  then show ?thesis by blast\nqed";

val cases: case_ list = [
  (* clean controls *)
  {label = "clean: by simp", host = "lemma c1: \"rev (rev xs) = (xs::nat list)\"",
    text = "by simp", rest = "", facts = ["c1"], isar = false},
  {label = "clean: using a clean lemma", host = "lemma c2: \"(0::nat) + 0 = 0 & True\"",
    text = "using good by simp", rest = "", facts = ["c2"], isar = false},
  {label = "clean: an Isar proof", host = "lemma c3: \"(2::nat) + 2 = 4 & True\"",
    text = "proof -\n  have \"(2::nat) + 2 = 4\" by simp\n  then show ?thesis by simp\nqed",
    rest = "", facts = ["c3"], isar = false},
  {label = "clean: an apply chain on two subgoals",
    host = lines ["lemma c4: \"rev [] = ([]::nat list) & True\"", "  apply (rule conjI)"],
    text = "apply simp\napply simp\ndone", rest = "", facts = ["c4"], isar = false},
  {label = "clean: a have host",
    host = lines ["lemma c5: \"(1::nat) + 1 = 2 & True\"", "proof -", "  have h: \"(1::nat) + 1 = 2\""],
    text = "by simp", rest = lines ["  then show ?thesis by simp", "qed"], facts = ["c5"],
    isar = true},
  (* a theorem resting on sorry, used by the found proof (a theorem node: refused) *)
  {label = "a sorry lemma used by name", host = "lemma d1: \"(1::nat) = 2 | False\"",
    text = "using m2_false by auto", rest = "", facts = ["d1"], isar = false},
  {label = "a simp rule resting on sorry", host = "lemma d2: \"f 3 = 0\"",
    text = "by auto", rest = "", facts = ["d2"], isar = false},
  {label = "an Isar proof resting on a sorry lemma", host = "lemma d3: \"(1::nat) = 2 | False\"",
    text = "proof -\n  have \"(1::nat) = 2\" using m2_false by simp\n  then show ?thesis by simp\nqed",
    rest = "", facts = ["d3"], isar = false},
  {label = "a have host, the proof uses a sorry lemma",
    host = lines ["lemma d4: \"(1::nat) + 1 = 2 & True\"", "proof -", "  have h: \"(1::nat) + 1 = 2\""],
    text = "using m2_false by simp", rest = lines ["  then show ?thesis by simp", "qed"],
    facts = ["d4"], isar = true},
  {label = "a have sorry fact used (ISA-1)",
    host = lines ["lemma h1: \"(1::nat) + 1 = 2 & True\"", "proof -",
      "  have h: \"(1::nat) + 1 = 2\" sorry", "  show ?thesis"],
    text = "using h by simp", rest = "qed", facts = ["h1"], isar = true},
  {label = "a have sorry fact not used (ISA-1c)",
    host = lines ["lemma h2: \"(2::nat) + 2 = 4\"", "proof -",
      "  have h: \"(1::nat) + 1 = 2\" sorry", "  show ?thesis"],
    text = "by simp", rest = "qed", facts = ["h2"], isar = true},
  {label = "a lemma that keeps a sorry, used (SORRY3-1a)",
    host = lines ["lemma ha: \"True & (1::nat) = 2\"", "  apply (rule conjI)", "  subgoal by simp",
      "  sorry", "lemma hc: \"(1::nat) = 2\""],
    text = "using ha by simp", rest = "", facts = ["ha", "hc"], isar = false},
  {label = "control: that lemma with both subgoals proved (SORRY3-1a)",
    host = lines ["lemma ha0: \"True & (1::nat) = 1\"", "  apply (rule conjI)", "  subgoal by simp",
      "  by simp", "lemma hc0: \"(1::nat) = 1\""],
    text = "using ha0 by simp", rest = "", facts = ["ha0", "hc0"], isar = false},
  {label = "instance sorry, by (rule add.commute) (SORRY3-4)", host = inst_body "ti",
    text = "by (rule add.commute)", rest = "", facts = ["ti"], isar = false},
  {label = "instance sorry, by simp (SORRY3-4)", host = inst_body "ti2",
    text = "by simp", rest = "", facts = ["ti2"], isar = false},
  {label = "f.simps after termination sorry",
    host = lines ["function g2 :: \"nat => nat\" where \"g2 0 = 0\" | \"g2 (Suc n) = g2 n\"",
      "  by pat_completeness auto", "termination sorry", "lemma i3: \"g2 (Suc 0) = 0\""],
    text = "by simp", rest = "", facts = ["i3"], isar = false},
  (* an assumption whose rule rests on sorry (a hypothesis: the row is proved, the lemma is not) *)
  {label = "obtain sorry, the proof uses the fact (SORRY3-2, ISA-3)",
    host = obtain_host "o1" "EX n. n > (100::nat)" [], text = "using hk by blast", rest = "qed",
    facts = ["o1"], isar = true},
  {label = "obtain sorry, the proof does not use the fact (ISA-3c)",
    host = obtain_host "o2" "EX n. n = (0::nat)" [], text = "by blast", rest = "qed",
    facts = ["o2"], isar = true},
  {label = "the obtain chain (SORRY6-4)",
    host = obtain_host "o3" "EX n. n > (100::nat)"
      ["  obtain j :: nat where hj: \"j > 100\" using hk by blast"],
    text = "using hj by blast", rest = "qed", facts = ["o3"], isar = true},
  {label = "a found Isar proof whose have uses the obtained fact (SORRY7-1)",
    host = obtain_host "o4" "EX n. n > (50::nat)" [],
    text = isar_proof "have h6: \"k > 50\" using hk by simp", rest = "qed", facts = ["o4"],
    isar = true},
  {label = "a found Isar proof whose have is unrelated (RV6-1)",
    host = obtain_host "o4b" "EX n. n > (50::nat)" [],
    text = isar_proof "have h6: \"(51::nat) > 50\" by simp", rest = "qed", facts = ["o4b"],
    isar = true},
  {label = "an unrelated have beside an obtain sorry (RV6-1, ISA-P1)",
    host = obtain_host "o5" "(y::nat) + 0 = y" ["  have h5: \"(5::nat) + 0 = 5\" by simp"],
    text = "using h5 by simp", rest = "qed", facts = ["o5"], isar = true},
  {label = "a have derived from the obtained fact (ISA-P2)",
    host = obtain_host "o6" "EX n. n > (50::nat)" ["  have h5: \"k > 50\" using hk by simp"],
    text = "using h5 by blast", rest = "qed", facts = ["o6"], isar = true},
  {label = "consider sorry, a case fact used (decision 4, ISA-4)",
    host = consider_host "q1" [] "(x::nat) + 0 = x" "x = (0::nat)" "x > (0::nat)",
    text = "using a by simp", rest = consider_rest "by simp", facts = ["q1"], isar = true},
  {label = "consider sorry, a case fact not used (ISA-4c)",
    host = consider_host "q2" [] "(x::nat) + 0 = x" "x = (0::nat)" "x > (0::nat)",
    text = "by simp", rest = consider_rest "by simp", facts = ["q2"], isar = true},
  {label = "a closed case premise used through metis (SORRY7-2)",
    host = consider_host "q3" ["consts h7c :: nat"] "h7c = 1" "h7c = 1" "False",
    text = "by (metis a)", rest = consider_rest "using b by simp", facts = ["q3"], isar = true},
  {label = "a sorry induction rule, the step uses its hypothesis (decision 4, ISA-5)",
    host = lines [my_ind, "lemma i1: \"(m::nat) + 0 = m\"", "proof (induct m rule: my_ind)",
      "  case 1 show ?case by simp", "next", "  case (2 n)", "  show ?case"],
    text = "using 2 by simp", rest = "qed", facts = ["my_ind", "i1"], isar = true},
  {label = "termination sorry, f.induct's hypothesis (ISA-6)",
    host = lines ["function g :: \"nat => nat\" where \"g 0 = 0\" | \"g (Suc n) = g n\"",
      "  by pat_completeness auto", "termination sorry", "lemma i2: \"g n = g n\"",
      "proof (induct n rule: g.induct)", "  case 1 show ?case by (rule refl)", "next", "  case (2 n)",
      "  show ?case"],
    text = "using 2 by blast", rest = "qed", facts = ["g.induct", "i2"], isar = true},
  {label = "apply style, subgoal premises after a sorry rule (ISA-7)",
    host = lines [my_ind, "lemma i4: \"(m::nat) + 0 = m\"", "  apply (induct m rule: my_ind)",
      "   apply simp", "  subgoal premises p"],
    text = "using p by simp", rest = "  done", facts = ["i4"], isar = false},
  {label = "a sorry in another case (ISA-8)",
    host = lines ["lemma i5: \"(m::nat) + 0 = m\"", "proof (induct m)", "  case 0 show ?case sorry",
      "next", "  case (Suc m)", "  show ?case"],
    text = "using Suc by simp", rest = "qed", facts = ["i5"], isar = true},
  (* an apply-style host: the found proof's own goal leaves out what the earlier steps used *)
  {label = "apply-style host: the host's sorry lemma used again (SORRY3-1b)",
    host = lines ["consts g :: \"nat => nat\"", "lemma b: \"g x = 0\" sorry",
      "lemma a: \"g 1 = 0 & g 2 = 0\"", "  apply (rule conjI)", "  apply (simp add: b)"],
    text = "by (simp add: b)", rest = "", facts = ["a"], isar = false},
  {label = "apply-style host: a clean proof after a sorry lemma's step (SORRY3-1b)",
    host = lines ["consts g :: \"nat => nat\"", "lemma b: \"g x = 0\" sorry",
      "lemma a2: \"g 1 = 0 & True\"", "  apply (rule conjI)", "  apply (simp add: b)"],
    text = "by simp", rest = "", facts = ["a2"], isar = false},
  {label = "apply-style host after a subgoal sorry sibling (SORRY3-1a)",
    host = lines ["lemma a3: \"(1::nat) = 2 & True\"", "  apply (rule conjI)", "  subgoal sorry"],
    text = "by simp", rest = "", facts = ["a3"], isar = false},
  {label = "apply-style host, two subgoals, a chain resting on a simp sorry rule",
    host = lines ["lemma a5: \"rev [] = ([]::nat list) & f 3 = 0\"", "  apply (rule conjI)"],
    text = "apply simp\napply simp\ndone", rest = "", facts = ["a5"], isar = false},
  {label = "a schematic host goal, clean",
    host = lines ["lemma s1: \"EX x::nat. x = 1 & True\"", "  apply (rule exI)", "  apply (rule conjI)"],
    text = "apply (rule refl)\napply (rule TrueI)\ndone", rest = "", facts = ["s1"], isar = false},
  {label = "a schematic host goal, the proof uses a sorry lemma",
    host = lines ["lemma s2: \"EX x::nat. x = 1 & (1::nat) = 2\"", "  apply (rule exI)",
      "  apply (rule conjI)"],
    text = "apply (rule refl)\napply (rule m2_false)\ndone", rest = "", facts = ["s2"], isar = false},
  {label = "an unnamed lemma", host = "lemma \"(3::nat) + 3 = 6\"", text = "by simp", rest = "",
    facts = [], isar = false},
  (* ROW8-5 (seventh round): the shapes the record lacked. Another oracle than skip_proof (`eval`):
     Isabelle accepts the proof and records the oracle (owner D3) *)
  {label = "a found proof using a lemma proved by eval (ROW8-2)",
    host = lines ["lemma ev: \"(2::nat) ^ 10 = 1024\" by eval", "lemma e1: \"(2::nat) ^ 10 = 1024 & True\""],
    text = "using ev by simp", rest = "", facts = ["ev", "e1"], isar = false},
  (* `then show` chains `this` (Method.insert_tac): the proof's own theorem uses h, needed or not *)
  {label = "a chained sorry fact the proof does not need (ROW8-5)",
    host = lines ["lemma r8c: \"(2::nat) + 2 = 4\"", "proof -", "  have h: \"(1::nat) = 2\" sorry",
      "  then show ?thesis"],
    text = "by simp", rest = "qed", facts = ["r8c"], isar = true},
  {label = "a have host with if and for (ROW8-6)",
    host = lines ["lemma r8i: \"(3::nat) + 0 = 3\"", "proof -",
      "  have h: \"x + 0 = x\" if \"x > (0::nat)\" for x :: nat"],
    text = "using that by simp", rest = lines ["  show ?thesis by simp", "qed"], facts = ["r8i"],
    isar = true},
  {label = "an obtain statement as the host (ROW8-7)",
    host = lines ["lemma r8o: \"EX k. k > (1::nat)\"", "proof -",
      "  obtain k :: nat where hk: \"k > 1\""],
    text = "using that [of 2] by simp", rest = lines ["  then show ?thesis by blast", "qed"],
    facts = ["r8o"], isar = true},
  (* failures *)
  {label = "a found proof that does not close its goal", host = "lemma n1: \"(1::nat) = 2\"",
    text = "by simp", rest = "", facts = ["n1"], isar = false},
  {label = "the found proof uses a fact whose proof failed",
    host = lines ["lemma fp: \"(1::nat) + 1 = 2 & True\"", "proof -",
      "  have h: \"(1::nat) + 1 = 2\" by (rule conjI)", "  show ?thesis"],
    text = "using h by simp", rest = "qed", facts = ["fp"], isar = true},
  {label = "a failed case beside a sorry rule (SORRY6-1)",
    host = lines [my_ind, "lemma lf: \"(m::nat) + 0 = m\"", "proof (induct m rule: my_ind)",
      "  case 1 show ?case by (rule conjI)", "next", "  case (2 n)", "  show ?case"],
    text = "using 2 by simp", rest = "qed", facts = ["lf"], isar = true}];

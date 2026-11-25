(*  Isabelle Pool Server: the strict mode's verdict checks (S3f, SRV-25).

    Decided by the owner, 2026-11-16 (DECISIONS.md S3f-D1 to D4, Small-step strict):
    - Isabelle's own tokens of the submitted file refuse the `sorry` and `\<proof>`
      commands, and any proper token whose base name is `quick_and_dirty`, `skip_proof`,
      `smt_oracle`, `eval`, `normalization` or `inductify`, in every spelling (a string,
      `\ddd` escapes and a `Pure.` qualifier are read by the lexer);
    - a top-level goal (keyword kind `thy_goal_stmt`) whose statement has no name anywhere
      (head or a `shows` conclusion) is refused, since unnamed theorems are not facts and no
      check can see them; the names are read with Isabelle's own statement parser, so a name
      Isabelle reads as empty (`lemma "":`) is unnamed (round 3 review IR-18, IR-39);
    - every fact the theory stores is checked for ANY oracle, with quickcheck's generator
      equations (proved by `cheat_tac` for every datatype) excluded by quickcheck's name
      shape, left-hand head and `skip_proof` as their only oracle (IR-36).

    One ML source for big-step's server-written check theory (FIX_PLAN_V4 U14) and the
    small-step checks (U16, SRV-33), which every session loads with its wrapper theory: the
    door check of a step's text (the cheat words and unnamed goals, with Isabelle's lexer and
    the theory's keywords; `sorry` stays a flagged placeholder, owner O9), the theory's own
    fact names, and the oracles of the facts a step added. Big-step runs its checks in the
    strict mode only: with ML allowed, submitted ML could defeat any in-process check
    (EVAL_ML_BAN.md §2.3). Small-step reports `used_sorry` from the walk in both modes (O10). *)

signature IPS_STRICT =
sig
  val token_findings: Token.T list -> string list
  val word_findings: Token.T list -> string list
  val has_sorry_command: Token.T list -> bool
  val names_a_fact: Token.T list -> bool
  val unnamed_goals: Keyword.keywords -> Token.T list -> string list
  val step_findings: Keyword.keywords -> Token.T list -> string list
  val oracles_of: theory -> thm list -> string list
  val is_generator_equation: string * thm list -> bool
  val excluded: string * thm list -> string list -> bool
  val oracle_findings: theory -> theory -> string list
  val own_facts: theory -> (string * thm list) list
  datatype row = Oracles of string list | Failed of string
  val remember: string -> theory -> unit
  val recall: string -> string -> bool
  val new_fact_rows: theory -> (string -> bool) -> (string * row) list
  val rests_on_sorry: theory -> bool
  val text_tokens: theory -> string -> Token.T list
  val goal_names: theory -> string -> string list
  val file_tokens: theory -> Path.T -> Token.T list
  val check_file: theory -> theory -> Path.T -> unit
end;

structure IPS_Strict: IPS_STRICT =
struct

(* === Isabelle's tokens of the submitted file === *)

val cheat_commands = ["sorry", "\<proof>"];
val cheat_words =
  ["quick_and_dirty", "skip_proof", "smt_oracle", "eval", "normalization", "inductify"];

fun line tok = string_of_int (the_default 0 (Position.line_of (Token.pos_of tok)));

fun is_sorry_command t = Token.is_command t andalso member (op =) cheat_commands (Token.content_of t);

fun word_findings toks =
  toks |> map_filter (fn t =>
    let val b = Long_Name.base_name (Token.content_of t) in
      if member (op =) cheat_words b then
        SOME ("line " ^ line t ^ ": `" ^ b ^ "`" ^
          (if b = "inductify" then " (code_pred [inductify] proves its equations by skip_proof)"
           else ""))
      else NONE
    end);

fun token_findings toks =
  (toks |> filter is_sorry_command
    |> map (fn t => "line " ^ line t ^ ": `" ^ Token.content_of t ^ "`")) @ word_findings toks;

val has_sorry_command = exists (fn t => is_sorry_command t orelse
  (Token.is_command t andalso Token.content_of t = "oops"));


(* === Unnamed top-level goals (S3f-D3: no name anywhere in the statement) === *)

(* The theorem commands' own grammar, copied from Pure.thy:552-566 (Isabelle2026), where it is
   local (re-sync at every Isabelle upgrade, like ips_build.scala), behind Outer_Syntax's
   `(in L)` target (outer_syntax.ML:159-162). A statement names a fact when its head binding
   or a `shows` conclusion's binding is not empty as Isabelle reads it: `Parse.name` takes a
   string, so `lemma "":` is the empty binding and stores no fact (IR-18). A body the parser
   rejects names nothing; Isabelle rejects that command too. *)
local
  val long_keyword = Parse_Spec.includes >> K "" || Parse_Spec.long_statement_keyword;
  val long_statement =
    Scan.optional (Parse_Spec.opt_thm_name ":" --| Scan.ahead long_keyword) Binding.empty_atts --
    Scan.optional Parse_Spec.includes [] -- Parse_Spec.long_statement
      >> (fn ((binding, _), (_, concl)) => (binding, concl));
  val short_statement =
    Parse_Spec.statement -- Parse_Spec.if_statement -- Parse.for_fixes
      >> (fn ((shows, _), _) => (Binding.empty_atts, Element.Shows shows));
  val statement = Parse.opt_target |-- (long_statement || short_statement);
  fun named ((b, _): Attrib.binding) = not (Binding.is_empty b);
  fun name_of ((b, _): Attrib.binding) = Binding.name_of b;
in
  fun names_a_fact body =
    (case Exn.result (Scan.read Token.stopper statement) body of  (* re-raises interrupts *)
      Exn.Res (SOME (head, Element.Shows shows)) => named head orelse exists (named o #1) shows
    | Exn.Res (SOME (head, _)) => named head
    | _ => false);
  (* the names a statement binds, as Isabelle's own grammar reads them (its head binding and a
     `shows` conclusion's bindings; the empty binding left out): what a fill job's lemma verdict
     calls the statement, also when its proof failed and no fact was stored (seventh round D4) *)
  fun names_of body =
    (case Exn.result (Scan.read Token.stopper statement) body of  (* re-raises interrupts *)
      Exn.Res (SOME (head, Element.Shows shows)) => filter_out (fn n => n = "") (map name_of (head :: map #1 shows))
    | Exn.Res (SOME (head, _)) => filter_out (fn n => n = "") [name_of head]
    | _ => []);
end;

fun spans [] = []
  | spans (t :: ts) =
      let val (body, rest) = chop_prefix (not o Token.is_command) ts
      in (t, body) :: spans rest end;

(* the goal commands are the keyword kind Pure gives `lemma`, `theorem`, ... (IR-39) *)
fun unnamed_goals keywords toks =
  spans (drop_prefix (not o Token.is_command) toks)
  |> map_filter (fn (c, body) =>
    if Keyword.command_kind keywords (Token.content_of c) = Keyword.thy_goal_stmt andalso
      not (names_a_fact body)
    then SOME ("line " ^ line c ^ ": an unnamed `" ^ Token.content_of c ^
      "` (name it: unnamed theorems cannot be checked)")
    else NONE);

(* small-step's door (U16): the cheat words and unnamed goals; `sorry` is flagged, not refused *)
fun step_findings keywords toks = word_findings toks @ unnamed_goals keywords toks;


(* === Oracles: a memoised walk over proof boxes (EVAL_S3F f4) === *)

(* one cache for every fact of a call: shared lemmas are walked once *)
fun walker here =
  let
    val cache = Unsynchronized.ref (Inttab.empty: string list Inttab.table);
    fun of_body (Proofterm.PBody {oracles, thms, ...}) =
      let
        val _ = Proofterm.join_thms thms;
        val own = map (#1 o #1) oracles;
      in fold (fn (i, node) => fn acc => union (op =) (of_node (i, node)) acc) thms own end
    and of_node (i, node) =
      (case Inttab.lookup (! cache) i of
        SOME r => r
      | NONE =>
          let val r = of_body (Future.join (Proofterm.thm_node_body node))
          in cache := Inttab.update (i, r) (! cache); r end);
  in
    fn ths =>
      fold (fn th => union (op =) (of_body (Thm.proof_body_of (Thm.transfer here th)))) ths []
      |> sort_strings
  end;

fun oracles_of here ths = walker here ths;

val generator_heads =
  ["Quickcheck_Exhaustive.full_exhaustive_class.full_exhaustive",
   "Quickcheck_Narrowing.narrowing_class.narrowing"];

(* plain term patterns, no HOLogic: sessions on Pure load this file too *)
fun lhs_head th =
  let
    val lhs =
      (case Thm.prop_of th of
        Const ("Pure.eq", _) $ l $ _ => SOME l
      | Const ("HOL.Trueprop", _) $ (Const ("HOL.eq", _) $ l $ _) => SOME l
      | _ => NONE);
  in (case Option.map Term.head_of lhs of SOME (Const (c, _)) => SOME c | _ => NONE) end;

(* quickcheck's generator equations: the name shape quickcheck gives them for a type T
   (`T.full_exhaustive_T.simps`, `T.narrowing_T.simps`) AND every left-hand head the class
   constant. They are not concealed (live, 2026-11-16), so user text can still state a fact
   of this exact shape (IR-36, recorded); `excluded` also demands skip_proof as its only
   oracle, and its uses are walked like any fact's. *)
fun is_generator_equation (name, ths) =
  (case rev (Long_Name.explode name) of
    "simps" :: g :: t :: _ =>
      (g = "full_exhaustive_" ^ t orelse g = "narrowing_" ^ t) andalso
      forall (fn th => (case lhs_head th of
        SOME c => member (op =) generator_heads c | NONE => false)) ths
  | _ => false);

fun excluded fact os =
  is_generator_equation fact andalso forall (fn x => Long_Name.base_name x = "skip_proof") os;

fun short name = space_implode "." (tl (Long_Name.explode name));

(* the facts the theory itself stores, concealed ones included (a datatype hides most) *)
fun own_facts thy =
  Facts.dest_static true (map Global_Theory.facts_of (Theory.parents_of thy))
    (Global_Theory.facts_of thy);

fun oracle_findings here thy =
  let val walk = walker here in
    own_facts thy
    |> map_filter (fn (name, ths) =>
      (case walk ths of
        [] => NONE
      | os =>
          if excluded (name, ths) os then NONE
          else SOME ("fact `" ^ short name ^ "` rests on " ^ commas (map Long_Name.base_name os))))
  end;

(* A fact whose proof failed (a forked proof keeps its fact, with a failed promise) makes
   the walk's join raise the proof's error. Small-step reports that fact as a row instead, so
   one failed proof no longer hides the door's findings and every other fact's oracles, nor
   turns an honest failure into a failed query (round 3 review IR-21, IR-22). `Exn.result`
   re-raises interrupts. *)
datatype row = Oracles of string list | Failed of string;

fun first_line exn =
  (case split_lines (XML.content_of (YXML.parse_body (Runtime.exn_message exn))) of
    l :: _ => l
  | [] => "failed");

fun fact_row walk (fact as (name, ths)) =
  (case Exn.result walk ths of
    Exn.Res [] => NONE
  | Exn.Res os => if excluded fact os then NONE else SOME (name, Oracles os)
  | Exn.Exn exn => SOME (name, Failed (first_line exn)));

(* The names the theory held before a step stay in the prover, under the step's token (round 3
   review IR-37: every step had sent the whole name list out and back, in both modes). One
   prover per session and one operation per session at a time, so one slot suffices; a token
   that does not match (none stored, or another step's) knows no name, and every fact counts
   as new, the conservative side. *)
val known = Synchronized.var "IPS_Strict.known" ("", Symtab.empty: Symtab.set);

fun remember token thy =
  Synchronized.change known (K (token, Symtab.make_set (map #1 (own_facts thy))));

fun recall token =
  let val (t, names) = Synchronized.value known
  in if token <> "" andalso t = token then Symtab.defined names else K false end;

(* small-step (U16): the facts not `seen` before the step that rest on any oracle (quickcheck's
   generator equations excluded), or whose proof, or a proof they use, failed *)
fun new_fact_rows thy seen =
  let val walk = walker thy in
    own_facts thy
    |> filter_out (seen o #1)
    |> map_filter (fact_row walk)
  end;

(* O13: does any fact of the theory rest on `sorry` (skip_proof), or on a proof that failed
   (nothing then vouches for an unnamed result)? *)
fun rests_on_sorry thy =
  let val walk = walker thy in
    own_facts thy
    |> exists (fn fact =>
      (case fact_row walk fact of
        SOME (_, Oracles os) => exists (fn x => Long_Name.base_name x = "skip_proof") os
      | SOME (_, Failed _) => true
      | NONE => false))
  end;


(* === Big-step's check (FIX_PLAN_V4 U14) === *)

fun text_tokens thy text =
  Token.explode (Thy_Header.get_keywords thy) Position.start text
  |> filter Token.is_proper;

(* the names one statement's source binds (its first command; Isabelle's own grammar) *)
fun goal_names thy src =
  (case spans (text_tokens thy src) of
    (_, body) :: _ => names_of body
  | [] => []);

fun file_tokens thy path =
  Token.explode (Thy_Header.get_keywords thy) (Position.file (Path.implode path)) (File.read path)
  |> filter Token.is_proper;

fun check_file here thy path =
  let
    val toks = file_tokens thy path;
    val findings =
      token_findings toks @ unnamed_goals (Thy_Header.get_keywords thy) toks @
        oracle_findings here thy;
  in
    if null findings then ()
    else error ("IPS strict check (S3f): not accepted as verified in strict mode:\n" ^
      cat_lines (map (prefix "  ") findings))
  end;

end;

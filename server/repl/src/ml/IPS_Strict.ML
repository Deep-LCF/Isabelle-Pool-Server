(*  Isabelle Pool Server: the strict mode's verdict checks (S3f, SRV-25).

    Decided by the owner, 2026-11-16 (DECISIONS.md S3f-D1 to D4, Small-step strict):
    - Isabelle's own tokens of the submitted file refuse the `sorry` and `\<proof>`
      commands, and any proper token whose base name is `quick_and_dirty`, `skip_proof`,
      `smt_oracle`, `eval`, `normalization` or `inductify`, in every spelling (a string,
      `\ddd` escapes and a `Pure.` qualifier are read by the lexer);
    - a top-level goal whose statement has no name anywhere (head or a `shows` conclusion)
      is refused, since unnamed theorems are not facts and no check can see them;
    - every fact the theory stores is checked for ANY oracle, with quickcheck's generator
      equations (proved by `cheat_tac` for every datatype) excluded by name pattern AND
      left-hand head.

    One ML source for big-step's server-written check theory (FIX_PLAN_V4 U14) and the
    small-step oracle check (U16). Strict mode only: with ML allowed, submitted ML could
    defeat any in-process check (EVAL_ML_BAN.md §2.3), and big-step is a plain build. *)

signature IPS_STRICT =
sig
  val token_findings: Token.T list -> string list
  val unnamed_goals: Token.T list -> string list
  val oracles_of: theory -> thm list -> string list
  val is_generator_equation: string * thm list -> bool
  val oracle_findings: theory -> theory -> string list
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

fun token_findings toks =
  let
    val cmds =
      toks |> map_filter (fn t =>
        if Token.is_command t andalso member (op =) cheat_commands (Token.content_of t)
        then SOME ("line " ^ line t ^ ": `" ^ Token.content_of t ^ "`") else NONE);
    val words =
      toks |> map_filter (fn t =>
        let val b = Long_Name.base_name (Token.content_of t) in
          if member (op =) cheat_words b then
            SOME ("line " ^ line t ^ ": `" ^ b ^ "`" ^
              (if b = "inductify" then " (code_pred [inductify] proves its equations by skip_proof)"
               else ""))
          else NONE
        end);
  in cmds @ words end;


(* === Unnamed top-level goals (S3f-D3: no name anywhere in the statement) === *)

val goal_commands = ["lemma", "theorem", "corollary", "proposition", "schematic_goal"];
val clause_keywords =
  ["fixes", "assumes", "defines", "includes", "notes", "obtains", "constrains", "if", "for"];

fun is_kw s t = Token.keyword_with (fn x => x = s) t;
fun is_name t =
  exists (fn k => Token.is_kind k t)
    [Token.Ident, Token.Long_Ident, Token.Sym_Ident, Token.Nat, Token.String];

(* the tokens after the bracket that closes one already open *)
fun close opn cls n (t :: ts) =
      let val n' = if is_kw opn t then n + 1 else if is_kw cls t then n - 1 else n
      in if n' = 0 then SOME ts else close opn cls n' ts end
  | close _ _ _ [] = NONE;

(* `name [attributes] :` at the start *)
fun named (t :: ts) =
      is_name t andalso
        (case (case ts of a :: rest => if is_kw "[" a then close "[" "]" 1 rest else SOME ts
                        | [] => NONE) of
          SOME (c :: _) => is_kw ":" c
        | _ => false)
  | named [] = false;

(* a target `(in L)` before the binding *)
fun drop_target (t :: ts) =
      if is_kw "(" t then the_default (t :: ts) (close "(" ")" 1 ts) else t :: ts
  | drop_target [] = [];

(* a named conclusion: after `shows`, or after `and` while in the shows part *)
fun shows_named [] _ = false
  | shows_named (t :: ts) in_shows =
      if is_kw "shows" t then named ts orelse shows_named ts true
      else if exists (fn k => is_kw k t) clause_keywords then shows_named ts false
      else if in_shows andalso is_kw "and" t then named ts orelse shows_named ts true
      else shows_named ts in_shows;

fun spans [] = []
  | spans (t :: ts) =
      let val (body, rest) = chop_prefix (not o Token.is_command) ts
      in (t, body) :: spans rest end;

fun unnamed_goals toks =
  spans (drop_prefix (not o Token.is_command) toks)
  |> map_filter (fn (c, body) =>
    if member (op =) goal_commands (Token.content_of c) andalso
      not (named (drop_target body) orelse shows_named body false)
    then SOME ("line " ^ line c ^ ": an unnamed `" ^ Token.content_of c ^
      "` (name it: unnamed theorems cannot be checked)")
    else NONE);


(* === Oracles: a memoised walk over proof boxes (EVAL_S3F f4) === *)

fun oracles_of here ths =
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
    fold (fn th => union (op =) (of_body (Thm.proof_body_of (Thm.transfer here th)))) ths []
    |> sort_strings
  end;

val generator_heads =
  ["Quickcheck_Exhaustive.full_exhaustive_class.full_exhaustive",
   "Quickcheck_Narrowing.narrowing_class.narrowing"];

fun lhs_head th =
  let
    val t = Thm.prop_of th;
    val lhs =
      (case try Logic.dest_equals t of
        SOME (l, _) => l
      | NONE => #1 (HOLogic.dest_eq (HOLogic.dest_Trueprop t)));
  in (case Term.head_of lhs of Const (c, _) => SOME c | _ => NONE) end
  handle TERM _ => NONE;

(* quickcheck's generator equations: the name pattern AND the left-hand head *)
fun is_generator_equation (name, ths) =
  (case rev (Long_Name.explode name) of
    "simps" :: g :: _ =>
      (String.isPrefix "full_exhaustive_" g orelse String.isPrefix "narrowing_" g) andalso
      forall (fn th => (case lhs_head th of
        SOME c => member (op =) generator_heads c | NONE => false)) ths
  | _ => false);

fun short name = space_implode "." (tl (Long_Name.explode name));

fun oracle_findings here thy =
  Facts.dest_static true (map Global_Theory.facts_of (Theory.parents_of thy))
    (Global_Theory.facts_of thy)
  |> filter_out is_generator_equation
  |> map_filter (fn (name, ths) =>
    (case oracles_of here ths of
      [] => NONE
    | os => SOME ("fact `" ^ short name ^ "` rests on " ^ commas (map Long_Name.base_name os))));


(* === Big-step's check (FIX_PLAN_V4 U14) === *)

fun file_tokens thy path =
  Token.explode (Thy_Header.get_keywords thy) (Position.file (Path.implode path)) (File.read path)
  |> filter Token.is_proper;

fun check_file here thy path =
  let
    val toks = file_tokens thy path;
    val findings = token_findings toks @ unnamed_goals toks @ oracle_findings here thy;
  in
    if null findings then ()
    else error ("IPS strict check (S3f): not accepted as verified in strict mode:\n" ^
      cat_lines (map (prefix "  ") findings))
  end;

end;

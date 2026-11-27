(* IPS_Text.ML — the text helpers the query files share: Isabelle's markup as plain text, the
   pasteable texts Sledgehammer marks, and Sledgehammer's outcome as "key=value" lines. *)

signature IPS_TEXT =
sig
  val clean_string: string -> string
  val sendback_texts: string -> string list
  val outcome_lines: Sledgehammer.sledgehammer_outcome -> string list -> string list -> string list
end;

structure IPS_Text : IPS_TEXT =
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

end;

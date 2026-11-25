/* Isabelle's own outer lexer on a list of texts, for the guard's differential test
   (tests/live/test_guard_lexer_differential_live.py; FIX_PLAN_V4 U1, A3).

   Run: isabelle scala tests/live/lexer_diff.scala, with LEXDIFF_IN naming a JSON list of
   strings and LEXDIFF_OUT the file to write: for every text, the list of its tokens as
   [kind, source]. Keywords are empty: only literal and comment boundaries matter here. */

import isabelle._

object Lexer_Diff {
  def main(args: Array[String]): Unit = {
    val in = Path.explode(sys.env("LEXDIFF_IN"))
    val out = Path.explode(sys.env("LEXDIFF_OUT"))
    val texts: List[String] =
      JSON.Value.List.unapply(JSON.parse(File.read(in)), JSON.Value.String.unapply)
        .getOrElse(error("LEXDIFF_IN is not a JSON list of strings"))
    val result =
      texts.map(text =>
        Token.explode(Keyword.Keywords.empty, text).map(tok => List(tok.kind.toString, tok.source)))
    File.write(out, JSON.Format(result))
  }
}

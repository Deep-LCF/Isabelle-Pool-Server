package repl

import isabelle._

import scala.collection.mutable

/** A `find_theorems` or `find_consts` command read as the arguments of Isabelle's query
 *  operation of the same name (Pure/Tools/find_theorems.ML, Pure/Tools/find_consts.ML), which
 *  prints what the command prints without a document edit. The command is read with Isabelle's
 *  outer lexer on the session's keywords. `find_theorems`'s options, `(limit with_dups)` as
 *  Pure.thy's command parser reads them, become the operation's limit and duplicates
 *  arguments; the rest of the text is the operation's query, which Isabelle reads itself. */
object Find_Query {
  val FIND_THEOREMS = "find_theorems"
  val FIND_CONSTS = "find_consts"

  private object Parsers extends Parse.Parsers {
    private val with_dups: Parser[String] =
      atom("\"with_dups\"", tok => tok.is_ident && tok.content == "with_dups")

    /** Pure.thy's options of `find_theorems`: an optional `(` [nat] [`with_dups`] `)`. */
    val options: Parser[(Option[Int], Boolean)] =
      opt($$$("(") ~! (opt(nat) ~ opt(with_dups) <~ $$$(")"))) ^^ {
        case None => (None, false)
        case Some(_ ~ (limit ~ dups)) => (limit, dups.isDefined)
      }
  }

  private def rest_tokens(in: scala.util.parsing.input.Reader[Token]): List[Token] = {
    val out = new mutable.ListBuffer[Token]
    var r = in
    while (!r.atEnd) { out += r.first; r = r.rest }
    out.toList
  }

  /** Right((operation, its arguments)) for a find command, else Left(why not). */
  def read(keywords: Keyword.Keywords, command: String): Either[String, (String, List[String])] =
    Token.explode(keywords, command).dropWhile(tok => !tok.is_proper) match {
      case head :: rest if head.is_command(FIND_CONSTS) =>
        Right((FIND_CONSTS, List(Token.implode(rest))))
      case head :: rest if head.is_command(FIND_THEOREMS) =>
        Parsers.parse(Parsers.options, Token.reader(rest, Token.Pos.command)) match {
          case Parsers.Success((limit, with_dups), next) =>
            // find_theorems.ML: limit "" is the default limit; duplicates "true" keeps them
            Right((FIND_THEOREMS,
              List(limit.map(_.toString).getOrElse(""), with_dups.toString,
                Token.implode(rest_tokens(next)))))
          case bad: Parsers.NoSuccess => Left("Outer syntax error: " + bad.msg)
        }
      case _ => Left(s"not a $FIND_THEOREMS or $FIND_CONSTS command")
    }
}

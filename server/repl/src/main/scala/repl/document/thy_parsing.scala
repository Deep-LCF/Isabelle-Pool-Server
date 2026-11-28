package repl

import isabelle._

import scala.util.parsing.input.Reader

/** Theory-source lexing/parsing helpers: tokenising theory text, extracting
 *  and validating theory names, and parsing the accumulated header tokens into
 *  a `Thy_Header`. Shared infrastructure used by [[ReplBackend]] (theory
 *  entry) and [[Edit_Utils]] (header processing) in both workflows; `header_json` reads a
 *  whole header for the header endpoint and the document load (no session). */
object Thy_Parsing {
  private def get_thy_tokens(reader: Reader[Char]): LazyList[Token] = {
    val token = Token.Parsers.token(Thy_Header.bootstrap_keywords)

    def make_tokens(in: Reader[Char]): LazyList[Token] =
      token(in) match {
        case Token.Parsers.Success(tok, rest) => tok #:: make_tokens(rest)
        case _                                => LazyList.empty
      }

    make_tokens(reader)
  }

  def get_thy_header_tokens(
      thy_header_reader: Reader[Char],
      drop_tokens_before_thy_command: Boolean = true
  ): List[Token] = {
    val all_tokens = get_thy_tokens(thy_header_reader)
    val processed_tokens =
      if (drop_tokens_before_thy_command)
        all_tokens.dropWhile(tok => !tok.is_command(Thy_Header.THEORY))
      else all_tokens
    processed_tokens.toList
  }

  private object Parsers extends Thy_Header.Parsers {
    def parse_header(tokens: List[Token]): Option[Thy_Header] =
      parse(commit(header), Token.reader(tokens, Token.Pos.command)) match {
        case Success(result, _) => Some(result)
        case _                  => None
      }
  }

  def extract_thy_header_from_tokens(
      thy_header_tokens: List[Token]
  ): Option[Thy_Header] =
    Parsers.parse_header(thy_header_tokens)

  def extract_thy_name(thy_name_string: String): Option[String] =
    get_thy_tokens(Scan.char_reader(thy_name_string)).toList match {
      case List(tok) if tok.is_ident || tok.is_name => Some(tok.content)
      case _                                        => None
    }

  /** The header of a theory text as Isabelle reads it (`Thy_Header.read`,
   *  Pure/Thy/thy_header.scala): text before `theory` skipped, as jEdit reads a buffer
   *  (`strict = false`), symbols kept as written, positions by line. Isabelle checks the
   *  header's name against its node's; a text read alone has no file, so its node is the
   *  theory the same header grammar reads first (`Parsers`), with no file name; every error
   *  is Isabelle's own. Raises `ERROR`. */
  def read_header(text: String): Thy_Header = {
    val name = extract_thy_header_from_tokens(get_thy_header_tokens(Scan.char_reader(text)))
      .map(_.name)
    val node = name.map(n => Document.Node.Name("", theory = n)).getOrElse(Document.Node.Name.empty)
    Thy_Header.read(node, Scan.char_reader(text), command = false, strict = false,
      unicode_symbols = false)
  }

  /** The distribution's sessions (their ROOT files, read once per gateway JVM). */
  private lazy val sessions_structure: Sessions.Structure =
    Sessions.load_structure(Options.init(prefs = ""))

  /** The sessions a header's imports name, in their order, each with the sessions it requires
   *  in Isabelle's session graph (`Sessions.Structure.imports_requirements`: its build ancestors
   *  and the sessions they take in through `sessions`, the session itself included), None for a
   *  session the graph does not hold. A session-qualified import
   *  (`HOL-Library.Multiset`) names its session; a path import names none. */
  def named_sessions(imports: List[String]): List[(String, Option[List[String]])] =
    imports.collect {
      case s if Url.is_base_name(s) && Long_Name.is_qualified(s) => Long_Name.qualifier(s)
    }.distinct.map(session =>
      session -> (if (sessions_structure.defined(session))
        Some(sessions_structure.imports_requirements(List(session))) else None))

  /** `read_header` as JSON: {ok: true, name, imports, keywords: [{name, kind, load_command,
   *  tags}], abbrevs: [{abbrev, text}], sessions: [{name, requires}]} or {ok: false,
   *  error} with Isabelle's error as plain text; `sessions` (`named_sessions`, null when not asked for)
   *  reads the session graph. Stateless: no session, no document. */
  def header_json(text: String, with_sessions: Boolean): String =
    (try Right(read_header(text))
     catch { case ERROR(msg) => Left(Protocol_Message.clean_output(msg)) }) match {
      case Left(msg) => JSON.Format(JSON.Object("ok" -> false, "error" -> msg))
      case Right(header) =>
        val imports = header.imports_no_pos
        JSON.Format(JSON.Object(
          "ok" -> true,
          "name" -> header.name,
          "imports" -> imports,
          "keywords" -> header.keywords.map { case (name, spec) =>
            JSON.Object("name" -> name, "kind" -> spec.kind, "load_command" -> spec.load_command,
              "tags" -> spec.tags) },
          "abbrevs" -> header.abbrevs.map { case (abbrev, replacement) =>
            JSON.Object("abbrev" -> abbrev, "text" -> replacement) },
          "sessions" -> (if (!with_sessions) null else
            named_sessions(imports).map { case (name, ancestors) =>
              JSON.Object("name" -> name, "requires" -> ancestors.orNull) })))
    }
}

package repl

import isabelle._

/** PIDE document snapshot utilities beneath [[Repl_Session]]: node snapshots (never
 *  waiting for evaluation) and WALL-BOUNDED settle barriers, per-command output extraction, source retrieval, and the
 *  wall-bounded per-command status report (`node_status_report` /
 *  [[Chunk_Report]]) that backs both `verify_chunk` (chunk-centric MCP) and
 *  `step_chunk_report` (LSP-like file-sync via PUT .../document). Shared
 *  infrastructure consumed by BOTH workflows. */

/** Result of a wall-bounded chunk verification: the JSON report `fields` plus a `success`
 *  flag computed under the SAME rule the server uses (router.py): not timed out, at least
 *  one reported command, and every reported command `ok`. `verify_chunk` uses `success` to
 *  decide whether to keep the chunk in the node or roll it back transactionally, and may
 *  enrich `fields` (e.g. with `proof_open`) before serialising. `timed_out` is exposed
 *  separately (not just inside `fields`) so callers like `step_chunk_report` can cancel
 *  runaway commands without re-parsing the JSON. */
case class Chunk_Report(success: Boolean, fields: JSON.Object.T, timed_out: Boolean = false) {
  def json: String = JSON.Format(fields)
}

object Document_Utils {
  def thy_node_name(thy_name: String): Document.Node.Name = {
    val qualifier = Sessions.DRAFT
    Document.Node.Name(s"$qualifier.$thy_name", theory = thy_name)
  }

  /** Fresh snapshot of the node: waits only until the session is STABLE (no pending
   *  edits — the latest version is assigned), NEVER for command evaluation. Use it
   *  for every syntactic or read-what-is-there query (command structure, source,
   *  markup, results already present): those must not block behind a running command. */
  private def node_snapshot(session: Headless.Session, node_name: Document.Node.Name): Document.Snapshot =
    bounded_stable_snapshot(session, node_name, System.currentTimeMillis() + UNBUDGETED_SNAPSHOT_MS)

  /** Deadline for `node_snapshot`'s read-only callers, which have no budget of their own. */
  private val UNBUDGETED_SNAPSHOT_MS = 10000L

  val OUTDATED_SNAPSHOT =
    "the document is still being updated (its snapshot stayed outdated past the deadline); " +
      "nothing was read from the previous version, retry"

  /** `node_snapshot`, refused when it is still outdated at its deadline (REPL-38): an
   *  outdated snapshot's node is the PREVIOUS version (I26 `Pure/PIDE/document.scala:619`),
   *  so a reader would answer from text that is no longer the document, and
   *  `replace_document` would diff against it. */
  private def current_node_snapshot(session: Headless.Session, node_name: Document.Node.Name): Document.Snapshot = {
    val snapshot = node_snapshot(session, node_name)
    if (snapshot.is_outdated) error(OUTDATED_SNAPSHOT)
    snapshot
  }

  /** A snapshot that is no longer outdated, polled until `deadline` (REPL-24): Isabelle's
   *  `await_stable_snapshot` has no deadline. Each poll also checks the session phase
   *  (`is_ready`, a field read), so a dead prover ends the wait at once, as pide-ai's
   *  `require_ready()` does. At the deadline the latest snapshot is returned as it is.
   *
   *  RESIDUAL (REVIEW_V3 R3): every mailbox round trip stays unbounded. Each poll's
   *  `session.snapshot()` calls `get_state()`, a `manager.send_wait` with an untimed
   *  `promise.join` (Isabelle2026 session.scala:876-889), and so does `session.update`
   *  in the overlay's `finally`. The deadline is checked between polls, so the wait is
   *  bounded while Isabelle's session manager thread answers, and a dead prover ends it.
   *  A wedged manager (the 2026-11-11 OOM case) is not bounded here: B-22's fatal flag and
   *  D11's poisoning are the backstops; bounding it would need a timed read on a helper
   *  thread. */
  private def bounded_stable_snapshot(
      session: Headless.Session,
      node_name: Document.Node.Name,
      deadline: Long
  ): Document.Snapshot = {
    var snap = session.snapshot()
    while (snap.is_outdated && session.is_ready && System.currentTimeMillis() < deadline) {
      session.output_delay.sleep()
      snap = session.snapshot()
    }
    snap.switch(node_name)
  }

  /** Snapshot after waiting — at most `budget_ms` — for EVERY command in the node to be
   *  consolidated. Returns (snapshot, settled). Never unbounded: a still-running command
   *  (a looping `metis`, or a runaway left in place by a timed-out sync_document) makes
   *  this return settled=false at the deadline instead of wedging the session's single
   *  worker thread for the command's whole runtime (docs/ISSUES.md Bug 15 / audit REPL-2).
   *  Callers that PRINT a command's results use this; on settled=false they must not
   *  assume the results are final. */
  private def settled_node_snapshot(
      session: Headless.Session,
      node_name: Document.Node.Name,
      budget_ms: Long
  ): (Document.Snapshot, Boolean) = {
    val deadline = System.currentTimeMillis() + budget_ms
    var snapshot = bounded_stable_snapshot(session, node_name, deadline)

    def all_processed: Boolean = {
      snapshot = bounded_stable_snapshot(session, node_name, deadline)
      val version = snapshot.version
      val state   = snapshot.state  // the snapshot's own state, not a later get_state (A-14)
      // still outdated at the deadline: its node is the previous version, so nothing it
      // says is about this document; not settled (REPL-38)
      !snapshot.is_outdated && snapshot.node.commands.forall { command =>
        scala.util.Try(state.command_states(version, command))
          .fold(
            _   => true,  // version no longer tracked → PIDE advanced → done
            sts => sts.exists(st => st.maybe_consolidated || st.consolidated)
          )
      }
    }

    var settled = all_processed
    while (!settled && session.is_ready && System.currentTimeMillis() < deadline) {
      session.output_delay.sleep()
      settled = all_processed
    }
    (snapshot, settled)
  }

  private def pretty_print_results(
      command: Command,
      results: Command.Results,
      hide_state_messages: Boolean
  ): Unit = {

    def output_pretty_if_non_empty(body: XML.Body, output_f: String => Unit): Unit = {
      val pretty_string = Pretty.string_of(body)
      if (pretty_string.nonEmpty) output_f(pretty_string)
    }
    results.iterator
      .foreach(_._2 match {
        case XML.Elem(Markup(markup_type, _), body) =>
          markup_type match {
            case Markup.WRITELN_MESSAGE =>
              if (!hide_state_messages)
                output_pretty_if_non_empty(body, Repl_Output.add_output)
            case Markup.STATE_MESSAGE =>
              if (!(command.is_ignored || hide_state_messages))
                output_pretty_if_non_empty(body, Repl_Output.add_output)
            case Markup.ERROR_MESSAGE =>
              output_pretty_if_non_empty(body, Repl_Output.add_error)
            case Markup.WARNING_MESSAGE =>  // not an error (REPL-25, D9)
              output_pretty_if_non_empty(body, Repl_Output.add_warning)
            case _ => output_pretty_if_non_empty(body, Repl_Output.add_output)
          }
      })
  }

  /** A command the text inserted at `since_offset` reaches (REPL-35): its span has a
   *  proper token (`Token.is_proper`: neither space nor comment, formal comments included)
   *  that ends after `since_offset`. A command Isabelle re-parsed to absorb the insertion
   *  (text that does not start with a command keyword joins the previous command) counts,
   *  so its error fails the step; so does a token an earlier failed step left open (a
   *  string, a cartouche) that the insertion closes (round 3 review IR-24). One that only
   *  gained a comment or a blank line does not, since Isabelle attaches improper tokens to
   *  the preceding span. */
  def own_command(command: Command, start_offset: Text.Offset, since_offset: Int): Boolean =
    start_offset + command.length > since_offset && {
      var pos = start_offset
      command.span.content.exists { tok =>
        pos += tok.source.length
        pos > since_offset && tok.is_proper
      }
    }

  /** True when text inserted at `since_offset` does not start at a token boundary as PIDE
   *  reads the node: the first token that ends after the offset and is not a space starts
   *  before it, so the insertion continues a comment, string, cartouche or other token the
   *  earlier text left open (round 3 review IR-40, IR-24). Spaces are exempt: a step that
   *  begins with blank space merges with the newline ending the text before it. */
  def continues_earlier_token(session: Headless.Session, node_name: Document.Node.Name,
      since_offset: Int): Boolean = {
    val snapshot = current_node_snapshot(session, node_name)
    snapshot.node.command_iterator().flatMap { case (command, start) =>
      var pos = start
      command.span.content.iterator.map { tok =>
        val tok_start = pos
        pos += tok.source.length
        (tok, tok_start, pos)
      }
    }.find { case (tok, _, end) => end > since_offset && !tok.is_space }
      .exists { case (_, tok_start, _) => tok_start < since_offset }
  }

  /** The node's text from the first command an insertion at `since_offset` reaches
   *  (`own_command`) to the node's end, as PIDE parsed it: spans start at a token boundary,
   *  so lexing this text gives PIDE's own tokens (round 3 review IR-19; the strict door
   *  after a step). "" when the insertion reaches no command. */
  def own_commands_source(session: Headless.Session, node_name: Document.Node.Name,
      since_offset: Int): String = {
    val snapshot = current_node_snapshot(session, node_name)
    snapshot.node.command_iterator()
      .collectFirst { case (command, start) if own_command(command, start, since_offset) => start }
      .map(start => snapshot.node.source.substring(start).nn)
      .getOrElse("")
  }

  /** Print the results of the call's OWN commands (`own_command` from `since_offset`)
   *  into Repl_Output, with each message's severity and each own command's PIDE status
   *  (REPL-25, D9 with I-4 (d)); earlier commands' messages are not re-printed. Waits at
   *  most `budget_ms` for the node to settle. Returns false when the budget expired with
   *  a command still running — the printed output is then partial and the caller decides
   *  what to do with the runaway (step rolls it back). */
  def output_node_results(
      session: Headless.Session,
      node_name: Document.Node.Name,
      since_offset: Int,
      budget_ms: Long
  ): Boolean = {
    val (node_snapshot, settled) = settled_node_snapshot(session, node_name, budget_ms)

    node_snapshot.node.command_iterator().foreach { case (command, start_offset) =>
      if (own_command(command, start_offset, since_offset)) {  // own commands only (D9)
        pretty_print_results(command, node_snapshot.command_results(command), hide_state_messages = false)
        if (!command.is_ignored)
          Repl_Output.add_status(status_name(node_snapshot.state, node_snapshot.version, command))
      }
    }
    settled
  }

  /** The report paths' status of a command: "failed", "ok", "running" or "unprocessed". */
  private def status_name(state: Document.State, version: Document.Version, command: Command): String =
    scala.util.Try(state.command_status(version, command)).toOption match {
      case Some(s) if s.is_failed          => "failed"
      case Some(s) if s.maybe_consolidated => "ok"
      case Some(s) if s.is_running         => "running"
      case Some(_)                         => "unprocessed"
      case None                            => "ok"  // PIDE advanced past this version
    }

  /** Start offset of the THEORY's own `end` command, if the node has one (REPL-36).
   *  Block depth from Isabelle's span predicates (`Command_Span.Span.is_begin` /
   *  `is_end`, I26 `Pure/PIDE/command_span.scala:105-106`): a span with the keyword
   *  `begin` opens a block — the theory header and every block opener with `begin`
   *  (`context`, `locale`, `class`, `instantiation`, `overloading`, `bundle`, `notepad`,
   *  `experiment`, …) — and an `end` command closes the innermost. The `end` that closes
   *  the header's block is the theory's; a block's `end` is not. Syntactic (command
   *  structure only): no evaluation wait, so a still-running command blocks nothing. */
  def theory_end_offset(session: Headless.Session, node_name: Document.Node.Name): Option[Text.Offset] =
    theory_end_offset_of(current_node_snapshot(session, node_name))

  /** `theory_end_offset` on a snapshot the caller already holds (one snapshot wait, IR-33). */
  private def theory_end_offset_of(snapshot: Document.Snapshot): Option[Text.Offset] = {
    var depth = 0
    var result: Option[Text.Offset] = None
    val it = snapshot.node.command_iterator()
    while (result.isEmpty && it.hasNext) {
      val (command, offset) = it.next()
      if (!command.is_ignored) {
        if (command.span.is_begin) depth += 1
        else if (command.span.is_end) {
          depth -= 1
          if (depth == 0) result = Some(offset)
        }
      }
    }
    result
  }

  /** End offset (exclusive) of the node's theory-HEADER command (`theory …
   *  begin` is ONE command span named "theory"), if the node has one. Used by
   *  Repl_Session.replace_document to detect diffs that touch the header —
   *  those are NOT applied incrementally (the caller falls back to reset). */
  def header_end_offset(session: Headless.Session, node_name: Document.Node.Name): Option[Text.Offset] = {
    val snapshot = current_node_snapshot(session, node_name)  // syntactic: no evaluation wait
    snapshot.node.command_iterator().toList
      .collectFirst { case (command, offset) if command.span.name == "theory" =>
        offset + command.length
      }
  }

  /** True when the node has the theory's own `end` (`theory_end_offset`): no proof is
   *  open after it, and a command appended past it never executes. A block's `end` does
   *  not count (REPL-36: it used to, and froze the theory). Drives the post-`end` probe
   *  handling in Backend_Probes / Backend_File_Ops and REPL-30's refusal. */
  def node_theory_ended(session: Headless.Session, node_name: Document.Node.Name): Boolean =
    theory_end_offset(session, node_name).isDefined

  /** Output the results of the single command STARTING AT `offset` — for mid-document
   *  inserts (the diagnostic probe placed before a trailing `end`), where
   *  output_node_results' own-command filter would hide them. Waits at most
   *  `budget_ms` for the node to settle; returns false on expiry (output partial). */
  def output_command_at_offset(
      session: Headless.Session,
      node_name: Document.Node.Name,
      offset: Text.Offset,
      budget_ms: Long
  ): Boolean = {
    val (snapshot, settled) = settled_node_snapshot(session, node_name, budget_ms)
    snapshot.node.command_iterator().toList
      .find { case (_, command_offset) => command_offset == offset }
      .foreach { case (command, _) =>
        pretty_print_results(command, snapshot.command_results(command), hide_state_messages = false)
      }
    settled
  }

  /**
   * Status-aware, WALL-BOUNDED per-command report for a freshly inserted chunk.
   *
   * Unlike `output_node_results` (which prints every message into one flat buffer),
   * this:
   *   - polls until every command is consolidated/failed OR `wall_budget_ms` elapses
   *     (exactly ONE timeout; no per-command timeouts);
   *   - classifies each command (at/after `since_line`, i.e. the inserted chunk) as
   *     ok | failed | running | unprocessed via `Document_Status.Command_Status`;
   *   - on budget expiry returns the PARTIAL status (the still-`running` line is the loop),
   *     never throws.
   * Parallel proof checking (parallel_proofs) stays on underneath; the report is just
   * enumerated in source order.
   *
   * Each command also carries a `range` — its 1-based line+column start/end (columns are
   * UTF-16 units, i.e. LSP columns). Message-level position offsets do NOT exist for our
   * Sessions.DRAFT nodes (PIDE span tokens are position-less; jEdit underlines at command
   * granularity for the same reason), so diagnostics carry their OWNING COMMAND's range —
   * that is the design, not a workaround.
   *
   * Returns a JSON string: {"timed_out":bool,"elapsed_ms":int,
   *   "commands":[{"i":int,"line":int (chunk-relative, 1-based),"node_line":int (absolute),
   *                "kind":str,"status":str,
   *                "range":{"start":{"line":int,"col":int},"end":{"line":int,"col":int}},
   *                "messages":[{"sev":"error|warning","text":str}]}]}
   *
   * With `absolute_lines = true` (Repl_Session.replace_document's incremental
   * sync) the `line` field is the ABSOLUTE node line instead of chunk-relative —
   * the sync has no contiguous "chunk" to relativize against. The backend caller
   * marks such reports with "line_semantics": "absolute".
   */
  def node_status_report(
      session: Headless.Session,
      node_name: Document.Node.Name,
      since_line: Int,
      since_offset: Int,
      wall_budget_ms: Long,
      absolute_lines: Boolean = false
  ): Chunk_Report = {
    val start_ms = System.currentTimeMillis()
    val deadline = start_ms + wall_budget_ms

    def snap(): Document.Snapshot = bounded_stable_snapshot(session, node_name, deadline)

    def all_settled(snapshot: Document.Snapshot): Boolean = {
      val version = snapshot.version
      val state = snapshot.state  // the snapshot's own state (A-14)
      // an outdated snapshot is never settled: at the deadline the report says timed_out (REPL-38)
      !snapshot.is_outdated && snapshot.node.commands.forall { command =>
        scala.util.Try(state.command_status(version, command)).fold(
          _ => true, // version no longer tracked -> PIDE advanced -> done
          st => st.maybe_consolidated || st.is_failed
        )
      }
    }

    var snapshot = snap()
    var timed_out = false
    while (!timed_out && !all_settled(snapshot)) {
      if (System.currentTimeMillis() >= deadline || !session.is_ready) timed_out = true
      else { session.output_delay.sleep(); snapshot = snap() }
    }

    val version = snapshot.version
    val state = snapshot.state  // (A-14)
    val kinds = keyword_kinds(session, node_name, snapshot)

    def message_objs(command: Command): List[JSON.T] = {
      val results = snapshot.command_results(command)
      results.iterator.toList.flatMap {
        case (_, XML.Elem(Markup(markup_type, _), body)) =>
          val sev = markup_type match {
            case Markup.ERROR_MESSAGE   => Some("error")
            case Markup.WARNING_MESSAGE => Some("warning")
            case _                      => None
          }
          sev.flatMap { s =>
            val text = Pretty.string_of(body)
            if (text.nonEmpty) Some(JSON.Object("sev" -> s, "text" -> text): JSON.T)
            else None
          }
        case _ => None
      }
    }

    // One Line.Document for the whole node: converts each command's absolute char-offset
    // extent into a 1-based line/column range (columns = UTF-16 units = LSP columns).
    val line_doc = Line.Document(snapshot.node.source)

    // Per-command range JSON; None if offset/range conversion fails for a command
    // (shouldn't happen — the range is simply omitted rather than failing the report).
    def range_obj(start_offset: Text.Offset, length: Int): Option[JSON.T] =
      try {
        val r = line_doc.range(Text.Range(start_offset, start_offset + length))
        Some(JSON.Object(
          "start" -> JSON.Object("line" -> r.start.line1, "col" -> r.start.column1),
          "end" -> JSON.Object("line" -> r.stop.line1, "col" -> r.stop.column1)))
      } catch { case _: Exception => None }

    // Status per reported command, paired with its JSON object. We keep `status` alongside
    // the JSON so `success` can be computed without re-parsing the JSON we just built.
    // command_iterator preserves source order and yields the same command objects as
    // node.commands, plus each command's node-absolute char-offset start.
    val cmd_pairs: List[(String, JSON.T)] =
      snapshot.node.command_iterator().toList.zipWithIndex.flatMap { case ((command, start_offset), i) =>
        val start_line = snapshot.node.command_start_line(command).getOrElse(1)
        // own commands by token (REPL-35), not by start line: a command that absorbed the
        // chunk starts above it and reports line 1
        if (command.is_ignored || !own_command(command, start_offset, since_offset)) None
        else {
          val status = status_name(state, version, command)
          val base_fields: JSON.Object.T = JSON.Object(
            // chunk-relative line (1-based within the submitted chunk), so stuck_line /
            // failed line maps to the text the caller sent — not the absolute line in the
            // accumulated node. `node_line` keeps the absolute line for debugging. With
            // absolute_lines (incremental document sync), `line` IS the absolute line:
            // the replace diff has no contiguous chunk to relativize against.
            "i" -> i,
            "line" -> (if (absolute_lines) start_line else math.max(1, start_line - since_line + 1)),
            "node_line" -> start_line,
            "kind" -> command.span.name,
            // Isabelle's keyword kind of the command (thy_goal_stmt, prf_script, …): the fill
            // job's lemma list is built from it (CONTRACT §2)
            "keyword_kind" -> kinds.get(command.span.name).orNull,
            "status" -> status,
            "messages" -> message_objs(command)
          )
          val obj: JSON.T =
            range_obj(start_offset, command.length) match {
              case Some(range_json) => base_fields + ("range" -> range_json)
              case None             => base_fields
            }
          Some((status, obj))
        }
      }

    // Match the server's success rule (router.py): not timed out, at least one reported
    // command, and every reported command `ok`.
    val success = !timed_out && cmd_pairs.nonEmpty && cmd_pairs.forall(_._1 == "ok")

    // Authoritative `sorry`/`oops` detection: scan the chunk's PARSED commands (not the raw
    // text) so a `sorry` in a comment or string literal is NOT a false positive, while a real
    // `sorry`/`oops` command IS caught regardless of spacing. A theorem closed via sorry/oops
    // is not actually proved, so callers must treat used_sorry=true as "not proved".
    val used_sorry = snapshot.node.command_iterator().exists { case (command, start_offset) =>
      own_command(command, start_offset, since_offset) && !command.is_ignored &&
        (command.span.name == "sorry" || command.span.name == "oops")
    }

    val fields: JSON.Object.T = JSON.Object(
      "timed_out" -> timed_out,
      "success" -> success,
      "used_sorry" -> used_sorry,
      "elapsed_ms" -> (System.currentTimeMillis() - start_ms).toInt,
      "commands" -> cmd_pairs.map(_._2)
    )
    Chunk_Report(success, fields, timed_out)
  }

  // -----------------------------------------------------------------------
  // Read-only line-based queries (command_at_line / goals_at_line), consumed
  // via GET .../command_at_line and GET .../goals by the LSP-like file-sync
  // mode. Fully read-only: immutable snapshot, no edits, no ML probes — so
  // they work at ANY document position, including past a trailing theory `end`.
  // -----------------------------------------------------------------------

  /** Shared core: a fresh stable snapshot of the node plus the command containing
   *  `line` (1-based, matching the chunk-report convention), resolved with jEdit
   *  cursor semantics (Snapshot.current_command: the command at the line's first
   *  non-blank column, else the nearest non-ignored command before it — comment and
   *  blank lines map to the preceding command). Column 0 of an indented line lies in
   *  the whitespace span before its command, an ignored span, so the lookup started
   *  there answered the command before (verify M14, results round B1). None when
   *  `line` is out of range. */
  private def command_containing_line(
      session: Headless.Session,
      node_name: Document.Node.Name,
      line: Int
  ): Option[(Document.Snapshot, Line.Document, Command, Text.Offset)] =
    if (line < 1) None
    else {
      val snapshot = current_node_snapshot(session, node_name)  // never the previous version (IR-34)
      val line_doc = Line.Document(snapshot.node.source)
      val first_col = line_doc.lines.lift(line - 1)
        .map(l => l.text.indexWhere(c => !Character.isWhitespace(c))).filter(_ >= 0).getOrElse(0)
      for {
        offset <- line_doc.offset(Line.Position(line = line - 1, column = first_col))
        command <- snapshot.current_command(node_name, offset)
        start_offset <- snapshot.node.command_start(command)
      } yield (snapshot, line_doc, command, start_offset)
    }

  /** JSON {kind, source, range} for one command; `range` omitted if the offset/range
   *  conversion fails (shouldn't — the offset comes from the node itself). */
  private def command_info_json(
      line_doc: Line.Document,
      command: Command,
      start_offset: Text.Offset
  ): JSON.Object.T = {
    val base: JSON.Object.T = JSON.Object(
      "kind" -> command.span.name,
      "source" -> command.source)
    try {
      val r = line_doc.range(Text.Range(start_offset, start_offset + command.length))
      base + ("range" -> JSON.Object(
        "start" -> JSON.Object("line" -> r.start.line1, "col" -> r.start.column1),
        "end" -> JSON.Object("line" -> r.stop.line1, "col" -> r.stop.column1)))
    } catch { case _: Exception => base }
  }

  /** Last STATE_MESSAGE (rendered proof state) a command produced, if any. State
   *  messages only exist when the `show_states` PIDE option is on
   *  (ISABELLE_SHOW_STATES). */
  private def last_state_message(snapshot: Document.Snapshot, command: Command): Option[String] =
    snapshot.command_results(command).iterator.toList.collect {
      case (_, XML.Elem(Markup(markup_type, _), body)) if markup_type == Markup.STATE_MESSAGE =>
        Pretty.string_of(body)
    }.lastOption

  /** The command containing `line` (1-based) of the node, as JSON
   *  {found, kind, source, range}; {found:false, error} when out of range. */
  def command_at_line_json(
      session: Headless.Session,
      node_name: Document.Node.Name,
      line: Int
  ): String =
    command_containing_line(session, node_name, line) match {
      case Some((_, line_doc, command, start_offset)) =>
        JSON.Format(command_info_json(line_doc, command, start_offset) + ("found" -> true))
      case None =>
        Json_Reports.line_query_not_found(s"no command at line $line")
    }

  /** Rendered goal state before/after the command containing `line` (1-based), as JSON
   *  {found, command: {kind, source, range}, goals_before: [str], goals_after: [str]}.
   *
   *  `goals_after` is the command's LAST state message as ONE raw text element (no
   *  subgoal splitting — the numbered-subgoal format is not parsed). `goals_before`
   *  is the last state message of the immediately preceding non-ignored command, or
   *  [] when that command produced none (e.g. outside a proof). Both are empty when
   *  `show_states` is off. */
  def goals_at_line_json(
      session: Headless.Session,
      node_name: Document.Node.Name,
      line: Int
  ): String =
    command_containing_line(session, node_name, line) match {
      case Some((snapshot, line_doc, command, start_offset)) =>
        val goals_after = last_state_message(snapshot, command).toList
        val commands = snapshot.node.command_iterator().toList
        val index = commands.indexWhere { case (c, _) => c == command }
        val previous_command =
          if (index <= 0) None
          else commands.take(index).reverse.collectFirst { case (c, _) if !c.is_ignored => c }
        val goals_before = previous_command.flatMap(last_state_message(snapshot, _)).toList
        JSON.Format(JSON.Object(
          "found" -> true,
          "command" -> command_info_json(line_doc, command, start_offset),
          "goals_before" -> goals_before,
          "goals_after" -> goals_after))
      case None =>
        Json_Reports.line_query_not_found(s"no command at line $line")
    }

  // -----------------------------------------------------------------------
  // Hover / go-to-definition (fresh stable snapshot + Rendering; NO evaluation,
  // NO overlays). Consumed via GET .../hover and GET .../definition by the
  // LSP-like file-sync mode. Positions are 1-based line/col, UTF-16 columns
  // (LSP conventions, same as the Stage-2.1 chunk-report ranges).
  // -----------------------------------------------------------------------

  private def offset_at(line_doc: Line.Document, line: Int, col: Int): Option[Text.Offset] =
    if (line < 1 || col < 1) None
    else line_doc.offset(Line.Position(line = line - 1, column = col - 1))

  private def range_fields(r: Line.Range): JSON.Object.T =
    JSON.Object(
      "start" -> JSON.Object("line" -> r.start.line1, "col" -> r.start.column1),
      "end" -> JSON.Object("line" -> r.stop.line1, "col" -> r.stop.column1))

  /** Expand a leading `~~/` (Isabelle system prefix) to $ISABELLE_HOME so clients
   *  get an openable absolute path. */
  private def expand_isabelle_home(name: String): String =
    if (name.startsWith("~~/")) Isabelle_System.getenv("ISABELLE_HOME") + name.stripPrefix("~~")
    else name

  /** Hover info at a 1-based line/col: {found, range, contents: [str]}; the contents
   *  are the tooltip entries (entity kinds, types, documentation) as pretty text. */
  def hover_at_json(
      session: Headless.Session,
      node_name: Document.Node.Name,
      line: Int,
      col: Int
  ): String = {
    val snapshot = current_node_snapshot(session, node_name)  // never the previous version (IR-34)
    val line_doc = Line.Document(snapshot.node.source)
    offset_at(line_doc, line, col) match {
      case None => Json_Reports.line_query_not_found(s"no position at line $line col $col")
      case Some(off) =>
        // Isabelle 2026: Rendering is abstract; instantiate an anonymous
        // subclass with the upstream-default gui_style (as Find_Facts does).
        val rendering = new Rendering(snapshot, session.resources.options, session) {
          override def gui_style: GUI.Style = GUI.Style_Symbol_Decoded
        }
        rendering.tooltips(Rendering.tooltip_elements, Text.Range(off, off + 1)) match {
          case Some(info) =>
            JSON.Format(JSON.Object(
              "found" -> true,
              "range" -> range_fields(line_doc.range(info.range)),
              "contents" -> info.info.map(e => Pretty.string_of(List(e)))))
          case None =>
            Json_Reports.line_query_not_found(s"no hover info at line $line col $col")
        }
    }
  }

  private val hyperlink_elements: Markup.Elements =
    Markup.Elements(Markup.ENTITY, Markup.PATH, Markup.POSITION)

  /** A file target's position as 1-based line/col: when the entity carries a
   *  symbol range, decode it against the target file's text (jEdit's approach);
   *  otherwise fall back to the entity's 1-based line. */
  private def file_target_json(name: String, line: Int, range: Symbol.Range): JSON.T = {
    val file = expand_isabelle_home(name)
    val base: JSON.Object.T = JSON.Object("kind" -> "file", "file" -> file)
    if (range.start > 0) {
      try {
        val text = File.read(Path.explode(file))
        val r = Line.Document(text).range(Symbol.Text_Chunk(text).decode(range))
        base ++ JSON.Object("line" -> r.start.line1, "col" -> r.start.column1,
          "end_line" -> r.stop.line1, "end_col" -> r.stop.column1)
      } catch { case _: Exception => base + ("line" -> line) }
    } else base + ("line" -> line)
  }

  /** Resolve a command-id target to its node's line range. */
  private def id_target_json(snapshot: Document.Snapshot, id: Long, range: Symbol.Range): JSON.T =
    (for {
      start <- snapshot.find_command_position(id, range.start)
      stop <- snapshot.find_command_position(id, range.stop)
    } yield JSON.Object(
      "kind" -> "node",
      "node" -> start.name,
      "start_line" -> start.pos.line1,
      "end_line" -> stop.pos.line1): JSON.T)
      .getOrElse(JSON.Object("kind" -> "command_id", "id" -> id.toString))

  /** Go-to-definition at a 1-based line/col: {found, targets: [...]}. Heap/source
   *  entities resolve to {kind:"file", file, line, col, end_line, end_col}; entities
   *  defined in the DRAFT entry node itself resolve to {kind:"node", node,
   *  start_line, end_line} (the client maps node lines back to its buffer). */
  def definition_at_json(
      session: Headless.Session,
      node_name: Document.Node.Name,
      line: Int,
      col: Int
  ): String = {
    val snapshot = current_node_snapshot(session, node_name)  // never the previous version (IR-34)
    val line_doc = Line.Document(snapshot.node.source)
    offset_at(line_doc, line, col) match {
      case None => Json_Reports.line_query_not_found(s"no position at line $line col $col")
      case Some(off) =>
        val links = snapshot.cumulate[List[JSON.T]](
          Text.Range(off, off + 1), Nil, hyperlink_elements, _ =>
            {
              case (acc, Text.Info(_, XML.Elem(Markup.Path(name), _))) =>
                Some(JSON.Object("kind" -> "path", "file" -> expand_isabelle_home(name)) :: acc)
              case (acc, Text.Info(_, XML.Elem(Markup(Markup.ENTITY, props), _))) =>
                val target: Option[JSON.T] = props match {
                  case Position.Item_Def_File(name, l, range) =>
                    Some(file_target_json(name, l, range))
                  case Position.Item_Def_Id(id, range) =>
                    Some(id_target_json(snapshot, id, range))
                  case _ => None
                }
                target.map(_ :: acc)
              case (acc, Text.Info(_, XML.Elem(Markup(Markup.POSITION, props), _))) =>
                val target: Option[JSON.T] = props match {
                  case Position.Item_File(name, l, range) =>
                    Some(file_target_json(name, l, range))
                  case Position.Item_Id(id, range) =>
                    Some(id_target_json(snapshot, id, range))
                  case _ => None
                }
                target.map(_ :: acc)
              case _ => None
            })
        val targets = links match {
          case Text.Info(_, l) :: _ => l.reverse
          case _                    => Nil
        }
        if (targets.isEmpty)
          Json_Reports.line_query_not_found(s"no definition at line $line col $col")
        else JSON.Format(JSON.Object("found" -> true, "targets" -> targets))
    }
  }

  // -----------------------------------------------------------------------
  // Overlay query machinery (style-4): attach a registered print function to an
  // EXISTING host command, poll for the instance's finished status marker,
  // collect instance-tagged results, remove the overlay. No text edits — the
  // document, rollback chain, and history are untouched. Used by the LSP-like
  // sledgehammer_at (host = command at a line) AND, since 2026-09-30, by every
  // "current state" query of Backend_Probes (host = current_state_host).
  // -----------------------------------------------------------------------

  /** Host command for a "current state" overlay query: the node's LAST non-ignored
   *  command — its result state is the current toplevel state, exactly what a
   *  command appended at the tip would see. With `skip_end` the host is the last command
   *  before the THEORY's own `end` (`theory_end_offset`, by block depth), so the query
   *  observes the state the theory closed with (after `end` there is no theory context at
   *  all); a block's `end` is a host like any command (round 3 review IR-30: every trailing
   *  `end` was skipped, so after `context … end` and `end` the query ran inside the block).
   *  The theory's end is read from the same snapshot (one snapshot wait, IR-33). None when
   *  the node has no command. The snapshot is never the previous version (REPL-38, IR-34:
   *  an outdated one at the deadline raises, so no probe reports the state before the
   *  last edit). No wait for consolidation: the overlay's own deadline loop bounds the
   *  wait for a still-running host. */
  def current_state_host(
      session: Headless.Session,
      node_name: Document.Node.Name,
      skip_end: Boolean
  ): Option[Command] = {
    val snapshot = current_node_snapshot(session, node_name)
    val end_at = if (skip_end) theory_end_offset_of(snapshot) else None
    snapshot.node.command_iterator()
      .filter { case (command, offset) => !command.is_ignored && end_at.forall(offset < _) }
      .map(_._1).toList.lastOption
  }

  /** Result of an overlay query: (finished-in-budget, content lines, error lines).
   *  Each `writeln_result` on the ML side is one content line, in call order.
   *
   *  The query OWNS the node's overlay set and perspective while it runs: it
   *  replaces the whole set with this one overlay, and its `finally` resets the
   *  node to (required, empty perspective, no overlays), the state
   *  Repl_Session.enter_thy leaves (Edit_Utils.set_required_edit). That is
   *  correct only while
   *   (i) calls on one session are serialised (one ThreadedBackend worker per
   *       session on the Python side), so no second overlay is ever live. The
   *       one exception is `exit()`: since fork PR #5 a close runs it on its own
   *       thread beside an in-flight call, and it ends the session, so the
   *       overlay it may cut short is never read again; and
   *  (ii) nothing else sets a perspective or an overlay on this node.
   *  Code that runs two overlays on one session, or gives the node another
   *  perspective, must merge into the set instead of replacing it
   *  (docs/ISSUES.md REPL-16).
   *
   *  The perspective sent with the overlay is EMPTY (REPL-27, decision D10 (a)): a full
   *  perspective made every command visible, so the auto tools (auto_solve_direct,
   *  auto_quickcheck) ran on every lemma and their output reached later steps. What (a)
   *  leaves, by Isabelle's design: an overlay's host is sent to ML as visible whatever the
   *  perspective (thy_syntax.scala:42,49,321-323), and a visible goal command gets the
   *  registered print functions, auto tools included (command.ML:360-364, try.ML:72-81).
   *  So a query hosted on a `lemma` still runs the enabled auto tools there, and only
   *  there; they print only when they find something. The auto options are not pinned. */
  def overlay_query(
      session: Headless.Session,
      node_name: Document.Node.Name,
      host: Command,
      print_fn: String,
      args: List[String],
      budget_ms: Long
  ): (Boolean, List[String], List[String]) = {
    val instance = Document_ID.make().toString
    val overlays = Document.Node.Overlays.empty.insert(host, print_fn, instance :: args)
    session.update(Document.Blobs.empty, List(
      node_name -> Document.Node.Perspective[Text.Edit, Text.Perspective](
        true, Text.Perspective.empty, overlays)))  // REPL-27, D10 (a): never full
    try {
      val deadline = System.currentTimeMillis() + budget_ms
      var done = false
      while (!done && session.is_ready && System.currentTimeMillis() < deadline) {
        session.output_delay.sleep()
        val snap = bounded_stable_snapshot(session, node_name, deadline)
        done = snap.command_results(host).iterator.toList.exists {
          case (_, XML.Elem(Markup(Markup.RESULT, props), List(XML.Elem(m, _))))
            if Markup.Instance.unapply(props).contains(instance) => m.name == Markup.FINISHED
          case _ => false
        }
      }
      val snap = bounded_stable_snapshot(session, node_name, deadline)
      var content = List.empty[String]
      var errors = List.empty[String]
      for (case (_, XML.Elem(Markup(Markup.RESULT, props), body)) <- snap.command_results(host).iterator.toList
           if Markup.Instance.unapply(props).contains(instance)) {
        body match {
          // status markers (running/finished): no content
          case List(XML.Elem(m, _)) if m.name == Markup.RUNNING || m.name == Markup.FINISHED => ()
          case List(XML.Elem(m, b)) if m.name == Markup.ERROR =>
            errors = errors :+ Pretty.string_of(b)
          case _ =>
            val text = Pretty.string_of(body)
            if (text.nonEmpty) content = content :+ text
        }
      }
      (done, content, errors)
    } finally {
      // ALWAYS remove the overlay (restore the node's original empty perspective)
      session.update(Document.Blobs.empty, List(
        node_name -> Document.Node.Perspective[Text.Edit, Text.Perspective](
          true, Text.Perspective.empty, Document.Node.Overlays.empty)))
    }
  }

  /** Sledgehammer at a 1-based line via the `isabelle_pool_server_sledgehammer` overlay op
   *  (IPS_Sledgehammer.ML). Host = the command containing the line (jEdit cursor semantics);
   *  the op normalizes Forward-mode proof states via Proof.enter_backward, so any
   *  in-proof position works. Clean {found:false, error} when the line has no open
   *  goal. Consumed via POST .../sledgehammer_at by both MCPs. */
  def sledgehammer_at_json(
      session: Headless.Session,
      node_name: Document.Node.Name,
      line: Int,
      subgoal: Int,
      timeout_s: Int
  ): String =
    command_containing_line(session, node_name, line) match {
      case None => Json_Reports.line_query_not_found(s"no command at line $line")
      case Some((_, _, command, _)) =>
        val (done, content, errors) = overlay_query(
          session, node_name, command,
          "isabelle_pool_server_sledgehammer_query",
          List(timeout_s.toString, subgoal.toString),
          timeout_s.toLong * 1000L + Backend_Probes.sledgehammer_grace_ms(timeout_s))
        if (!done)
          JSON.Format(JSON.Object(
            "found" -> false,
            "error" -> s"sledgehammer timed out (budget ${timeout_s}s + grace)"))
        else if (errors.nonEmpty)
          JSON.Format(JSON.Object(
            "found" -> false,
            "error" -> (if (errors.head.contains("Unknown proof context"))
                          s"no open goal at line $line"
                        else errors.head)))
        else
          JSON.Format(JSON.Object("found" -> true, "results" -> content))
    }

  /** Sledgehammer for the server-side `fill_sorries` job: hosted on the command with
   *  the given INDEX in `command_iterator()` order — the same numbering the chunk
   *  report emits as `i` — so the goal BEFORE a `sorry` can be targeted even when
   *  `lemma … sorry` share one line (a line-based lookup resolves to the `sorry`).
   *  Runs the `isabelle_pool_server_sledgehammer_fill` op (max_proofs, provers, and a
   *  leading "subgoals=N" line). Every fact resting on sorry is sledgehammer's `del:`
   *  (FILL2-10, IPS_Sorry_Check.sorry_fact_override).
   *  JSON: {found, subgoals, results:[str]} or {found:false, subgoals, error}. */
  def sledgehammer_at_command_json(
      session: Headless.Session,
      node_name: Document.Node.Name,
      index: Int,
      subgoal: Int,
      timeout_s: Int,
      max_proofs: Int,
      provers: String,
      isar: Boolean = false
  ): String = {
    val snapshot = node_snapshot(session, node_name)
    val commands = snapshot.node.command_iterator().toList
    if (snapshot.is_outdated)  // the index would name a command of the previous version (IR-34)
      JSON.Format(JSON.Object("found" -> false, "subgoals" -> -1, "outdated" -> true, "error" -> OUTDATED_SNAPSHOT))  // IR-53
    else if (index < 0 || index >= commands.length)
      Json_Reports.line_query_not_found(s"no command with index $index")
    else {
      val (command, _) = commands(index)
      if (command.is_ignored)
        JSON.Format(JSON.Object("found" -> false, "subgoals" -> 0,
          "error" -> s"command $index is not a proper command"))
      else {
        val (done, content, errors) = overlay_query(
          session, node_name, command,
          "isabelle_pool_server_sledgehammer_fill_query",
          List(timeout_s.toString, subgoal.toString, max_proofs.toString, provers, if (isar) "1" else "0"),
          timeout_s.toLong * 1000L + Backend_Probes.sledgehammer_grace_ms(timeout_s))
        val (subgoals, results) = content match {
          case head :: rest if head.startsWith("subgoals=") =>
            (head.stripPrefix("subgoals=").filter(_.isDigit).toIntOption.getOrElse(0), rest)  // explicit nulls: no trim
          case other => (-1, other)  // header missing: the op did not get to run
        }
        val error_line = results.collectFirst { case l if l.startsWith("error=") => l.stripPrefix("error=") }
        if (!done)
          JSON.Format(JSON.Object("found" -> false, "subgoals" -> subgoals,
            "error" -> s"sledgehammer timed out (budget ${timeout_s}s + grace)"))
        else if (errors.nonEmpty)
          JSON.Format(JSON.Object("found" -> false, "subgoals" -> subgoals,
            "error" -> (if (errors.head.contains("Unknown proof context"))
                          s"no open goal at command $index"
                        else errors.head)))
        else if (error_line.isDefined)
          JSON.Format(JSON.Object("found" -> false, "subgoals" -> subgoals, "error" -> error_line.get))
        else
          JSON.Format(JSON.Object("found" -> true, "subgoals" -> subgoals, "results" -> results))
      }
    }
  }

  /** The fill job's probe before the hammer (2026-11-10), hosted like
   *  `sledgehammer_at_command_json`: runs the `isabelle_pool_server_fill_probe`
   *  op (try0 with `try0_s` per method; nitpick with `nitpick_s` when try0 fails
   *  and nitpick_s > 0) and returns its "key=value" lines as JSON:
   *  {ok, subgoals, goal, shape, split, try0, nitpick} or {ok:false, subgoals, error}. */
  def fill_probe_at_command_json(
      session: Headless.Session,
      node_name: Document.Node.Name,
      index: Int,
      subgoal: Int,
      try0_s: Int,
      nitpick_s: Int
  ): String = {
    val snapshot = node_snapshot(session, node_name)
    val commands = snapshot.node.command_iterator().toList
    if (snapshot.is_outdated)  // the index would name a command of the previous version (IR-34)
      JSON.Format(JSON.Object("ok" -> false, "subgoals" -> -1, "outdated" -> true, "error" -> OUTDATED_SNAPSHOT))  // IR-53
    else if (index < 0 || index >= commands.length)
      Json_Reports.line_query_not_found(s"no command with index $index")
    else {
      val (command, _) = commands(index)
      if (command.is_ignored)
        JSON.Format(JSON.Object("ok" -> false, "subgoals" -> 0,
          "error" -> s"command $index is not a proper command"))
      else {
        // try0 runs its methods in parallel (one try0_s each, a few rounds);
        // nitpick adds nitpick_s; the rest is pretty-printing
        val budget = (try0_s.toLong * 4L + nitpick_s.toLong + 30L) * 1000L
        val (done, content, errors) = overlay_query(
          session, node_name, command, "isabelle_pool_server_fill_probe_query",
          List(try0_s.toString, subgoal.toString, nitpick_s.toString), budget)
        def field(key: String): Option[String] =
          content.collectFirst { case l if l.startsWith(key + "=") => l.stripPrefix(key + "=") }
        val subgoals = field("subgoals").flatMap(_.filter(_.isDigit).toIntOption).getOrElse(-1)
        if (!done)
          JSON.Format(JSON.Object("ok" -> false, "subgoals" -> subgoals,
            "error" -> s"fill probe timed out (budget ${budget / 1000L}s)"))
        else if (errors.nonEmpty)
          JSON.Format(JSON.Object("ok" -> false, "subgoals" -> subgoals,
            "error" -> (if (errors.head.contains("Unknown proof context"))
                          s"no open goal at command $index"
                        else errors.head)))
        else if (field("error").isDefined)
          JSON.Format(JSON.Object("ok" -> false, "subgoals" -> subgoals, "error" -> field("error").get))
        else
          JSON.Format(JSON.Object(
            "ok" -> true, "subgoals" -> subgoals,
            "goal" -> field("goal").getOrElse(""),
            "shape" -> field("shape").getOrElse("atom"),
            "split" -> field("split").flatMap(_.toIntOption).getOrElse(1),
            "try0" -> field("try0").filter(_ != "none").getOrElse(""),
            "nitpick" -> field("nitpick").getOrElse("")))
      }
    }
  }

  /** The fill job's check of a found proof (Q1, design A; CONTRACT §1), hosted like
   *  `fill_probe_at_command_json`: runs the `isabelle_pool_server_fill_check` op, which replays
   *  `text` at the command's state on a goal of its own (`check_s` timeout) and reads Isabelle's
   *  oracles of the theorem it closes (IPS_Sorry_Check.fill_check). JSON, always these five keys:
   *  checked (the found proof ran at its host and closed its goal), skip_proof (that theorem
   *  holds the `skip_proof` oracle: a sorry), oracles (every oracle of it, short names, sorted),
   *  rests_on (the sorried theorems the walk names, short names; [] when none can be named),
   *  error (null; or Isabelle's line when the found proof failed at its host, `checked` false;
   *  or "could not be read: <line>" when the reading raised, a fact it uses whose own proof
   *  failed, `checked` true; or why the check could not run, `checked` false). */
  def fill_check_at_command_json(
      session: Headless.Session,
      node_name: Document.Node.Name,
      index: Int,
      text: String,
      check_s: Int
  ): String = {
    val snapshot = node_snapshot(session, node_name)
    val commands = snapshot.node.command_iterator().toList
    if (snapshot.is_outdated)  // the index would name a command of the previous version (IR-34)
      fill_check_not_run(OUTDATED_SNAPSHOT)
    else if (index < 0 || index >= commands.length)
      fill_check_not_run(s"no command with index $index")
    else {
      val (command, _) = commands(index)
      if (command.is_ignored) fill_check_not_run(s"command $index is not a proper command")
      else {
        val budget = fill_check_budget_ms(check_s)
        val (done, content, errors) = overlay_query(
          session, node_name, command, "isabelle_pool_server_fill_check_query",
          List(check_s.toString, text), budget)
        def values(key: String): List[String] =
          content.collect { case l if l.startsWith(key + "=") => l.stripPrefix(key + "=") }
        if (!done) fill_check_not_run(s"the check timed out (budget ${budget / 1000L}s)")
        else if (errors.nonEmpty)
          fill_check_not_run(
            if (errors.head.contains("Unknown proof context")) s"no open goal at command $index"
            else errors.head)
        else if (values("checked").isEmpty) fill_check_not_run("the check gave no answer")
        else
          JSON.Format(JSON.Object(
            "checked" -> values("checked").contains("1"),
            "skip_proof" -> values("skip_proof").contains("1"),
            "oracles" -> values("oracle"),
            "rests_on" -> values("rests_on"),
            "error" -> values("error").headOption.orNull))
      }
    }
  }

  /** The check's answer when it did not run: CONTRACT §1's object, `checked` false. */
  def fill_check_not_run(error: String): String =
    JSON.Format(JSON.Object("checked" -> false, "skip_proof" -> false, "oracles" -> Nil,
      "rests_on" -> Nil, "error" -> error))

  /** Q3 (design A; the fill job's final check): Isabelle's record of every fact the theory
   *  stores itself, read by IPS_Sorry_Check.fact_records on the node's last command before the
   *  theory's `end` (the state the theory closed with). JSON {ok: true, complete, facts,
   *  statements}: facts, one per stored fact, clean ones too: {fact (qualified name), name (short
   *  name), index (the report index of the command that bound its name: the chunk report's `i`,
   *  command_iterator order; null when not this node's), oracles (every oracle it rests on, short
   *  names, sorted), rests_on (the sorried theorems the walk names, short names), error (null, or
   *  the error of a proof it rests on that failed: then `oracles` and `rests_on` are empty,
   *  nothing could be read)}; complete: ML's last line counted every fact it listed, so the list
   *  is whole; statements: every command of the node of Isabelle's goal-statement kind
   *  (Keyword.THY_GOAL_STMT: `lemma`, `theorem`, …; the kind the fill job's lemma verdicts read
   *  from the report), {index, line, kind, names: the names its
   *  source binds, read by Isabelle's own statement grammar (IPS_Sorry_Check.goal_names; [] for an
   *  unnamed statement)}, so a statement that stores no fact (an unnamed lemma, a failed proof) is
   *  seen and named too (seventh round D4). {ok: false, error} when the
   *  query did not answer within `budget_ms`, or failed. */
  def fact_records_json(
      session: Headless.Session,
      node_name: Document.Node.Name,
      budget_ms: Long
  ): String =
    current_state_host(session, node_name, skip_end = true) match {
      case None =>
        JSON.Format(JSON.Object("ok" -> true, "complete" -> true, "facts" -> Nil, "statements" -> Nil))
      case Some(host) =>
        val snapshot = current_node_snapshot(session, node_name)
        val node = snapshot.node
        val kinds = keyword_kinds(session, node_name, snapshot)
        val indexed: List[(Command, Int)] =
          node.command_iterator().toList.zipWithIndex.map { case ((c, _), i) => (c, i) }
        val goals: List[(Command, Int)] =
          indexed.filter { case (c, _) =>
            !c.is_ignored && kinds.get(c.span.name).contains(Keyword.THY_GOAL_STMT)
          }
        // each statement's own source: IPS_Sorry_Check.goal_names reads the names it binds
        // with Isabelle's grammar
        val (done, content, errors) = overlay_query(
          session, node_name, host, "isabelle_pool_server_fact_records_query",
          goals.map(_._1.source), budget_ms)
        if (!done)
          JSON.Format(JSON.Object("ok" -> false,
            "error" -> s"the fact records timed out (budget ${budget_ms / 1000L}s)"))
        else if (errors.nonEmpty) JSON.Format(JSON.Object("ok" -> false, "error" -> errors.head))
        else {
          val by_id: Map[Long, (Command, Int)] = indexed.map { case (c, i) => c.id -> (c, i) }.toMap
          def bound_by(where: String): Option[Int] =
            space_explode(';', where).collectFirst {
              case kv if kv.startsWith("id:") => kv.stripPrefix("id:").toLongOption
            }.flatten.flatMap(by_id.get).map(_._2)
          def short(name: String): String = space_explode('.', name).drop(1).mkString(".")
          def names(field: String): List[String] = space_explode(',', field).filter(_.nonEmpty)
          val facts: List[JSON.T] = content.flatMap { line =>
            space_explode('\t', line) match {
              case List("fact", name, where, oracles, rests_on) =>
                Some(JSON.Object("fact" -> name, "name" -> short(name),
                  "index" -> bound_by(where).getOrElse(null), "oracles" -> names(oracles),
                  "rests_on" -> names(rests_on), "error" -> null))
              case List("failed", name, where, error) =>
                Some(JSON.Object("fact" -> name, "name" -> short(name),
                  "index" -> bound_by(where).getOrElse(null), "oracles" -> Nil, "rests_on" -> Nil,
                  "error" -> error))
              case _ => None
            }
          }
          val complete = content.exists { line =>
            space_explode('\t', line) match {
              case List("complete", n) => n.toIntOption.contains(facts.length)
              case _ => false
            }
          }
          val bound: Map[Int, List[String]] = content.flatMap { line =>
            space_explode('\t', line) match {
              case List("statement", k, ns) => k.toIntOption.map(_ -> names(ns))
              case List("statement", k) => k.toIntOption.map(_ -> Nil)
              case _ => None
            }
          }.toMap
          val statements: List[JSON.T] =
            goals.zipWithIndex.map { case ((c, i), k) =>
              JSON.Object("index" -> i, "line" -> node.command_start_line(c).getOrElse(null),
                "kind" -> kinds.get(c.span.name).orNull, "names" -> bound.getOrElse(k, Nil))
            }
          JSON.Format(JSON.Object("ok" -> true, "complete" -> complete, "facts" -> facts,
            "statements" -> statements))
        }
    }

  /** Isabelle's keyword kinds of a node's commands: the node's own syntax (its imports and its
   *  header's keywords), or the session's for a node not parsed yet (Session.recent_syntax,
   *  session.scala); never a hand-kept list. */
  def keyword_kinds(
      session: Headless.Session,
      node_name: Document.Node.Name,
      snapshot: Document.Snapshot
  ): Map[String, String] =
    snapshot.node.syntax.getOrElse(session.recent_syntax(node_name)).keywords.kinds

  /** The fill check's overlay budget: the replay's own timeout and a margin for the walk,
   *  the snapshot and an interrupt that reaches a busy tactic late (measured: 10 s for 3). */
  def fill_check_budget_ms(check_s: Int): Long = (check_s.toLong + 30L) * 1000L

  def node_source(session: Headless.Session, node_name: Document.Node.Name): String =
    current_node_snapshot(session, node_name).node.source  // never the previous version (REPL-38)
}

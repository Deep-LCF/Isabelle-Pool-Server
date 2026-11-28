package repl

import scala.jdk.CollectionConverters._

import isabelle._

/** Transient read-only probes of [[ReplBackend]]: open subgoals, in-proof
 *  predicate, local/global facts, sledgehammer, rendered proof state, source
 *  text, the find commands, and the generic `probe_transient` diagnostic primitive.
 *  These serve BOTH MCP servers — the chunk-centric one (state / subgoals / facts /
 *  sledgehammer / diagnostic tools) and the LSP-like read-only one.
 *
 *  Every STATE query is an OVERLAY QUERY, not a text edit:
 *  a Query_Operation (Isabelle's own `print_state`, `print_operation`, `find_theorems` and
 *  `find_consts`, or one registered in an IPS ML file, server/repl/src/ml/, every one
 *  loaded by init.thy) is attached as a temporary document overlay to the node's
 *  LAST command (`Repl_Session.current_state_host`), runs
 *  against that command's result state — which IS the current toplevel state,
 *  exactly what an appended command would see — and its instance-tagged
 *  results are read from the host's command_results
 *  (`Document_Utils.overlay_query`, the machinery `sledgehammer_at` already
 *  used). The document, rollback chain and command history are never touched,
 *  so there is nothing to discard and no probe can leak into the script.
 *  The wait is bounded by a per-query budget; on expiry the overlay is removed
 *  (cancelling the print task) and an error is raised.
 *
 *  FINISHED THEORIES (document ends with theory `end`): after `end` there is
 *  no theory context, so `open_subgoals`/`in_proof`/`sledgehammer`/
 *  `get_proof_state` short-circuit to their definitional answers (a successful
 *  `end` means no proof is open) and the fact queries host on the last command
 *  BEFORE `end` (`skip_end`), i.e. observe the state the theory closed with.
 *
 *  `probe_transient` is the one remaining INSERTION probe: it runs an
 *  arbitrary caller-supplied Isar command (`thm`, `term`, `print_*`, …), which
 *  no print function can do. It inserts the command, reads its output, and
 *  removes the edit again (before a trailing `end` via
 *  `Repl_Session.with_probe_before_end`, whose bracket always removes it). */
object Backend_Probes {
  /** Wall budgets for the overlay queries. Env-tunable, read once per JVM from
   *  the gateway's environment. The post-report probes of the three report calls
   *  (`verify_chunk`, `step_chunk_report`, `sync_document`) do NOT use these: Python
   *  passes their budget per call (`probe_budget_ms`, from Repl.SUBGOALS_TIMEOUT_S),
   *  and its wait is the request budget plus two probes plus the grace.
   *  The LOCAL_FACTS / GLOBAL_FACTS budgets are read only here. */
  val SUBGOALS_BUDGET_MS: Long =
    Repl_Settings.get("ISABELLE_REPL_SUBGOALS_TIMEOUT").flatMap(_.toLongOption).getOrElse(20L) * 1000L
  val LOCAL_FACTS_BUDGET_MS: Long =
    Repl_Settings.get("ISABELLE_REPL_LOCAL_FACTS_TIMEOUT").flatMap(_.toLongOption).getOrElse(20L) * 1000L
  val GLOBAL_FACTS_BUDGET_MS: Long =
    Repl_Settings.get("ISABELLE_REPL_GLOBAL_FACTS_TIMEOUT_MINUTES").flatMap(_.toLongOption).getOrElse(5L) * 60000L
  /** Grace added to the Isabelle-level sledgehammer timeout (the ATP budget)
   *  before the overlay is abandoned. The ML `timeout` bounds each prover, not
   *  the run: preplay and minimisation follow and on a hard goal take about as
   *  long again (measured: 148 s for timeout_s=120, and a fixed 150 s cut two
   *  runs short). Half the budget, 30 s at least; the
   *  Python waits (Session.sledgehammer{,_at}) add their margin on top. */
  def sledgehammer_grace_ms(timeout_s: Int): Long = math.max(30000L, timeout_s.toLong * 500L)

  val NOT_BEGUN_QUERY: String = "the theory is not begun, so the query did not run: call " +
    "enter_theory with imports, or send the theory header first"

  /** A diagnostic whose budget expired: Python's retry is larger_timeout. */
  def diagnostic_timed_out(wall_budget_ms: Long): Unit = {
    Repl_Output.set_timed_out(true)
    Repl_Output.add_error(
      s"Diagnostic timed out after ${wall_budget_ms} ms (still running): the query was " +
        "removed, the document is unchanged, the output is partial; retry with a larger timeout")
  }
}

trait Backend_Probes { this: ReplBackend =>
  import Backend_Probes._

  /** Run `print_fn` (an IPS Query_Operation name + "_query") as an overlay
   *  on the current-state host and return its result lines in order.
   *  `skip_end`: host on the command before the theory's own `end`, if the node has one
   *  (read from the host's snapshot: one snapshot wait). Raises
   *  `error` on budget expiry or when the ML side reported an error; [] when the
   *  node has no command yet — nothing to observe. */
  private def state_query(
      print_fn: String,
      args: List[String],
      budget_ms: Long,
      skip_end: Boolean
  ): List[String] =
    repl_session.current_state_host(skip_end) match {
      case None => Nil
      case Some(host) =>
        val (done, content, errors) = repl_session.overlay_query(host, print_fn, args, budget_ms)
        if (!done) error(s"Timeout waiting for $print_fn result (budget ${budget_ms} ms)")
        else if (errors.nonEmpty) error(s"$print_fn failed: ${errors.head}")
        else content
    }

  /** Before a step: `strict_before` (IPS_Strict_Queries.ML) on the document's last
   *  command (the door findings of `text` when `strict`, refused before anything runs), as
   *  tab-separated lines joined by newlines; the theory's own fact names stay in the prover
   *  under `token`. "" when the theory has not begun: there is no
   *  command to host the query, and the door after the step decides. Raises on budget expiry
   *  or an ML error. */
  def strict_before(text: String, strict: Boolean, token: String, budget_ms: Long): String =
    if (!repl_session.current_thy_begun) ""
    else state_query("isabelle_pool_server_strict_before_query",
      List(if (strict) "1" else "0", text, token), budget_ms,
      skip_end = true).mkString("\n")

  /** After a step: `strict_after` (IPS_Strict_Queries.ML) on the step's last command. The
   *  door reads the text as PIDE parsed it: `door` "step" = the kept step's or
   *  chunk's own commands (`own_commands_source`), "document" = the whole node, "" = none.
   *  From that text: the door findings (`strict`), whether it states an unnamed goal or has
   *  a `sorry`; then the facts the theory did not hold when `strict_before` stored its names
   *  under `token` that rest on an oracle or on a failed proof, and in the permissive mode,
   *  for an unnamed goal, whether the theory holds a fact resting on `sorry`. */
  def strict_after(strict: Boolean, door: String, token: String, budget_ms: Long): String =
    if (!repl_session.current_thy_begun) ""
    else {
      val text = door match {
        case "step" => repl_session.own_commands_source
        case "document" => repl_session.node_text
        case _ => ""
      }
      state_query("isabelle_pool_server_strict_after_query",
        List(if (strict) "1" else "0", text, token), budget_ms,
        skip_end = true).mkString("\n")
    }

  /** The fill job's final check: Isabelle's record of every fact the theory
   *  stores itself, read on the last command before the theory's `end`, as JSON
   *  {ok, facts: [{fact, name, line, command, kind, oracles, rests_on, error}], statements:
   *  [{line, command, kind}]} or {ok: false, error}; see Document_Utils.fact_records_json.
   *  The query waits for every proof of the theory to finish, as reading a theorem does. */
  def fact_records(budget_ms: Long): String = repl_session.fact_records(budget_ms)

  /** Isabelle session phase (`Ready`, `Terminated(...)`, ...); see
   *  Repl_Session.phase_string. */
  def session_phase(): String = repl_session.phase_string

  /** The prover's return code as Isabelle records it (its `Terminated` phase), waiting up to
   *  `wait_ms` for that phase; -1 while it runs. See Repl_Session.prover_return_code. */
  def prover_return_code(wait_ms: Long): Int = repl_session.prover_return_code(wait_ms)

  /** Isabelle's own words for a return code ("Return code: 137 (KILL SIGNAL)"). */
  def return_code_text(rc: Int): String = repl_session.return_code_text(rc)

  /** Poly/ML's out-of-store lines on this session's prover stderr since `since_ms` (epoch ms):
   *  "<epoch ms>\t<line>" per line, oldest first; see Repl_Session.store_lines_since.
   *  Read in the JVM: works after the prover died. */
  def store_lines_since(since_ms: Long): String = repl_session.store_lines_since(since_ms)

  /** Imports (newline-separated) a session acquired with `session_theories`
   *  (newline-separated) does not cover; newline-separated, empty when all are
   *  covered or cannot be judged. See Repl_Session.uncovered_imports. */
  def uncovered_imports(session_theories: String, requested: String): String = {
    def lines(s: String): List[String] = Library.split_lines(s).map(_.trim.nn).filter(_.nonEmpty)
    repl_session.uncovered_imports(lines(session_theories), lines(requested)).mkString("\n")
  }

  /** Pretty-printed open subgoals of the current proof state ([] when not in a
   *  proof — including after a trailing theory `end`, which closes the theory
   *  with no proof open by definition). Consumed via GET .../subgoals by both MCPs. */
  def open_subgoals(): java.util.List[String] = open_subgoals_within(SUBGOALS_BUDGET_MS).asJava

  private def open_subgoals_within(budget_ms: Long): List[String] =
    if (!repl_session.current_thy_begun) List()
    else if (repl_session.current_thy_ended) List()  // post-`end`: no proof can be open
    else state_query("isabelle_pool_server_goals_query", Nil, budget_ms, skip_end = false)

  /** True while the toplevel is inside a proof block (the ML `Toplevel.is_proof`
   *  predicate: true for the whole block lifetime, including after a terminal
   *  `show` while `qed` is still pending). Definitionally false after a trailing
   *  theory `end` (a successful `end` means no proof is open). */
  def in_proof(): Boolean = in_proof_within(SUBGOALS_BUDGET_MS)

  private def in_proof_within(budget_ms: Long): Boolean =
    if (!repl_session.current_thy_begun) false
    else if (repl_session.current_thy_ended) false  // post-`end`: no proof can be open
    else state_query("isabelle_pool_server_in_proof_query", Nil, budget_ms, skip_end = false) == List("1")

  /** The post-report probes of the three report calls, in one place:
   *  `in_proof`, then `open_subgoals` only when a proof is open, each with
   *  `budget_ms`. Right((proof_open, pending_qed)), or Left(the probe's failure). Every
   *  non-fatal exception is a failure, not only `ERROR`, so none escapes after the keep
   *  decision; the caller then discards the chunk. */
  private[repl] def post_report_probes(budget_ms: Long): Either[String, (Boolean, Boolean)] =
    try {
      val proof_open = in_proof_within(budget_ms)
      Right((proof_open, proof_open && open_subgoals_within(budget_ms).isEmpty))
    }
    catch {
      case ERROR(msg) => Left(msg)
      case scala.util.control.NonFatal(exn) => Left(exn.toString)
    }

  /** Isabelle's `theorems` print operation (Pure/Tools/print_operation.ML), as one block: in
   *  a proof the local facts under "local facts:", at theory level the theorems the last
   *  command added under "theorems:" (`Isar_Cmd.pretty_theorems`); consumed via
   *  GET .../facts/local by both MCPs. On a finished theory the query hosts on the command
   *  BEFORE the trailing `end`. */
  def local_facts(): java.util.List[String] = {
    val facts =
      if (!repl_session.current_thy_begun) List()
      else state_query("print_operation_query", List("theorems"), LOCAL_FACTS_BUDGET_MS,
             skip_end = true)
    facts.asJava
  }

  /** Facts of the current theory's global context, up to `limit`; consumed via
   *  GET .../facts/global by both MCPs. Same post-`end` hosting as local_facts. */
  def global_facts(limit: Int): java.util.List[String] = {
    require(limit > 0, "limit must be positive")
    val facts =
      if (!repl_session.current_thy_begun) List()
      else state_query("isabelle_pool_server_global_facts_query", List(limit.toString), GLOBAL_FACTS_BUDGET_MS,
             skip_end = true)
    facts.asJava
  }

  /** Run sledgehammer on the first subgoal with an Isabelle-level budget of
   *  `timeout_s` seconds; returns the collected suggestion lines. Consumed via
   *  the sledgehammer endpoint/tool by both MCPs. Meaningless after a trailing
   *  theory `end` (no open goal) or outside a proof — returns [] immediately
   *  rather than waiting out the budget. Same query operation as the LSP-like
   *  `sledgehammer_at`, hosted on the document's last command. */
  def sledgehammer(timeout_s: Int): java.util.List[String] = {
    // no open goal: say that nothing ran, not an empty "no proof found"
    def not_run(why: String) = List("outcome=not_run", s"reason=$why; sledgehammer did not run")
    val suggestions =
      if (!repl_session.current_thy_begun) not_run("no theory is begun, so there is no goal")
      else if (repl_session.current_thy_ended) not_run("the theory has ended (`end`), so there is no goal")
      else
        try
          state_query("isabelle_pool_server_sledgehammer_query", List(timeout_s.toString, "1"),
            timeout_s.toLong * 1000L + sledgehammer_grace_ms(timeout_s), skip_end = false)
        catch {
          case ERROR(msg) if msg.contains("Unknown proof context") =>
            not_run("not inside a proof, so there is no goal")
          // budget expiry: an answer the caller can act on, not an exception
          // that would surface as HTTP 500 "Internal server error"
          case ERROR(msg) if msg.contains("Timeout waiting for") =>  // an answer, not a suggestion
            List("outcome=timeout", s"reason=sledgehammer did not answer within its budget " +
              s"(${timeout_s}s + ${sledgehammer_grace_ms(timeout_s) / 1000L}s grace), so it was " +
              "stopped; nothing changed: use a smaller timeout_s or sledgehammer a smaller goal")
        }
    suggestions.asJava
  }

  /** Isabelle's `print_state` query operation (Pure/PIDE/query_operation.ML): the rendered
   *  proof state as one block, nothing outside a proof. Errors immediately on a finished
   *  theory instead of waiting out the budget (no proof can be open after `end`). */
  def get_proof_state(): Repl_Result = build_result {
    if (!repl_session.current_thy_begun)
      Repl_Output.add_error(
        "Cannot retrieve proof state without beginning theory."
      )
    else if (repl_session.current_thy_ended)
      Repl_Output.add_error(
        "Cannot retrieve proof state after theory end (theory is closed)."
      )
    else
      try
        state_query("print_state_query", Nil, SUBGOALS_BUDGET_MS, skip_end = false)
          .foreach(Repl_Output.add_output)
      catch { case ERROR(msg) => Repl_Output.add_error(msg) }
  }

  /** Execute a command TRANSIENTLY: insert it, capture its writeln/state output, then
   *  discard the edit so the theory node and rollback chain are untouched. This is the
   *  one INSERTION-based probe left (an arbitrary Isar command cannot run as a print
   *  function); the state queries above are overlays.
   *
   *  Use this for ANY read-only query (diagnostic, search, etc.) where you need the
   *  command's output but do NOT want it to persist in the proof script. Keyword
   *  allowlist/denylist gatekeeping is enforced upstream on the server side.
   *  Consumed via POST .../diagnostic by both MCP servers.
   *
   *  The wait for the command's evaluation is bounded by `wall_budget_ms` (the
   *  request's timeout): on expiry the output is whatever was produced so far, an
   *  error names the timeout, and the edit is removed as always — which cancels the
   *  runaway (e.g. a `find_theorems` over a huge fact base).
   *
   *  On a FINISHED theory (trailing `end`) the command is inserted BEFORE the `end`
   *  (an appended command would never execute) and removed again afterwards, leaving
   *  the document byte-identical. */
  def probe_transient(isar_string: String, wall_budget_ms: Long): Repl_Result = build_result {
    def note_timeout(settled: Boolean): Unit =
      if (!settled) diagnostic_timed_out(wall_budget_ms)
    if (!repl_session.current_thy_begun)
      Repl_Output.add_error(NOT_BEGUN_QUERY)
    else if (repl_session.current_thy_ended) {
      repl_session.with_probe_before_end { insert =>
        insert(isar_string).foreach { offset =>
          note_timeout(repl_session.output_command_at_offset(offset, wall_budget_ms))
        }
      }  // bracket removes the probe afterwards (try/finally)
    }
    else {
      repl_session.send_edit(isar_string)
      // read the output first, then drop the transient command (cancels it if still
      // running), in a finally so an exception cannot leave the probe in the node
      try note_timeout(repl_session.output_current_node_results(wall_budget_ms))
      finally repl_session.discard_last_edit()
    }
  }

  /** A `find_theorems` or `find_consts` command, run as Isabelle's own query operation of
   *  the same name on the current state ([[Find_Query]]): an overlay, no document edit, so
   *  it can run while a fill job works on the document. Its output is what the command
   *  prints, without the proof state a command in a proof prints after it. The wait is
   *  bounded by `wall_budget_ms` (the request's timeout); on expiry the overlay is removed
   *  and the answer says so. On a finished theory it hosts on the command before `end`. */
  def find_query(isar_string: String, wall_budget_ms: Long): Repl_Result = build_result {
    if (!repl_session.current_thy_begun) Repl_Output.add_error(NOT_BEGUN_QUERY)
    else
      Find_Query.read(repl_session.outer_keywords, isar_string) match {
        case Left(msg) => Repl_Output.add_error(msg)
        case Right((operation, args)) =>
          repl_session.current_state_host(skip_end = true).foreach { host =>
            val (done, content, errors) =
              repl_session.overlay_query(host, operation + "_query", args, wall_budget_ms)
            content.foreach(Repl_Output.add_output)
            errors.foreach(Repl_Output.add_error)
            if (!done) diagnostic_timed_out(wall_budget_ms)
          }
      }
  }

  /** True when every command of the current node has settled within `budget_ms` (none
   *  still running). The kept-run sweep asks it before resetting: a run kept by
   *  a timed-out incremental load that has since finished by itself is not reset. Prints
   *  nothing (no command is the call's own). */
  def node_settled(budget_ms: Long): Boolean = repl_session.settle_current_node(budget_ms)

  /** Current theory source text; consumed via GET .../source by both MCPs. */
  def get_source(): Repl_Result = build_result {
    Repl_Output.add_output(repl_session.current_source)
  }
}

package repl

import isabelle._

/** LSP-like file-sync surface of [[ReplBackend]]: load a chunk (typically a
 *  whole document) and report per-command status WITHOUT rolling back ordinary
 *  failures — the broken state stays in the node so the caller can inspect and
 *  fix it (the dual of `verify_chunk`'s transactional semantics). Consumed via
 *  PUT /api/v1/sessions/{id}/document with report=true — the file-sync
 *  primitive of the LSP MCP (mcp_servers/lsp).
 *
 *  Also hosts the INCREMENTAL file-sync primitive `sync_document` (Phase B1):
 *  a spliff-diffed PIDE replace edit against the live node, so re-syncs after
 *  small agent edits re-process only the changed tail instead of resetting
 *  and re-elaborating the whole file (see its Scaladoc for the fallback
 *  contract and the divergent timeout semantics).
 *
 *  Also hosts the LSP-like READ-ONLY queries: the line queries (`command_at_line`,
 *  `goals_at_line`) and the position queries (`hover_at`, `definition_at`) are
 *  snapshot-based — no edits, no ML — so they work at any document position,
 *  including past a trailing theory `end`; `sledgehammer_at` and the fill job's
 *  `sledgehammer_at_command{,_isar}` / `fill_probe_at_command` / `fill_check_at_command` are overlay
 *  queries on a chosen command (Document_Utils.overlay_query).
 *
 *  Semantics: on BUDGET TIMEOUT the chunk IS discarded (to cancel a runaway
 *  command); on ordinary failure it is kept. The `probe_state` flag controls
 *  whether proof_open/pending_qed are probed — callers pass false when the
 *  text ends with theory `end`; the backend also checks the node itself (after
 *  a successful `end` no proof is open, so nothing is probed). */
trait Backend_File_Ops { this: ReplBackend =>

  /**
   * Load a chunk and report per-command status, WITHOUT rollback on ordinary
   * failure (LSP-style: broken state stays in the node so the caller can
   * inspect and fix it — the dual of verify_chunk's transactional semantics).
   * Returns the same JSON per-command report shape as verify_chunk.
   * Used by the LSP-like file-sync mode via load_document
   * (PUT /api/v1/sessions/{id}/document with report=true).
   *
   * Three caveats:
   *  - On BUDGET TIMEOUT the chunk IS discarded (discard_last_edit) to cancel
   *    the runaway command — leaving a looping `metis` churning is never what a
   *    caller wants. The report's `timed_out`/`running` line names the loop.
   *  - `proof_open`/`pending_qed` are only probed when the chunk succeeded AND
   *    `probe_state` is true (callers pass false when the text ends with
   *    theory `end`). On failure both are false (the caller inspects
   *    `commands[]` instead).
   *  - When the kept chunk leaves the document ending with theory `end`, both
   *    are false WITHOUT probing: a successful `end` means no proof is open.
   *    This check reads the node itself, so it holds whatever `probe_state` says.
   *  - The probes run with `probe_budget_ms` (Python's budget, REPL-11 D1 R2).
   *    When one fails, the report is kept, `proof_open`/`pending_qed` are JSON
   *    null (unknown) and `probe_error` names the failure.
   */
  def step_chunk_report(
      isar_string: String, wall_budget_ms: Long, probe_state: Boolean, probe_budget_ms: Long
  ): String = {
    Repl_Output.reset()
    // Guard on ENTERED (not begun): for a full-file load the theory header is part of
    // the chunk itself, so `current_thy_begun` is still false before this first edit —
    // send_edit processes the header as part of the insertion (need_header_processing).
    if (!repl_session.entered_some_thy)
      Json_Reports.failed_chunk_report("no theory entered")
    else {
      repl_session.send_edit(isar_string)
      val report = repl_session.chunk_status_report(wall_budget_ms)
      if (report.timed_out) repl_session.discard_last_edit()
      val probe =
        !report.timed_out && report.success && !repl_session.current_thy_ended && probe_state
      JSON.Format(Json_Reports.with_header_error(report.fields ++ probe_fields(probe, probe_budget_ms)))
    }
  }

  /** `proof_open` / `pending_qed` of a report (both false without probing), or JSON null
   *  for both plus `probe_error` when a probe fails (REPL-11, D1). */
  private def probe_fields(probe: Boolean, probe_budget_ms: Long): JSON.Object.T =
    if (!probe) JSON.Object("proof_open" -> false, "pending_qed" -> false)
    else post_report_probes(probe_budget_ms) match {
      case Right((proof_open, pending_qed)) =>
        JSON.Object("proof_open" -> proof_open, "pending_qed" -> pending_qed)
      case Left(error) =>
        JSON.Object("proof_open" -> null, "pending_qed" -> null, "probe_error" -> error)
    }

  /** INCREMENTAL counterpart of step_chunk_report (Phase B1): diff `text`
   *  against the live node and submit the difference as ONE PIDE edit, so PIDE
   *  re-processes only from the first changed command onward (jEdit-style),
   *  instead of the caller resetting and re-elaborating from line 1.
   *
   *  Returns the same JSON per-command report shape as step_chunk_report, with
   *  two contract additions:
   *   - `"line_semantics": "absolute"` — command `line` fields are ABSOLUTE
   *     node lines (the replace diff has no contiguous chunk to relativize
   *     against), and the report covers the WHOLE node (REPL-5, D4a; port of
   *     fork 1532f42): only the commands from the first change on are
   *     re-processed, the earlier ones keep their settled status.
   *   - `"fallback": "no_begun_theory" | "header_changed"` INSTEAD of a report
   *     when no incremental edit may be attempted (no begun theory, or the
   *     first diff hunk touches the `theory … begin` span — includes a
   *     theory-name change). The caller MUST fall back to the reset path.
   *
   *  TIMEOUT SEMANTICS differ from step_chunk_report ON PURPOSE: on budget
   *  expiry the replace edit is NOT discarded — a replace is an interleaved
   *  insert/remove sequence with no single insert to discard, unlike the
   *  append-only chunk step_chunk_report can drop via discard_last_edit. The
   *  report carries timed_out=true and the partial state stays for inspection
   *  (LSP-style). probe_state has the same meaning as in step_chunk_report. */
  def sync_document(
      text: String, wall_budget_ms: Long, probe_state: Boolean, probe_budget_ms: Long
  ): String = {
    Repl_Output.reset()
    repl_session.replace_document(text, wall_budget_ms) match {
      case Left(reason) => Json_Reports.sync_fallback_report(reason)
      case Right(report) =>
        // a timed-out replace is kept (no discard) — see scaladoc
        val probe =
          !report.timed_out && report.success && !repl_session.current_thy_ended && probe_state
        JSON.Format(Json_Reports.with_header_error(
          report.fields ++ probe_fields(probe, probe_budget_ms) + ("line_semantics" -> "absolute")))
    }
  }

  /** Read-only jEdit-style query: the command containing `line` (1-based) of the
   *  current node, as JSON {found, kind, source, range}. Snapshot-based — no edits,
   *  no ML probes — so it is safe at ANY document position, including past a trailing
   *  theory `end`. Consumed via
   *  GET /api/v1/sessions/{id}/command_at_line by the LSP-like file-sync mode. */
  def command_at_line(line: Int): String = {
    Repl_Output.reset()
    repl_session.command_at_line(line)
  }

  /** Read-only jEdit-style query: rendered goal state before/after the command
   *  containing `line` (1-based), as JSON
   *  {found, command: {kind, source, range}, goals_before: [str], goals_after: [str]}.
   *  REQUIRES the `show_states` PIDE option (state messages only exist with it on —
   *  ISABELLE_SHOW_STATES, default true since Stage 2.2). Consumed via
   *  GET /api/v1/sessions/{id}/goals by the LSP-like file-sync mode. */
  def goals_at_line(line: Int): String = {
    Repl_Output.reset()
    repl_session.goals_at_line(line)
  }

  /** Hover info at a 1-based line/col (UTF-16 columns), as JSON
   *  {found, range, contents: [str]}. Snapshot + Rendering — no evaluation, no
   *  edits, no overlays. Consumed via GET /api/v1/sessions/{id}/hover by the
   *  LSP-like file-sync mode. */
  def hover_at(line: Int, col: Int): String = {
    Repl_Output.reset()
    repl_session.hover_at(line, col)
  }

  /** Go-to-definition at a 1-based line/col, as JSON {found, targets: [...]}.
   *  Heap/source entities resolve to file positions (`~~/` expanded); entities
   *  defined in the entry node itself resolve to in-node line ranges. Snapshot
   *  markup only — no evaluation. Consumed via GET /api/v1/sessions/{id}/definition
   *  by the LSP-like file-sync mode. */
  def definition_at(line: Int, col: Int): String = {
    Repl_Output.reset()
    repl_session.definition_at(line, col)
  }

  /** Sledgehammer on the goal of the command with report index `index` (the
   *  server-side `fill_sorries` job: host = the command before a `sorry`), with
   *  `max_proofs` and an optional space-separated `provers` list. JSON:
   *  {found, subgoals, results} or {found:false, subgoals, error}. Slot-bounded
   *  server-side (services/sledgehammer_slots.py) like the other sledgehammer
   *  entry points. `keep`: space-separated names of the job's proved targets; every
   *  other fact resting on sorry is left out (`del:`, FILL2-10). */
  def sledgehammer_at_command(index: Int, subgoal: Int, timeout_s: Int, max_proofs: Int, provers: String, keep: String): String = {
    Repl_Output.reset()
    repl_session.sledgehammer_at_command(index, subgoal, timeout_s, max_proofs, provers, false, keep)
  }

  /** As above with `isar_proofs = true`: a structured proof when the one-liner fails (fill job, 2026-11-10). */
  def sledgehammer_at_command_isar(index: Int, subgoal: Int, timeout_s: Int, max_proofs: Int, provers: String, keep: String): String = {
    Repl_Output.reset()
    repl_session.sledgehammer_at_command(index, subgoal, timeout_s, max_proofs, provers, true, keep)
  }

  /** The fill job's check of a found proof (Q1, design A): `text` replayed at the state of the
   *  command with report index `index` (`check_s` timeout), and Isabelle's oracles of the
   *  theorem it closes read. JSON: {checked, skip_proof, oracles, rests_on, error}
   *  (Document_Utils.fill_check_at_command_json). */
  def fill_check_at_command(index: Int, text: String, check_s: Int): String = {
    Repl_Output.reset()
    repl_session.fill_check_at_command(index, text, check_s)
  }

  /** The fill job's probe before the hammer: try0, goal shape, nitpick (2026-11-10). */
  def fill_probe_at_command(index: Int, subgoal: Int, try0_s: Int, nitpick_s: Int): String = {
    Repl_Output.reset()
    repl_session.fill_probe_at_command(index, subgoal, try0_s, nitpick_s)
  }

  /** Sledgehammer on the open goal at a 1-based line (optional subgoal index),
   *  via the `isabelle_pool_server_sledgehammer` overlay print op (REPL.ML) — no text
   *  edits. JSON: {found, results: [str]} or {found:false, error} (no open goal /
   *  timeout). Consumed via POST /api/v1/sessions/{id}/sledgehammer_at
   *  (slot-bounded server-side, services/sledgehammer_slots.py). */
  def sledgehammer_at(line: Int, subgoal: Int, timeout_s: Int): String = {
    Repl_Output.reset()
    repl_session.sledgehammer_at(line, subgoal, timeout_s)
  }
}

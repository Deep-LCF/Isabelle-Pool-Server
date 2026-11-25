package repl

import isabelle._

import scala.jdk.CollectionConverters._

/** Execution surface of [[ReplBackend]] consumed by the chunk-centric MCP via
 *  the HTTP server's /commands (`step`), /verify_chunk, /checkpoints
 *  (`save_state` / `restore_state`), and /rollback endpoints, plus the
 *  vectorised-environment ops (`vectorise` / `scalarise` / `vector_step`,
 *  from the original REPL prototype).
 *
 *  Unlike Backend_File_Ops, `verify_chunk` is TRANSACTIONAL: a failed or
 *  timed-out chunk is rolled back via `discard_last_edit`, leaving no trace in
 *  the theory node (see its Scaladoc). */
trait Backend_Chunk_Ops { this: ReplBackend =>

  /** Remove the most recent text edit and report the resulting node output;
   *  consumed via POST .../rollback. The settle wait is bounded by the env
   *  default (Repl_Session.SETTLE_BUDGET_MS); a node still running afterwards
   *  is reported, not waited for. */
  def rollback(): Repl_Result = build_result {
    repl_session.rollback_last_text_edit()
    if (!Repl_Output.has_failure && !repl_session.settle_current_node(Repl_Session.SETTLE_BUDGET_MS))
      Repl_Output.add_warning(  // the rollback was applied: a note, not a failure (G1 / B11)
        s"rolled back; an earlier command was still running ${Repl_Session.SETTLE_BUDGET_MS} ms later")
  }

  /** After a document load on the reset path: the loaded text becomes the base that a
   *  rollback stops at (caller-reporting G5). Called by Python's load_document. */
  def seal_document_load(): Repl_Result = build_result {
    repl_session.seal_document_load()
  }

  /** Insert one command (or chunk) as a single edit and report its output under a
   *  wall budget; consumed via POST .../commands (`wall_budget_ms` = the request's
   *  timeout). TRANSACTIONAL ON TIMEOUT (owner decision 2026-09-30, same rule as
   *  verify_chunk): if the node has not settled when the budget expires, the
   *  just-inserted command is discarded — removing its edit is the only cancellation
   *  primitive, and it is what frees this session's worker thread instead of leaving
   *  a looping `metis` churning behind every later request (docs/ISSUES.md Bug 15).
   *  The result then carries an error naming the timeout and `success=false`; the
   *  caller may retry with a larger timeout. Only an edit this call actually inserted
   *  is discarded (send_edit can reject the text before inserting, e.g. a header whose
   *  name does not match the entered theory). After a trailing `end` nothing is inserted
   *  (REPL-30, A-13): the command would fail outside a theory and stay in the document.
   *
   *  `rollback_failed` (the strict mode; owner O15 (a), round 3 review IR-19): a step whose
   *  own commands failed is discarded in the same call, as `verify_chunk` discards a failed
   *  chunk, so no failed text stays to change how PIDE lexes the next step. */
  def step(isar_string: String, wall_budget_ms: Long, rollback_failed: Boolean): Repl_Result =
    build_result {
      if (repl_session.current_thy_ended)
        Repl_Output.add_error(Backend_Chunk_Ops.THEORY_ENDED)
      else step_inserting(isar_string, wall_budget_ms, rollback_failed)
    }

  private def step_inserting(isar_string: String, wall_budget_ms: Long,
      rollback_failed: Boolean): Unit = {
    val before = repl_session.last_text_edit
    repl_session.send_edit(isar_string)
    val inserted = repl_session.last_text_edit.exists(e => !before.exists(_ eq e))
    Repl_Output.set_in_node(inserted)  // IR-60: cleared below when the text is discarded
    Repl_Output.set_inserted(inserted)
    if (!repl_session.output_current_node_results(wall_budget_ms)) {
      Repl_Output.set_timed_out(true)
      if (inserted) {
        repl_session.discard_last_edit()
        Repl_Output.set_in_node(false)
      }
      Repl_Output.add_error(
        s"Command timed out after ${wall_budget_ms} ms (still running)" +
          (if (inserted) " — rolled back, the document is unchanged; retry with a larger timeout"
           else ""))
    }
    else {
      try {
        if (inserted && repl_session.last_insertion_continues_token)  // IR-40, owner O21
          Repl_Output.add_error(Backend_Chunk_Ops.CONTINUES_TOKEN)
      } catch { case ERROR(msg) => Repl_Output.add_error("the step's token boundary could not be checked: " + msg) }
      if (inserted && rollback_failed && Repl_Output.has_failure) {
        repl_session.discard_last_edit()
        Repl_Output.set_in_node(false)
        Repl_Output.add_error(Backend_Chunk_Ops.STRICT_ROLLED_BACK)
      }
    }
  }

  /**
   * Verify a whole proof CHUNK in one shot: insert it as a single edit (parallel proof
   * checking stays on per parallel_proofs), then return a JSON per-command status report
   * under ONE wall budget (no per-command timeouts). On budget expiry the report is partial
   * and names the still-`running` line (the loop). Requires the theory to be begun.
   * Consumed via POST .../verify_chunk — the chunk-centric MCP's only execution tool.
   *
   * TRANSACTIONAL: the chunk is kept in the theory node only if it verifies fully
   * (`Chunk_Report.success`); on any failure OR timeout it is rolled back via
   * `discard_last_edit` so the attempt leaves no trace. This makes repeated attempts
   * independent: the next try can't hit "Duplicate fact declaration" (re-declaring the same
   * lemma) or "Bad context for command ... -- using reset state" (a still-running command
   * poisoning the node), and the removal edit cancels the obsolete (e.g. looping `metis`)
   * command instead of leaving it churning. Since the theory is begun, send_edit always
   * records the chunk as the last text edit, so discard removes exactly this chunk.
   *
   * The report carries `proof_open`: even a `success` chunk (no command errors) may leave an
   * UNCLOSED proof — e.g. `theorem ... using assms` or a trailing `have ...` with no `qed`.
   * Such a chunk is kept (so the caller can `sledgehammer` the open goal), but `proof_open`
   * is true so the caller knows the theorem is NOT actually proved and must close it (or
   * rollback) before starting a new `theorem`/`lemma` — declaring one while a proof is open
   * is exactly what triggers "Bad context for command -- using reset state". `proof_open` is
   * the ML `Toplevel.is_proof` predicate (block lifetime), NOT bare subgoal counting: a
   * successful terminal `show` leaves zero subgoals but the block still awaits `qed`, and
   * batch builds reject that with "Goal present in this block". In that situation the report
   * also carries `pending_qed`=true so the caller knows the only missing step is `qed`
   * (vs. real remaining goals, which need proof work). For a rolled-back (failed) chunk
   * both are false (nothing was kept).
   *
   * The probes after a successful report run with `probe_budget_ms` (Python's budget,
   * REPL-11 D1 R2). When one fails, the chunk is discarded and the call fails:
   * `success` false, the commands kept, an `error` that names the probe and says the
   * chunk was rolled back and can be retried, and `probe_error`. When the discard fails
   * too, the session state is unknown: the `error` says so and `state_unknown` is true,
   * and Python discards the session (error_kind `session_poisoned`).
   */
  def verify_chunk(isar_string: String, wall_budget_ms: Long, probe_budget_ms: Long): String = {
    Repl_Output.reset()
    if (!repl_session.current_thy_begun)
      Json_Reports.failed_chunk_report(  // G33: why, and what to do
        "the theory is not begun (no theory header yet), so nothing was inserted: call " +
          "enter_theory with imports, or send the theory header first")
    else if (repl_session.current_thy_ended)  // REPL-30 (A-13): nothing to verify against
      Json_Reports.failed_chunk_report(Backend_Chunk_Ops.THEORY_ENDED)
    else {
      repl_session.send_edit(isar_string)
      val (report, continues) =
        try {
          val r = repl_session.chunk_status_report(wall_budget_ms)
          (r, repl_session.last_insertion_continues_token)  // IR-40
        }
        catch {
          case exn: Throwable =>  // before the keep decision: drop the chunk (REPL-31)
            try repl_session.discard_last_edit() catch { case ERROR(_) => }
            throw exn
        }
      if (!report.success || continues) {
        repl_session.discard_last_edit()
        val fields = report.fields + ("proof_open" -> false) + ("pending_qed" -> false)
        JSON.Format(Json_Reports.with_header_error(
          if (continues) fields + ("success" -> false) + ("error" -> Backend_Chunk_Ops.CONTINUES_TOKEN)
          else fields))
      }
      else post_report_probes(probe_budget_ms) match {
        case Right((proof_open, pending_qed)) =>  // kept chunk; qed may be all that is missing
          JSON.Format(report.fields + ("proof_open" -> proof_open) + ("pending_qed" -> pending_qed))
        case Left(probe) =>
          val rolled_back =
            try { repl_session.discard_last_edit(); true }
            catch { case ERROR(_) => false }
          val error =
            if (rolled_back)
              "post-report probe failed: " + probe +
                "; the chunk was rolled back and can be retried"
            else
              "post-report probe failed: " + probe +
                "; rolling the chunk back failed too, so the session state is unknown"
          JSON.Format(report.fields + ("success" -> false) + ("proof_open" -> false) +
            ("pending_qed" -> false) + ("error" -> error) + ("probe_error" -> probe) +
            ("state_unknown" -> !rolled_back))
      }
    }
  }

  /** Checkpoint: snapshot every entered theory's status and return the new state
   *  id; consumed via the checkpoints endpoints. */
  def save_state(): EnvStateID = repl_session.save_state()

  /** Restore a checkpoint by id (diff-based edits against the current status);
   *  false if the id is unknown. Consumed via the checkpoints endpoints. */
  def restore_state(state_id: EnvStateID): Boolean = repl_session.restore_state(state_id)

  /** Fork the current theory into `size` duplicate environments for vector
   *  stepping (from the original REPL prototype). */
  def vectorise(size: Int): Unit =
    repl_session.vectorise(size)

  /** Collapse the vectorised environments, keeping duplicate `index_to_keep`. */
  def scalarise(index_to_keep: Int): Unit =
    repl_session.scalarise(index_to_keep)

  /** Apply one command per duplicate environment created by `vectorise`. */
  def vector_step(isar_strings: java.util.List[String]): Repl_Result = build_result {
    repl_session.send_vector_edit(isar_strings.asScala.toList)
    if (!repl_session.output_current_node_results(Repl_Session.SETTLE_BUDGET_MS))
      Repl_Output.add_error(
        s"vector_step: node still processing after ${Repl_Session.SETTLE_BUDGET_MS} ms; output is partial")
  }
}

object Backend_Chunk_Ops {
  /** The answer of `step` / `verify_chunk` after a trailing theory `end` (REPL-30). */
  val THEORY_ENDED: String =
    "theory already ended: the document ends with `end`; nothing was inserted"

  /** The error of a step or chunk that does not start at a token boundary (IR-40, O21). */
  val CONTINUES_TOKEN: String =
    "the text continues an unclosed comment, string or cartouche of the text before it, " +
      "so Isabelle reads it as part of that; close it first"

  /** The note after a failed step in the strict mode (O15 (a)). */
  val STRICT_ROLLED_BACK: String =
    "strict mode: the step failed, so it was rolled back; the document is unchanged"
}

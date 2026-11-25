package repl

import isabelle.{JSON, Output}

import scala.collection.mutable

/** Result buffer for one backend call (`Repl_Result`, returned over Py4J) and
 *  its thread-local accumulator ([[Repl_Output]]). Shared infrastructure:
 *  every output-producing method on [[ReplBackend]] in both workflows funnels
 *  through `build_result` → this buffer. */
class Repl_Result() {

  sealed trait Message { def message: String }
  private case class OutputMessage(message: String) extends Message
  private case class ErrorMessage(message: String) extends Message
  private case class WarningMessage(message: String) extends Message

  private val message_buffer = new mutable.ListBuffer[Message]()
  private val status_buffer = new mutable.ListBuffer[String]()
  private var text_in_node = false

  /** The call's text is in the node when it returns: a step inserted it and nothing rolled it
   *  back (round 3 W-round review IR-60). False for a step that timed out, one the strict mode
   *  rolled back, one after `end` (nothing inserted), and every call that is not a step. Python
   *  reads a failed step's flags from the node only when this is true. */
  def in_node(): Boolean = text_in_node

  private[repl] def set_in_node(b: Boolean): Unit = text_in_node = b

  private var text_inserted = false
  private var budget_expired = false

  /** A step inserted its text (it may have been discarded since: `in_node` says). False when
   *  nothing was inserted: after `end`, a refused header or name. Python says which state the
   *  call left (caller-reporting, owner 2026-11-17). */
  def inserted(): Boolean = text_inserted

  /** A step's wall budget expired, so its text was discarded: a larger timeout may help. */
  def timed_out(): Boolean = budget_expired

  private[repl] def set_inserted(b: Boolean): Unit = text_inserted = b
  private[repl] def set_timed_out(b: Boolean): Unit = budget_expired = b

  def add_output(message: String): Unit =
    if (message.nonEmpty) message_buffer.append(OutputMessage(message))

  def add_error(message: String): Unit =
    if (message.nonEmpty) message_buffer.append(ErrorMessage(message))

  /** A warning is not an error (REPL-25, D9): it stays out of the error buffer and keeps
   *  its severity in `messages_json`. */
  def add_warning(message: String): Unit =
    if (message.nonEmpty) message_buffer.append(WarningMessage(message))

  /** The PIDE status of one of the call's own commands ("ok", "failed", "running",
   *  "unprocessed"), in source order (D9 with I-4 (d)). */
  def add_status(status: String): Unit = status_buffer.append(status)

  def clear(): Unit = {
    message_buffer.clear()
    status_buffer.clear()
  }

  /** The call's errors and warnings, each with its severity, in order: a JSON list of
   *  {"sev": "error" | "warning", "text": ...}, the shape the report paths use. */
  def messages_json(): String =
    JSON.Format(message_buffer.toList.collect {
      case ErrorMessage(msg)   => JSON.Object("sev" -> "error", "text" -> msg)
      case WarningMessage(msg) => JSON.Object("sev" -> "warning", "text" -> msg)
    })

  /** The call failed as Python judges a step (`success_checker.has_error_output`): an error
   *  message, or an own command whose PIDE status is "failed". `private[repl]`: read by
   *  `step` in the JVM, not over Py4J (the drift test skips it). */
  private[repl] def has_failure: Boolean =
    message_buffer.exists { case ErrorMessage(_) => true case _ => false } ||
      status_buffer.contains("failed")

  /** The own commands' statuses (`add_status`) as a JSON list of strings. */
  def statuses_json(): String = JSON.Format(status_buffer.toList)

  case class Outputs(output: String, error: String)

  def separated_output(): Outputs = {
    def strip_trailing_new_line(s: String) = s.stripSuffix("\n")
    val output = new mutable.StringBuilder()
    val error = new mutable.StringBuilder()
    message_buffer.foreach {
      case ErrorMessage(msg)   => error.append(msg).append("\n")
      case OutputMessage(msg)  => output.append(msg).append("\n")
      case WarningMessage(msg) => output.append(Output.warning_text(msg)).append("\n")
    }
    Outputs(strip_trailing_new_line(output.toString), strip_trailing_new_line(error.toString))
  }

  def total_output(): String = {
    val output_lines = message_buffer.map {
      case OutputMessage(msg)  => Output.writeln_text(msg)
      case ErrorMessage(msg)   => Output.error_message_text(msg)
      case WarningMessage(msg) => Output.warning_text(msg)
    }
    output_lines.mkString("\n")
  }
}

/**
 * Thread-safe wrapper around Repl_Result using ThreadLocal storage.
 *
 * RATIONALE (P0 fix): The previous implementation used a single shared
 * `var current_result` across the entire JVM.  When two Python sessions
 * called into the Scala gateway concurrently (via separate ThreadedBackend
 * worker threads), one session's `reset()` would wipe the result being
 * accumulated by another session, causing silent output corruption.
 *
 * By storing the current result in a ThreadLocal, each worker thread gets
 * its own isolated Repl_Result instance, which matches the 1-thread-per-
 * session model enforced by ThreadedBackend on the Python side.
 */
object Repl_Output {
  private val thread_local_result: ThreadLocal[Repl_Result] =
    new ThreadLocal[Repl_Result]()

  def result: Repl_Result = {
    val r = thread_local_result.get()
    if (r == null)
      throw new IllegalStateException("Result not initialised. Call build_result first.")
    r
  }

  def reset(): Unit =
    thread_local_result.set(new Repl_Result())

  def add_output(message: String): Unit = {
    val r = thread_local_result.get()
    if (r == null)
      throw new IllegalStateException("Result not initialised. Call build_result first.")
    r.add_output(message)
  }

  def add_error(message: String): Unit = {
    val r = thread_local_result.get()
    if (r == null)
      throw new IllegalStateException("Result not initialised. Call build_result first.")
    r.add_error(message)
  }

  def add_warning(message: String): Unit = result.add_warning(message)

  def add_status(status: String): Unit = result.add_status(status)

  def has_failure: Boolean = result.has_failure

  def set_in_node(b: Boolean): Unit = result.set_in_node(b)
  def set_inserted(b: Boolean): Unit = result.set_inserted(b)
  def set_timed_out(b: Boolean): Unit = result.set_timed_out(b)
}

/*  A prover's memory as Isabelle reports it (the memory round, design (B), sub-decision ④; ported
    from the ZhichengHui fork's Heap_Watch, 92c15b0, server/repl/src/main/scala/repl/backend_memory.scala).

    Heap and GC figures: every PIDE session starts a monitor process (ML_Statistics.Handler, a
    service of the distribution) that reads the prover's exported statistics every 0.5 s and posts
    them on `Session.runtime_statistics`. Heap_Watch keeps the latest post of each session. It needs
    no prover worker and no begun theory, so it reads while commands run and from the session's
    start.

    The pid: the posts carry none, and Isabelle sends it once, at protocol start, to its statistics
    handler only. So it is asked once, when the prover has started and loaded IPS's wrapper theory:
    a protocol handler of IPS (Isabelle's own pattern, Print_Operation.Handler) sends the protocol
    command IPS_Prover_Pid.ML defines and receives the pid the prover runs as (read from
    /proc/self; none on a host without /proc).
*/

package repl

import java.util.concurrent.{CompletableFuture, TimeUnit}

import isabelle._


object Heap_Watch {
  private val latest = new java.util.WeakHashMap[Session, (Long, Properties.T)]
  private val pids = new java.util.WeakHashMap[Session, String]

  /** The bound on the pid's answer at the prover's start (ISABELLE_REPL_MEM_TIMEOUT, 5 s). */
  val PID_BUDGET_MS: Long =
    Repl_Settings.get("ISABELLE_REPL_MEM_TIMEOUT").flatMap(_.toLongOption).getOrElse(5L) * 1000L

  /** The protocol command IPS_Prover_Pid.ML defines, and the function name of its answer. */
  val PID_COMMAND = "isabelle_pool_server.ml_pid"
  val PID_ANSWER = "isabelle_pool_server_ml_pid"

  /** The statistics keys handed to Python (bytes / counts), from Isabelle's ML_Statistics. */
  val KEYS: List[String] =
    List("size_heap", "size_heap_free_last_GC", "size_heap_free_last_full_GC",
      "full_GCs", "partial_GCs", "share_passes", "GC_percent")

  /** Subscribe to the session's runtime statistics (once, at session creation). */
  def attach(session: Session): Unit =
    session.runtime_statistics += Session.Consumer[Session.Runtime_Statistics]("ips_heap_watch") {
      stats => latest.synchronized { latest.put(session, (System.currentTimeMillis(), stats.props)) }
    }

  def get(session: Session): Option[(Long, Properties.T)] =
    latest.synchronized { Option(latest.get(session)).map(_.nn) }

  /** IPS's protocol handler for the pid answer: `init` sends the command (as Isabelle's own
   *  Print_Operation.Handler does); the answer completes `pid` ("" when the prover has no /proc). */
  class Pid_Handler extends Session.Protocol_Handler {
    val pid: CompletableFuture[String] = new CompletableFuture[String]

    override def init(session: Session): Unit = session.protocol_command(PID_COMMAND)

    private def answer(msg: Prover.Protocol_Output): Boolean = {
      pid.complete(Properties.get(msg.properties, "pid").getOrElse(""))
      true
    }

    override val functions: Session.Protocol_Functions = List(PID_ANSWER -> answer)
  }

  /** Ask the prover's pid once, after its wrapper theory loaded (IPS_Prover_Pid.ML defines the
   *  command), bounded by `budget_ms`; remembered for the session. "" when it gave none in time. */
  def ask_pid(session: Session, budget_ms: Long): String = {
    val handler = new Pid_Handler
    val got =
      try {
        session.init_protocol_handler(handler)
        handler.pid.get(budget_ms, TimeUnit.MILLISECONDS).nn
      }
      catch { case _: Exception => "" }
    if (got.nonEmpty) pids.synchronized { pids.put(session, got) }
    got
  }

  def pid(session: Session): String =
    pids.synchronized { Option(pids.get(session)).map(_.nn).getOrElse("") }
}


/** The memory surface of [[ReplBackend]]: reads in the JVM, no prover worker, callable from any
 *  thread (the Python side reads them off the session's worker, bounded). */
trait Backend_Memory { this: ReplBackend =>

  /** The latest runtime statistics of this session's prover, one `key=value` line each
   *  (Heap_Watch.KEYS) plus `age_ms` (how long ago the monitor posted them); "" when nothing was
   *  posted yet. After a reset it reads the new prover's stream. */
  def ml_heap(): String =
    Heap_Watch.get(repl_session.pide_session) match {
      case None => ""
      case Some((at, props)) =>
        val lines = Heap_Watch.KEYS.flatMap(k => Properties.get(props, k).map(v => k + "=" + v))
        (("age_ms=" + (System.currentTimeMillis() - at)) :: lines).mkString("\n")
    }

  /** The pid of this session's prover, asked once at its start ("" when unknown). */
  def ml_pid(): String = Heap_Watch.pid(repl_session.pide_session)
}

package repl

import isabelle._
import py4j.GatewayServer
import scala.jdk.CollectionConverters._

/** JVM entrypoint of the shared gateway: `Gateway_App.main` starts the Py4J
 *  GatewayServer (launched by repl_backend_gateway.py via `isabelle scala`),
 *  and [[ReplBackendGateway]] is the factory object Python calls to obtain
 *  [[ReplBackend]] instances — one per HTTP-server session, all in this ONE
 *  JVM. Shared infrastructure serving both MCP workflows. */
object ReplBackendGateway {
  /** Functional liveness probe for the "Timer already cancelled" wedge:
   *  schedule a no-op on the JVM-global Event_Timer.
   *  A wedged timer throws IllegalStateException at schedule time, so this
   *  answers false instead of 500ing — letting the Python side distinguish
   *  a wedged-but-alive JVM from a healthy one and trigger crash recovery. */
  def alive(): Boolean =
    fatal.isEmpty &&
    (try { Event_Timer.request(new Console_Logger(), isabelle.Time.now()) { () }; true }
     catch { case _: IllegalStateException => false })

  /* Fatal JVM errors.

     A thread that dies of an OutOfMemoryError leaves its session broken for good:
     when it is `Isabelle.Session.manager`, the session can neither work nor be
     stopped normally. Such sessions keep the heap full, so the JVM spends its CPU
     in GC and every new session start hangs, while the liveness probe would still
     answer true. Once a thread has died of an OutOfMemoryError (or a
     session start failed with one), `alive` answers false, and the Python side
     replaces the gateway (`_ensure_gateway` / the cleanup sweep). */

  @volatile private var fatal: Option[String] = None

  /** Why the gateway counts as dead ("" while it does not). */
  def fatal_error(): String = fatal.getOrElse("")

  private[repl] def note_fatal(where: String, exn: Throwable): Unit =
    if (fatal.isEmpty && fatal_on_oom) {
      fatal = Some(s"$where: ${exn.getClass.getName}: ${exn.getMessage}")
      Output.error_message(s"Gateway marked dead: ${fatal.get}")
    }

  /** ISABELLE_GATEWAY_FATAL_ON_OOM=false keeps a JVM that ran out of memory (diagnostics).
   *  The false words are those of the server's bool rule (pydantic's), which the server
   *  checks at its start. */
  private val fatal_on_oom: Boolean =
    !Repl_Settings.get("ISABELLE_GATEWAY_FATAL_ON_OOM").map(_.trim.nn.toLowerCase).exists(
      Set("0", "f", "false", "n", "no", "off"))

  /** Records a thread that died of an OutOfMemoryError; prints every uncaught
   *  exception as the JVM default handler does. */
  private[repl] val uncaught_handler: Thread.UncaughtExceptionHandler =
    new Thread.UncaughtExceptionHandler { def uncaughtException(thread: Thread | Null, exn: Throwable | Null): Unit = {
      exn.nn match {
        case _: OutOfMemoryError => note_fatal(s"thread \"${thread.nn.getName}\" died", exn.nn)
        case _ =>
      }
      System.err.nn.print(s"Exception in thread \"${thread.nn.getName}\" ")
      exn.nn.printStackTrace(System.err)
    } }

  /* Tagged backends and the reaper.

     The Python server tags every backend with its session id. The tag is
     registered BEFORE the backend starts its prover, so a backend whose creation
     the Python side gave up on (timeout, error) can still be found and stopped
     (close_backend), and the periodic reaper (reap_backends) stops every tagged
     backend that the Python registry no longer knows. Stopping = shutdown of the
     backend's Session_Manager: every Isabelle session of it is stopped, which
     terminates its prover process group. */

  private val registry_lock = new Object
  private var registry_seq = 0L
  private val registry = scala.collection.mutable.Map.empty[String, (Long, Session_Manager)]

  def get_repl_backend_tagged(tag: String, show_states: Boolean, enable_cache: Boolean,
      max_cache_size: Int, initial_thys: java.util.List[String], field: String,
      session_dirs: java.util.List[String]): ReplBackend = {
    val manager = new Session_Manager(show_states, enable_cache, max_cache_size)
    val previous = registry_lock.synchronized {
      registry_seq += 1
      registry.put(tag, (registry_seq, manager))
    }
    previous.foreach { case (_, m) => stop_manager_async(m) }
    try {
      new ReplBackend(show_states, enable_cache, max_cache_size, initial_thys.asScala.toList,
        Some(manager), field, session_dirs.asScala.toList)
    } catch {
      case exn: Throwable =>
        registry_lock.synchronized {
          if (registry.get(tag).exists(_._2 eq manager)) registry.remove(tag)
        }
        // In the background: the caller gets the creation error at once (not a
        // shutdown error, and not after waiting for a shutdown already running
        // from close_backend or the reaper).
        stop_manager_async(manager)
        throw exn
    }
  }

  private def stop_manager_async(manager: Session_Manager): Unit =
    Isabelle_Thread.fork(name = "reap_backend") {
      try manager.shutdown()
      catch {
        case e: Throwable => Output.error_message(s"Error reaping backend: ${Exn.message(e)}")
      }
    }

  /** Stop the backend tagged `tag` (also one still starting) in the background.
   *  False when no such backend is registered. */
  def close_backend(tag: String): Boolean =
    registry_lock.synchronized(registry.remove(tag)) match {
      case Some((_, manager)) => stop_manager_async(manager); true
      case None => false
    }

  /** The registration counter now: every backend registered so far has a number <= it. */
  def reap_fence(): Long = registry_lock.synchronized(registry_seq)

  /** Stop, in the background, every tagged backend registered at or before `fence`
   *  whose tag is not in `live`; forget backends that are already shut down.
   *  Returns the tags it stops. The caller takes `fence` BEFORE it reads its live
   *  set, so a backend registered after that read is never reaped by this call. */
  def reap_backends(live: java.util.List[String], fence: Long): java.util.List[String] = {
    val keep = live.asScala.toSet
    val reaped = registry_lock.synchronized {
      registry.filterInPlace { case (_, (_, m)) => !m.is_closed }
      val victims = registry.toList.collect {
        case (t, (seq, m)) if seq <= fence && !keep.contains(t) => (t, m)
      }
      victims.foreach { case (t, _) => registry.remove(t) }
      victims
    }
    reaped.foreach { case (_, m) => stop_manager_async(m) }
    reaped.map(_._1).asJava
  }

  /** A theory header read by Isabelle's `Thy_Header`, with the sessions its imports name in
   *  Isabelle's session graph, as JSON (Thy_Parsing.header_json): stateless, no session;
   *  serves POST /api/v1/parse_theory_header. */
  def read_theory_header(text: String): String = Thy_Parsing.header_json(text, with_sessions = true)

  /** Tags of the registered backends that are not shut down (diagnostics, tests). */
  def registered_backends(): java.util.List[String] =
    registry_lock.synchronized(registry.collect { case (t, (_, m)) if !m.is_closed => t }.toList).asJava
}

object Gateway_App {
  /** The per-start Py4J auth token and IPS's settings arrive as one
   *  JSON line on stdin (`Repl_Settings`), read before anything else:
   *  this process's environment holds only `HOME`, `PATH`, `USER` / `LOGNAME` and the
   *  gateway marker, so a prover it starts can expand no secret. The line is never
   *  printed: stdout goes to gateway-jvm.log. */
  def main(args: Array[String]): Unit = {
    val raw: String | Null = scala.io.StdIn.readLine()  // null when stdin is closed
    val line: String = if (raw == null) "" else raw.trim.nn
    try Repl_Settings.read(if (line.isEmpty) "{}" else line)
    catch {
      case ERROR(msg) =>
        Output.error_message(msg + ": refusing to start an unauthenticated gateway")
        sys.exit(2)
    }
    val token = Repl_Settings.token
    if (token.isEmpty) {
      Output.error_message("no token in the settings message on stdin: refusing to start an unauthenticated gateway")
      sys.exit(2)
    }
    Thread.setDefaultUncaughtExceptionHandler(ReplBackendGateway.uncaught_handler)
    // Port 0 and Py4J's default address (127.0.0.1); every connection must present the token.
    val gateway =
      new GatewayServer.GatewayServerBuilder()
        .entryPoint(ReplBackendGateway).nn
        .javaPort(0).nn
        .authToken(token).nn
        .build().nn
    gateway.start()
    val port = gateway.getListeningPort
    Output.writeln(port.toString, stdout = true)
  }
}

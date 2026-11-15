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
  /** Functional liveness probe for the "Timer already cancelled" wedge
   *  (docs/ISSUES.md Bug 9): schedule a no-op on the JVM-global Event_Timer.
   *  A wedged timer throws IllegalStateException at schedule time, so this
   *  answers false instead of 500ing — letting the Python side distinguish
   *  a wedged-but-alive JVM from a healthy one and trigger crash recovery. */
  def alive(): Boolean =
    try { Event_Timer.request(new Console_Logger(), isabelle.Time.now()) { () }; true }
    catch { case _: IllegalStateException => false }

  def get_repl_backend(show_states: Boolean): ReplBackend = new ReplBackend(show_states)
  def get_repl_backend_with_cache(show_states: Boolean, enable_cache: Boolean): ReplBackend = 
    new ReplBackend(show_states, enable_cache)
    
  def get_repl_backend_with_full_cache_config(show_states: Boolean, enable_cache: Boolean, max_cache_size: Int, field: String = "HOL"): ReplBackend = 
    new ReplBackend(show_states, enable_cache, max_cache_size, field = field)

  def get_repl_backend_with_memory_management(show_states: Boolean, enable_cache: Boolean, max_cache_size: Int, field: String = "HOL"): ReplBackend =
    new ReplBackend(show_states, enable_cache, max_cache_size, field = field)

  def get_repl_backend_with_initial_theories(show_states: Boolean, enable_cache: Boolean, max_cache_size: Int, initial_thys: java.util.List[String], field: String = "HOL", session_dirs: java.util.List[String] = java.util.List.of[String]().nn): ReplBackend =
    new ReplBackend(show_states, enable_cache, max_cache_size, initial_thys.asScala.toList, field = field, session_dirs = session_dirs.asScala.toList)

  private var shared_session_manager: Option[Session_Manager] = None

  def get_shared_session_manager(show_states: Boolean, enable_cache: Boolean, max_cache_size: Int): Session_Manager = {
    if (shared_session_manager.isEmpty) {
      shared_session_manager = Some(new Session_Manager(show_states, enable_cache, max_cache_size))
    }
    shared_session_manager.get
  }

  def get_repl_backend_with_shared_cache(show_states: Boolean, enable_cache: Boolean, max_cache_size: Int, initial_thys: java.util.List[String], field: String = "HOL"): ReplBackend = {
    val session_manager = get_shared_session_manager(show_states, enable_cache, max_cache_size)
    new ReplBackend(show_states, enable_cache, max_cache_size, initial_thys.asScala.toList, Some(session_manager), field)
  }
  
  def clear_shared_session_manager(): Unit = {
    shared_session_manager.foreach(_.shutdown())
    shared_session_manager = None
  }
}

object Gateway_App {
  /** Environment variable that carries the per-start Py4J auth token (REPL-28,
   *  decision D16). repl_backend_gateway.py generates the token and sets it in this
   *  process's environment only (same name there: GATEWAY_TOKEN_ENV). It is never
   *  printed: stdout goes to gateway-jvm.log. */
  val TOKEN_ENV = "IPS_GATEWAY_TOKEN"

  def main(args: Array[String]): Unit = {
    val raw = System.getenv(TOKEN_ENV)
    val token = if (raw == null) "" else raw
    if (token.isEmpty) {
      Output.error_message(TOKEN_ENV + " is missing or empty: refusing to start an unauthenticated gateway")
      sys.exit(2)
    }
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

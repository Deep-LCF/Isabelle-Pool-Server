package repl

import scala.language.unsafeNulls

import isabelle._

/** The start and stop of one headless Isabelle session, through Isabelle's own server
 *  commands called directly (`Server_Commands.Session_Start.command` and
 *  `Session_Stop.command`, Pure/Tools/server_commands.scala): no `isabelle server`, no
 *  socket, no `servers.db` row. `start_session`'s `dirs` adds session ROOT directories (like
 *  `isabelle build -d`), so a session can start on a user heap (heap-pool model). Used only
 *  by [[Session_Manager]], which keeps every session it started in its own map. */
object Prover_Sessions {
  /** The gateway's log: the JVM's stderr (logs/gateway-jvm.log), as Isabelle's console
   *  logger writes it. Every session's resources log to it. */
  val log: Logger = new Console_Logger()

  /** A progress that writes Isabelle's messages (the image check, "Starting session …") to
   *  the gateway's log; an interrupt of its thread stops it, as the server's progress does. */
  private def log_progress(): Progress =
    new Progress with Progress.Local_Interrupts {
      override def output(msgs: Progress.Output): Unit =
        for (msg <- msgs if do_output(msg)) log(msg.message.text, kind = msg.message.kind)
    }

  def start_session(options: List[String], field: String = "HOL", dirs: List[String] = Nil
  ): (UUID.T, Headless.Session) = {
    val result_cell = Synchronized[Option[(UUID.T, Headless.Session)]](None)
    val error_cell  = Synchronized[Option[Throwable]](None)

    Isabelle_Thread.fork(name = "session_start") {
      try {
        val args = Server_Commands.Session_Start.Args(
          // preferences = "": a session starts from Isabelle's defaults plus IPS's own
          // options, never from $ISABELLE_HOME_USER/etc/preferences, which may set
          // skip_proofs, quick_and_dirty or auto tools and so change a verdict.
          build = Server_Commands.Session_Build.Args(
            session = field, preferences = "", options = options, dirs = dirs)
        )
        val (_, entry) = Server_Commands.Session_Start.command(args, log, log_progress())
        result_cell.change(_ => Some(entry))
      } catch {
        case t: Throwable =>
          t match {
            case _: OutOfMemoryError => ReplBackendGateway.note_fatal("session start", t)
            case _ =>
          }
          error_cell.change(_ => Some(t))
          Output.error_message(s"Session_Start failed for session='$field' options=${options.mkString(",")}: ${Exn.message(t)}")
      }
    }.join()

    val (session_id, session) = error_cell.value match {
      case Some(t) => error(s"Session start failed for session='$field': ${Exn.message(t)}")
      case None    => result_cell.value.getOrElse(error("Session start failed (no result and no captured error)"))
    }
    Output.writeln(s"Started session ${session_id}.")
    (session_id, session)
  }

  /** The session's stop failed and the forced teardown left something behind. The
   *  caller forgets the session (a retry cannot reach it) and reports it as not stopped. */
  final class Teardown_Incomplete(msg: String) extends RuntimeException(msg)

  /** Stop `session`. Returns normally when it is stopped, also when its stop failed and the
   *  forced teardown finished it; raises [[Teardown_Incomplete]] when that teardown left
   *  something behind. */
  def stop_session(session_id: UUID.T, session: Headless.Session): Unit = {
    val (session_stop_json, _) =
      try Server_Commands.Session_Stop.command(session)
      catch {
        case exn: Throwable if session.phase.isInstanceOf[isabelle.Session.Terminated] =>
          // stop() completed; Session_Stop only reports a nonzero prover return
          // code (e.g. a killed prover) as Server.Error. The prover exited before
          // the Stop, so the timer delays are still armed and hold the session.
          for (problem <- Session_Teardown.cancel_delays(session))
            Output.warning(s"Session ${session_id}: $problem")
          Output.writeln(s"Stopped session ${session_id}: ${Exn.message(exn)}")
          return
        case exn: Throwable =>
          // Session.stop() gave up half way (its manager thread is dead, e.g. after
          // an OutOfMemoryError). A retry cannot help: stop() now waits for ever on
          // the Shutdown phase. Finish the teardown here, so that no thread of the
          // session keeps its state alive.
          val problems = Session_Teardown.force(session)
          if (problems.isEmpty) {
            Output.error_message(s"Session ${session_id}: stop failed (${Exn.message(exn)}); " +
              "forced teardown done")
            return
          }
          else throw new Teardown_Incomplete(s"Session ${session_id}: stop failed " +
            s"(${Exn.message(exn)}); forced teardown incomplete: " + problems.mkString("; "))
      }

    val return_code = session_stop_json.getOrElse(
      "return_code",
      error("Unable to retrieve session stop return code.")
    )
    Output.writeln(s"Stopped session ${session_id} with return code $return_code.")
  }
}

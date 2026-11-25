package repl

import isabelle._

/** IPS's own settings for the gateway JVM (REPL-34, owner's choice V1, 2026-11-16).
 *
 *  The server starts every `isabelle` process with `HOME`, `PATH` and `USER` / `LOGNAME`
 *  only, so a prover cannot expand a secret through `$VAR` in a path. The Py4J token and
 *  the server's `ISABELLE_*` variables reach this JVM instead as ONE JSON line on stdin,
 *  `{"token": …, "settings": {…}}`, read by `Gateway_App.main` before anything else. They
 *  never become an environment variable and are never logged.
 *
 *  Only the names declared in `NAMES` are kept; the message carries every `ISABELLE_*`
 *  variable (the server's naming convention, not a list) and the rest is ignored. Reading
 *  a name that is not declared is a programming error. */
object Repl_Settings {
  val NAMES: Set[String] = Set(
    "ISABELLE_GATEWAY_FATAL_ON_OOM",
    "ISABELLE_PARALLEL_PROOFS",
    "ISABELLE_SESSION_THREADS",
    "ISABELLE_SERVER_START_RETRIES",
    "ISABELLE_REPL_SETTLE_TIMEOUT",
    "ISABELLE_REPL_SUBGOALS_TIMEOUT",
    "ISABELLE_REPL_LOCAL_FACTS_TIMEOUT",
    "ISABELLE_REPL_GLOBAL_FACTS_TIMEOUT_MINUTES",
    "ISABELLE_REPL_MEM_TIMEOUT",
    "ISABELLE_REPL_SHUTDOWN_WAIT",
    "ISABELLE_REPL_TEARDOWN_STEP_WAIT")

  @volatile private var values: Map[String, String] = Map.empty
  @volatile private var _token: String = ""

  /** The Py4J auth token of this start ("" before `read`). */
  def token: String = _token

  /** A declared setting, if the server's environment had it. */
  def get(name: String): Option[String] = {
    require(NAMES(name), "undeclared setting " + name)
    values.get(name)
  }

  /** Read the stdin message. Raises `ERROR` on a malformed one; an absent token is left
   *  empty for the caller to refuse. */
  def read(line: String): Unit = {
    val json =
      try JSON.parse(line)
      catch { case ERROR(msg) => error("malformed settings message on stdin: " + msg) }
    json match {
      case JSON.Object(obj) =>
        _token = obj.get("token") match { case Some(s: String) => s case _ => "" }
        val settings: JSON.Object.T =
          obj.get("settings") match { case Some(JSON.Object(m)) => m case _ => JSON.Object.empty }
        values =
          (for ((name, value) <- settings.iterator if NAMES(name))
            yield name -> (value match { case s: String => s case v => v.toString })).toMap
      case _ => error("malformed settings message on stdin: not a JSON object")
    }
  }
}

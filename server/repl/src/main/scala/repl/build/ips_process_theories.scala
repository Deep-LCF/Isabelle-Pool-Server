/*  Isabelle Pool Server: `isabelle ips_process_theories`, Isabelle's `process_theories` with
    fixed arguments and without the user's preferences file.

    Big-step's build. Isabelle's `Process_Theories.process_theories`
    (Pure/Tools/process_theories.scala) builds the theories of a directory as its private
    `Draft` session on a logic image, in a folder of its own that it deletes afterwards, with
    the session's build database. The exit code is the build's (`Build.Results.rc`). */

package repl

import isabelle._


object Ips_Process_Theories {
  /** The tool name; the Python caller uses the same string (server/app/core/config.py,
   *  `Heap.PROCESS_THEORIES_TOOL`). */
  val TOOL_NAME = "ips_process_theories"

  val isabelle_tool = Isabelle_Tool(TOOL_NAME,
    "process theories in Isabelle's private Draft session, ignoring the user's preferences " +
      "file (Isabelle Pool Server)",
    Scala_Project.here,
    { args =>
      var logic = ""
      var dir = ""

      val getopts = Getopts("""
Usage: isabelle """ + TOOL_NAME + """ -l LOGIC -D DIR THEORIES ...

  Options are:
    -D DIR       session directory, which holds the theory files
    -l NAME      logic session name

  Process THEORIES as Isabelle's private Draft session on LOGIC, as
  "isabelle process_theories -l LOGIC -D DIR THEORIES" does, but without the
  user's preferences file. The exit code is the build's.
""",
        "D:" -> (arg => dir = arg),
        "l:" -> (arg => logic = arg))

      val theories = getopts(args)
      if (logic.isEmpty || dir.isEmpty || theories.isEmpty) getopts.usage()

      val results =
        Process_Theories.process_theories(Options.init(prefs = ""), logic,
          directory = Some(Path.explode(dir)), theories = theories,
          progress = new Console_Progress())

      sys.exit(results.rc)
    })
}

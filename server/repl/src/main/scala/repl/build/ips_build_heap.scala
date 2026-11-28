/*  Isabelle Pool Server: `isabelle ips_build_heap`, Isabelle's `build -b` of one session with
    fixed arguments and without the user's preferences file.

    The heap pool's build: Isabelle's `Build.build` (Pure/Build/build.scala) of one session of
    a directory, with its heap image stored. With -n it builds nothing and only checks that the
    session is current: Isabelle compares its sources' digests and its ancestors' heaps with
    its build database. The options are those of Isabelle's `build` tool
    (`ISABELLE_BUILD_OPTIONS` included) but for the preferences file; the exit code is the
    build's (`Build.Results.rc`). */

package repl

import isabelle._


object Ips_Build_Heap {
  /** The tool name; the Python caller uses the same string (server/app/core/config.py,
   *  `Heap.BUILD_TOOL`). */
  val TOOL_NAME = "ips_build_heap"

  val isabelle_tool = Isabelle_Tool(TOOL_NAME,
    "build the heap image of one session, ignoring the user's preferences file " +
      "(Isabelle Pool Server)",
    Scala_Project.here,
    { args =>
      var dir: Option[Path] = None
      var no_build = false

      val getopts = Getopts("""
Usage: isabelle """ + TOOL_NAME + """ [-n] -d DIR SESSION

  Options are:
    -d DIR       session directory, which holds the session's ROOT
    -n           no build -- only check that the session is current

  Build the heap image of SESSION, as "isabelle build -b -d DIR SESSION"
  does, but without the user's preferences file. The exit code is the build's.
""",
        "d:" -> (arg => dir = Some(Path.explode(arg))),
        "n" -> (_ => no_build = true))

      val session =
        getopts(args) match {
          case List(name) if dir.isDefined => name
          case _ => getopts.usage()
        }

      val options = Options.init(prefs = "", update = Options.Spec.ISABELLE_BUILD_OPTIONS)
      val progress =
        new Console_Progress(threshold = Build.progress_threshold(options),
          detailed = Build.progress_detailed(options))

      val results =
        Build.build(options, selection = Sessions.Selection.session(session),
          progress = progress, build_heap = true, dirs = dir.toList, no_build = no_build)

      sys.exit(results.rc)
    })
}

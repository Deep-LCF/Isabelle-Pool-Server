/*  Isabelle Pool Server: `isabelle ips_global_theories`, the theory names Isabelle resolves to
    a global theory (round 3 review IR-20; SRV-27).

    A big-step `theory_name` such as `Main`, `Complex_Main` or `Pure` names the library's
    global theory, not the submitted file: the build session's `theories "Main"` resolves to
    HOL's `Main`, the file is never read, and the build answers success (live, both modes).
    The server reads this table once, from Isabelle's own `Sessions.Structure.global_theories`
    (Pure/Build/sessions.scala), and refuses those names; there is no list of ours to keep. */

package repl

import isabelle._


object Ips_Global_Theories {
  /** The tool name; the Python caller uses the same string (server/app/core/config.py,
   *  `Heap.GLOBAL_THEORIES_TOOL`). */
  val TOOL_NAME = "ips_global_theories"

  /** Every theory base name Isabelle resolves to a global theory, sorted. The sessions are
   *  those of the installation and its registered components, as `isabelle build` sees them
   *  without `-d`; the user's preferences file is ignored, as in `ips_build`. */
  def names(): List[String] =
    Sessions.load_structure(Options.init(prefs = "")).global_theories.keys.toList.sorted

  val isabelle_tool = Isabelle_Tool(TOOL_NAME,
    "print the theory names that resolve to a global theory (Isabelle Pool Server)",
    Scala_Project.here,
    { args =>
      val getopts = Getopts("""
Usage: isabelle """ + TOOL_NAME + """

  Print the theory names Isabelle resolves to a global theory (e.g. Main), one per line.
""")
      val more_args = getopts(args)
      if (more_args.nonEmpty) getopts.usage()
      Output.writeln(cat_lines(names()), stdout = true)
    })
}

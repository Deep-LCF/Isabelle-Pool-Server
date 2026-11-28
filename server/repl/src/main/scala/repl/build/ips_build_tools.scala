/*  Isabelle Pool Server: the component's Isabelle tools, registered through `services` in
    etc/build.props, as src/Tools/Demo does. */

package repl

import isabelle._


class Ips_Build_Tools extends Isabelle_Scala_Tools(
  Ips_Process_Theories.isabelle_tool, Ips_Build_Heap.isabelle_tool, Ips_Build.isabelle_tool,
  Ips_Global_Theories.isabelle_tool)

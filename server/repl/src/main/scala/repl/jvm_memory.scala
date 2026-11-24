/*  The gateway JVM's own memory (the replacement round, M5; owner, 2026-11-24: "b").

    Its measured share for the memory facts (the JDK's MemoryMXBean: heap used and committed,
    non-heap committed), and a release under pressure: a full GC (System.gc(), with ZGC a
    synchronous major collection), after which the uncommit delay IPS sets at the gateway's
    launch (ZUncommitDelay) returns the freed pages to the OS. JDK management only: no Isabelle
    patch, the same on any OS the bundled JDK runs on.
*/

package repl

import java.lang.management.ManagementFactory


object Jvm_Memory {
  /** The JVM's memory now, in bytes: `heap_used_bytes`, `heap_committed_bytes`,
   *  `heap_max_bytes`, `nonheap_committed_bytes`. */
  def facts(): java.util.Map[String, java.lang.Long] = {
    val bean = ManagementFactory.getMemoryMXBean.nn
    val heap = bean.getHeapMemoryUsage.nn
    val nonheap = bean.getNonHeapMemoryUsage.nn
    val out = new java.util.LinkedHashMap[String, java.lang.Long]()
    out.put("heap_used_bytes", java.lang.Long.valueOf(heap.getUsed))
    out.put("heap_committed_bytes", java.lang.Long.valueOf(heap.getCommitted))
    out.put("heap_max_bytes", java.lang.Long.valueOf(heap.getMax))
    out.put("nonheap_committed_bytes", java.lang.Long.valueOf(nonheap.getCommitted))
    out
  }

  /** A full GC, then the facts: the free heap becomes free pages, which the JVM uncommits after
   *  its uncommit delay. */
  def release(): java.util.Map[String, java.lang.Long] = {
    System.gc()
    facts()
  }
}

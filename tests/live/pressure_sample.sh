#!/bin/bash
# One sample of the container's memory, run inside it by tests/live/pressure.sh: time,
# memory.current MB, the cgroup's oom_kill count, the gateway JVM's RSS MB, each prover's RSS MB.
cur=$(( $(cat /sys/fs/cgroup/memory.current) / 1048576 ))
kills=$(grep '^oom_kill ' /sys/fs/cgroup/memory.events | cut -d' ' -f2)
jvm=""
for p in $(pgrep -f 'java.*repl_backend_gateway'); do
  r=$(grep VmRSS /proc/$p/status 2>/dev/null | awk '{print int($2/1024)}'); [ -n "$r" ] && [ "$r" -gt 100 ] && jvm="$r"
done
polys=$(for p in $(pgrep -x poly); do grep VmRSS /proc/$p/status 2>/dev/null | awk '{printf "%d,", $2/1024}'; done)
echo "$(date -u +%H:%M:%S) cur=${cur} oom_kill=${kills} jvm=${jvm} polys=${polys}"

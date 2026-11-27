#!/bin/bash
# The pressure test's driver (tests/live/test_memory_pressure_live.py; docs/MEMORY.md §4, §13): the
# local container `isabelle-pool-server` recreated at a lowered memory limit, the opt-in test run
# against its main server, then the normal container restored. Light: one server, HOL only, no
# build, under 12 GB in all. Run it on an idle container only, from anywhere:
#
#   tests/live/pressure.sh [limit, default 5120m] [gateway JVM max heap, default 1g; "none"
#                          leaves the launcher's 4g] [admission threshold %, default 70]
#
# It writes its records to logs/memory_pressure/ (git-ignored): pressure_setup.txt,
# pressure_run.txt, pressure_mem.txt (a sample every 2 s) and memory_pressure.json (the test's
# readings).
#
# The threshold: at 85 % of 5 GB the room above the threshold (768 MB) is less than one HOL
# session's start (its prover ~650 MB, the gateway JVM ~+360 MB), so a create admitted just under
# 85 % takes the container to its limit and the kernel, not the test, decides. At 70 % the room
# is ~1.5 GB; the server's rules are the same at any threshold. The gateway JVM's heap: Isabelle's
# launcher starts it with -Xmx4g, which alone fills a 4-5 GB container during session starts; its
# size is the owner's decision (docs/MEMORY.md §13), so the product is not changed: for this test
# only, a marked line in the container's Isabelle user settings caps it.
#
# Every exit restores the normal container and removes that line (a trap on EXIT, INT and TERM):
# the settings live in a named volume that outlives the container, so a line left behind would cap
# every later gateway at 1 GB without notice.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
OUT="$REPO/logs/memory_pressure"
LIMIT="${1:-5120m}"
JVM_MAX="${2:-1g}"
THRESHOLD="${3:-70}"
MARK="# memory pressure test (tests/live/pressure.sh): gateway JVM heap capped for this test only"
SETTINGS=/root/.isabelle/Isabelle2026/etc/settings
mkdir -p "$OUT"
LOG="$OUT/pressure_setup.txt"
: > "$LOG"
SAMPLER=""
RESTORED=0

unset_jvm_cap() {
  docker exec isabelle-pool-server bash -lc "grep -q 'memory pressure test (tests/live' $SETTINGS && sed -i '/^# memory pressure test (tests\/live\/pressure.sh)/,+1d' $SETTINGS && sed -i '\${/^\$/d}' $SETTINGS; true" >> "$LOG" 2>&1
}
wait_ready() {
  for _ in $(seq 1 120); do
    if docker exec isabelle-pool-server curl -sf localhost:8000/readyz >/dev/null 2>&1; then return 0; fi
    sleep 5
  done
  return 1
}
deps() {
  docker exec isabelle-pool-server pip install -q pytest >> "$LOG" 2>&1
}
restore_normal() {
  [ "$RESTORED" = 1 ] && return 0
  RESTORED=1
  if [ -n "$SAMPLER" ]; then kill "$SAMPLER" 2>/dev/null; SAMPLER=""; fi
  unset_jvm_cap
  echo "settings after: $(docker exec isabelle-pool-server bash -lc "grep -c 'memory pressure test' $SETTINGS")" >> "$LOG"
  (cd "$REPO" && docker compose up -d --force-recreate isabelle-pool-server) >> "$LOG" 2>&1
  if wait_ready; then
    deps
    echo "normal restored $(date -u +%H:%M:%S): $(docker exec isabelle-pool-server cat /sys/fs/cgroup/memory.max) $(docker exec isabelle-pool-server curl -s localhost:8000/ | head -c 300)" >> "$LOG"
  else
    echo "normal server not ready after the restore: check the container" >> "$LOG"
  fi
}
trap 'restore_normal' EXIT
trap 'echo "interrupted: restoring" >> "$LOG"; exit 4' INT TERM

cd "$REPO" || exit 1
# the override: the committed one at the defaults, else one written for these arguments
OVERRIDE="$HERE/compose_pressure.yml"
if [ "$LIMIT" != "5120m" ] || [ "$THRESHOLD" != "70" ]; then
  OVERRIDE="$OUT/compose_pressure.yml"
  cat > "$OVERRIDE" <<EOF
services:
  isabelle-pool-server:
    mem_limit: $LIMIT
    memswap_limit: $LIMIT
    environment:
      ISABELLE_MEMORY_PRESSURE_THRESHOLD: "$THRESHOLD"
      ISABELLE_MEMORY_WARNING_THRESHOLD: "$(( THRESHOLD - 15 ))"
EOF
fi
if [ "$JVM_MAX" != "none" ]; then
  unset_jvm_cap
  docker exec isabelle-pool-server bash -lc "printf '\n%s\nISABELLE_SCALAC_OPTIONS=\"\$ISABELLE_SCALAC_OPTIONS -J-Xmx$JVM_MAX\"\n' '$MARK' >> $SETTINGS" >> "$LOG" 2>&1
  echo "gateway JVM cap: $(docker exec isabelle-pool-server bash -lc "tail -2 $SETTINGS")" >> "$LOG"
fi
docker compose -f docker-compose.yml -f "$OVERRIDE" up -d --force-recreate isabelle-pool-server >> "$LOG" 2>&1
wait_ready || { echo "pressure server not ready: restoring" >> "$LOG"; exit 2; }
deps
echo "gateway JVM: $(docker exec isabelle-pool-server bash -lc 'for p in $(pgrep -f "java.*repl_backend_gateway"); do tr "\0" " " < /proc/$p/cmdline | grep -oE "Xmx[0-9a-z]+" | tr "\n" " "; done')" >> "$LOG"
echo "pressure ready $(date -u +%H:%M:%S) limit $LIMIT: $(docker exec isabelle-pool-server cat /sys/fs/cgroup/memory.max) $(docker exec isabelle-pool-server curl -s localhost:8000/ | head -c 500)" >> "$LOG"
( for _ in $(seq 1 1800); do docker exec isabelle-pool-server bash /app/tests/live/pressure_sample.sh; sleep 2; done ) > "$OUT/pressure_mem.txt" 2>&1 &
SAMPLER=$!
start=$(date +%s)
docker exec isabelle-pool-server bash -lc 'cd /app && ISABELLE_LIVE_TESTS=1 ISABELLE_LIVE_PRESSURE=1 ISABELLE_PRESSURE_OUT=/app/logs/memory_pressure/memory_pressure.json timeout 3000 python -m pytest tests/live/test_memory_pressure_live.py -q -s -p no:cacheprovider -rfE' > "$OUT/pressure_run.txt" 2>&1
rc=$?
echo "exit $rc wall $(( $(date +%s) - start )) s" >> "$OUT/pressure_run.txt"
echo "left after: sessions $(docker exec isabelle-pool-server curl -s localhost:8000/ | head -c 200) polys $(docker exec isabelle-pool-server bash -lc 'pgrep -c -x poly')" >> "$LOG"
exit "$rc"

#!/bin/bash
# Runs the fill check's offline harness in the local container on its existing HOL heap (no
# session build, nothing heavy) and prints its "CASE" lines. It copies REPL.ML, IPS_Strict.ML
# and the harness into a fresh /tmp directory inside the container; /app is never touched.
#   tests/ml_harness/run_in_container.sh            # print the answers
#   tests/ml_harness/run_in_container.sh --record   # also write tests/fixtures/fill_check_walk.txt
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
C="${ISABELLE_CONTAINER:-isabelle-pool-server}"
D="/tmp/fill_check_harness_$$"
docker exec "$C" mkdir -p "$D"
for f in server/repl/src/ml/REPL.ML server/repl/src/ml/IPS_Strict.ML \
         tests/ml_harness/fill_check_harness.ML tests/ml_harness/Fill_Check_Harness.thy; do
  docker cp "$ROOT/$f" "$C:$D/$(basename "$f")"
done
OUT="$(docker exec "$C" bash -lc "cd $D && /opt/isabelle/bin/isabelle process_theories -O -l HOL \
  -o quick_and_dirty -D $D Fill_Check_Harness 2>&1" | grep -E '^CASE ' || true)"
docker exec "$C" rm -rf "$D"
echo "$OUT"
if [ "${1:-}" = "--record" ]; then
  SHA="$(shasum -a 256 "$ROOT/server/repl/src/ml/REPL.ML" | cut -d' ' -f1)"
  { echo "# REPL.ML sha256 $SHA"; echo "$OUT"; } > "$ROOT/tests/fixtures/fill_check_walk.txt"
fi

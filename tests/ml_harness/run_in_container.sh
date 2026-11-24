#!/bin/bash
# Runs the sorry check's offline harnesses in the local container on its existing HOL heap (no
# session build, nothing heavy) and prints their "CASE" lines. It copies REPL.ML, IPS_Strict.ML
# and the harness files into a fresh /tmp directory inside the container; /app is never touched.
#   tests/ml_harness/run_in_container.sh            # print the answers
#   tests/ml_harness/run_in_container.sh --record   # also write the records under tests/fixtures/
# Sorry_Check_Harness (design A) runs as a session does, without quick_and_dirty (its cases run in
# the interactive mode, where `sorry` is allowed); it writes tests/fixtures/sorry_check_record.txt.
# Fill_Check_Harness (the fifth round's check, until its removal) runs with quick_and_dirty; it
# writes tests/fixtures/fill_check_walk.txt.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
C="${ISABELLE_CONTAINER:-isabelle-pool-server}"
SHA="$(shasum -a 256 "$ROOT/server/repl/src/ml/REPL.ML" | cut -d' ' -f1)"

run() {  # run <theory> <record> <process_theories options> <harness files...>
  local thy="$1" rec="$2" opts="$3"; shift 3
  local D="/tmp/sorry_check_harness_$$_$thy"
  docker exec "$C" mkdir -p "$D"
  for f in server/repl/src/ml/REPL.ML server/repl/src/ml/IPS_Strict.ML "$@"; do
    docker cp "$ROOT/$f" "$C:$D/$(basename "$f")"
  done
  local OUT
  OUT="$(docker exec "$C" bash -lc "cd $D && /opt/isabelle/bin/isabelle process_theories -O -l HOL \
    $opts -D $D $thy 2>&1" | grep -E '^CASE ' || true)"
  docker exec "$C" rm -rf "$D"
  echo "$OUT"
  if [ "$RECORD" = "1" ]; then
    { echo "# REPL.ML sha256 $SHA"; echo "$OUT"; } > "$ROOT/tests/fixtures/$rec"
  fi
}

RECORD=0
if [ "${1:-}" = "--record" ]; then RECORD=1; fi
run Sorry_Check_Harness sorry_check_record.txt "" \
  tests/ml_harness/sorry_check_cases.ML tests/ml_harness/sorry_check_rows.ML \
  tests/ml_harness/sorry_check_lemmas.ML tests/ml_harness/sorry_check_interactive.ML \
  tests/ml_harness/Sorry_Check_Harness.thy
run Fill_Check_Harness fill_check_walk.txt "-o quick_and_dirty" \
  tests/ml_harness/fill_check_harness.ML tests/ml_harness/Fill_Check_Harness.thy
if [ "$RECORD" = "1" ]; then
  # the real answers of the rows in the server's mode, as the JSON Scala makes of them
  # (Document_Utils.fill_check_at_command_json; tests/test_sorry_check_record.py checks the copy)
  python3 - "$ROOT" <<'EOF'
import json, re, sys
from pathlib import Path
root = Path(sys.argv[1])
out = {}
for line in (root / "tests/fixtures/sorry_check_record.txt").read_text().splitlines():
    m = re.match(r"^CASE row (.*) \[parallel, check in a worker\] => (.*)$", line)
    if m:
        parts = m.group(2).split(" | ")
        values = lambda key: [p[len(key) + 1:] for p in parts if p.startswith(key + "=")]
        out[m.group(1)] = {"checked": values("checked") == ["1"],
                           "skip_proof": values("skip_proof") == ["1"],
                           "oracles": values("oracle"), "rests_on": values("rests_on"),
                           "error": (values("error") or [None])[0]}
(root / "tests/fixtures/row_check_answers.json").write_text(
    json.dumps(dict(sorted(out.items())), indent=1) + "\n")
EOF
fi

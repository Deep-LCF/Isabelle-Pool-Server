#!/bin/bash
# Runs the sorry check's offline harness (design A) in the local container on its existing HOL
# heap (no session build, nothing heavy) and prints its "CASE" lines. Its base theory is the
# default theory, made from server/repl/thys/init.thy as the server makes it, with the ML files
# init.thy loads at their places (thys/ beside src/ml/; tests/ml_harness/ml_template.py); the
# harness theory, beside it in thys/ (the session directory: Isabelle refuses a theory imported
# from another folder of an ad hoc session), imports it and loads only the case files. All of it
# goes into a fresh /tmp directory inside the container; /app is never touched. The harness runs
# as a session does, without quick_and_dirty: its cases run in the interactive mode, where `sorry`
# is allowed (method.ML:155-158).
#   tests/ml_harness/run_in_container.sh            # print the answers
#   tests/ml_harness/run_in_container.sh --record   # also write tests/fixtures/sorry_check_record.txt
#                                                   # and tests/fixtures/row_check_answers.json
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
C="${ISABELLE_CONTAINER:-isabelle-pool-server}"
D="/tmp/sorry_check_harness_$$"
STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE:?}"' EXIT
python3 "$ROOT/tests/ml_harness/ml_template.py" stage "$STAGE" > /dev/null
cp "$ROOT"/tests/ml_harness/*.ML "$ROOT/tests/ml_harness/Sorry_Check_Harness.thy" "$STAGE/thys/"
docker exec "$C" mkdir -p "$D"
docker cp "$STAGE/." "$C:$D"
OUT="$(docker exec "$C" bash -lc "cd $D/thys && /opt/isabelle/bin/isabelle process_theories -O -l HOL \
  -D $D/thys Sorry_Check_Harness 2>&1" | grep -E '^CASE ' || true)"
docker exec "$C" rm -rf "$D"
echo "$OUT"
if [ "${1:-}" = "--record" ]; then
  PIN="$(python3 "$ROOT/tests/ml_harness/ml_template.py" pin)"  # the base theory, every ML file
  { echo "$PIN"; echo "$OUT"; } > "$ROOT/tests/fixtures/sorry_check_record.txt"
  # the real answers of the rows in the server's mode, as the JSON Scala makes of them
  # (Document_Utils.fill_check_at_command_json; tests/sorry_check/test_sorry_check_record.py checks the copy)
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

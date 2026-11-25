"""Second fix round F7: the safety net on a real Isabelle2026 prover, light (the main server, one
HOL session at a time, no build, no solver).

- L9: a line on the prover's stderr reaches the session's ``syslog_messages`` listener in
  Isabelle2026 (``session.scala`` posts every stderr output there; Poly/ML writes its
  out-of-store lines to that stderr, ``processes.cpp`` 1028, 1052 of polyml-5.9.2-6). ML in the
  text writes the line, as the reviewer showed it can (NET3-9), and the step fails after it: the
  step answers as a memory error of its own prover (only this call; no suspension exists), and
  the safety net records the line with its own time.

(Its L1 test, the idle GC, went with the GC pass: the memory round, sub-decision ②.)
"""

from __future__ import annotations

import time
from typing import Any, Dict, List

import pytest

from .support import Api

pytestmark = pytest.mark.permissive  # ML in the text

WAIT = ("let val t0 = Time.now () fun loop () = if Time.< (Time.- (Time.now (), t0), "
        "Time.fromMilliseconds 500) then loop () else () in loop () end")
FORGE = ("ML ‹(TextIO.output (TextIO.stdErr, \"Run out of store - interrupting threads\\n\"); "
         f"TextIO.flushOut TextIO.stdErr; {WAIT}; error \"a step that fails after the line\")›")


def _memory(api: Api) -> Dict[str, Any]:
    r = api.http.get("/api/v1/memory")
    assert r.status_code == 200, r.text[:300]
    return r.json()


def _actions(body: Dict[str, Any], kind: str, sid: str) -> List[Dict[str, Any]]:
    return [a for a in body["safety_net"]["actions"]
            if a["kind"] == kind and a.get("session_id") == sid]


def test_f7_a_line_on_the_provers_stderr_reaches_the_listener(api: Api) -> None:
    if _memory(api).get("state") == "critical":
        pytest.skip("at the critical tier the memory_scope would read container")
    with api.session(label="live-store-line") as s:
        s.enter("StoreLine")
        t0 = time.time()
        r = s.post("commands", {"command": FORGE, "timeout": 60}, timeout=180)
        body = r.json()
        assert r.status_code == 503 and body["error"] == "memory_pressure", body
        assert body["memory_scope"] == "prover_cap" and body["state"] == "rolled_back", body
        assert "Run out of store" in body["detail"] and "suspension" not in body, body
        lines = _actions(_memory(api), "out_of_store", s.sid)
        assert lines and lines[0]["line"].startswith("Run out of store"), lines
        assert lines[0]["line_at"] is not None and lines[0]["line_at"] >= t0 - 1, lines
        assert s.command("lemma \"True\" by simp")["success"]  # the session goes on

"""A fill load's memory error, read where it happens (fifth fix round C4: FILLEND6-3, FILLEND6-4,
FILLEND6-6; the reviewer's scratch tests ``r6audit_FILLEND/test_r6_fillend.py`` T5, T8, T11).

- FILLEND6-3: in the strict mode a reload (the split pass's, the final check's) read its own
  strict check before its memory error, so a load that ran out of memory was refused as "the
  strict check could not run": Poly/ML's line was never read, and at the critical tier no
  server-wide part ran. ``fill_stages.reload_call`` now reads the load's memory error first.
- FILLEND6-4: a prover that ran out of store and died during the final check's re-checks read
  ``session_lost``. The re-checks went with design A of the replacement round (owner,
  2026-11-24); what the final load reads after its load runs inside the hooks with the load's
  watch (``tests/test_round2_fixes6_a2.py``).
- FILLEND6-6: the fill POST's load reads Poly/ML's line from its own start (``since``); no test
  said so (mutant B1-m10, ``since=None``, survived).
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, List

from fastapi.testclient import TestClient

from server.app.dependencies import get_session_manager
from server.app.main import app
from server.app.services import memory_suspension
from server.app.strict import strict_steps
from tests import test_fill_routes as tfr
from tests import test_isolation_round as tir
from tests.test_round2_fixes3_a4 import _CriticalMgr
from tests.test_round2_fixes4_b1 import SCMDS, STEXT, _OomReload

TERMINAL = ("done", "cancelled", "error")
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}
STORE = "Run out of store - interrupting threads"


async def _until(pred: Any, limit: float = 10.0) -> None:
    t0 = time.monotonic()
    while not pred():
        if time.monotonic() - t0 > limit:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


# --- FILLEND6-3: the strict mode reads the reload's memory error before its strict check ----------


def _strict_split_reload(monkeypatch: Any) -> Any:
    """Strict mode. The split reload fails with Poly/ML's line on stderr; the strict check of that
    load could not run (its walk raises on the starved prover)."""
    monkeypatch.setattr(strict_steps, "strict", lambda: True)
    walked: List[bool] = []

    def after(*_a: Any, **_k: Any) -> Any:
        walked.append(True)
        raise RuntimeError("Interrupt")

    monkeypatch.setattr(strict_steps, "after", after)
    monkeypatch.setattr(strict_steps, "_reset_document", lambda s: None)
    sess = _OomReload({}, probes={0: tir.CONJ}, hammer=lambda *_a: NONE)

    async def go() -> Any:
        mgr = _CriticalMgr()
        job = tir._start(mgr, sess, STEXT, SCMDS, split=True)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        await asyncio.sleep(0.05)
        return mgr, job

    mgr, job = asyncio.run(go())
    return sess, mgr, job, walked


def test_fillend6_3_a_strict_split_reload_reads_its_memory_error_first(monkeypatch: Any) -> None:
    sess, mgr, job, walked = _strict_split_reload(monkeypatch)
    body = job.to_dict()
    assert sess.since  # Poly/ML's line was read
    assert not walked  # no strict walk ran on the reset document
    assert getattr(mgr, "memory_suspension", None) is not None  # at critical: the server-wide part
    assert body["stopped_by"] == "memory_error"
    assert "ran out of memory" in body["error"] and "strict check could not run" not in body["error"]
    assert sess.resets == 1  # the document reset once, by the memory error


def test_fillend6_3_control_a_strict_reload_with_no_memory_error_is_still_checked(monkeypatch: Any) -> None:
    """A strict reload whose load failed for another reason still meets its strict check."""
    class _Plain(_OomReload):
        def store_lines_since(self, since: float) -> List[str]:
            self.since.append(since)
            return []

    monkeypatch.setattr(strict_steps, "strict", lambda: True)

    def after(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("Interrupt")

    monkeypatch.setattr(strict_steps, "after", after)
    monkeypatch.setattr(strict_steps, "_reset_document", lambda s: None)
    sess = _Plain({}, probes={0: tir.CONJ}, hammer=lambda *_a: NONE)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, STEXT, SCMDS, split=True)  # pylint: disable=protected-access
        await _until(lambda: job.status in TERMINAL)
        return job

    body = asyncio.run(go()).to_dict()
    assert "strict check" in body["error"] and body["stopped_by"] is None


# --- FILLEND6-4: a store-out during the final check's re-checks is a memory error -----------------


# --- FILLEND6-6: the fill POST reads Poly/ML's line from its own load's start ---------------------


def test_fillend6_6_the_post_load_failing_with_only_the_store_line_is_a_memory_503(monkeypatch: Any) -> None:
    """The POST's load fails; its only memory sign is Poly/ML's line, read from the load's start
    (``since``): 503 ``memory_pressure``, ``state: reset``. With no ``since`` (B1-m10) the line is
    not read and the POST answers as for a plain failed load."""
    class _Oom(tfr._Session):  # pylint: disable=protected-access
        def load_document(self, *a: Any, **k: Any) -> Any:
            self.last_chunk_report = {"report": {"success": False, "error": "Interrupt", "commands": []}}
            return type("R", (), {"success": False, "error": "Interrupt", "timed_out": False})()

        def store_lines_since(self, since: float) -> List[str]:
            return [STORE] if since and since > 0 else []

    monkeypatch.setattr(memory_suspension, "reset_document", lambda s, why: None)
    saved = app.router.lifespan_context
    app.router.lifespan_context = tfr._no_lifespan  # pylint: disable=protected-access
    mgr = tfr._Manager(_Oom())  # pylint: disable=protected-access
    mgr._lock, mgr._lru = threading.Lock(), {}  # pylint: disable=protected-access
    app.dependency_overrides[get_session_manager] = (lambda m: (lambda: m))(mgr)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.post(f"/api/v1/sessions/{tfr.SID}/fill_sorries", json={"text": tfr.TEXT},
                            headers=tfr.LEASE)
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
        app.router.lifespan_context = saved
    b = r.json()
    assert r.status_code == 503 and b["error"] == "memory_pressure" and b["state"] == "reset", r.text

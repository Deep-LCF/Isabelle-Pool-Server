"""Round 3 fix-round review (REVIEW_IMPL_ROUND3_ROUND2.md), waits and snapshots:

- IR-52: a lookup that met an outdated snapshot reached the client as 500 on six routes
  (reviewer L's ``l1``); it is now 409 ``snapshot_outdated`` with ``Retry-After``.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

import py4j.protocol
import pytest
from fastapi.testclient import TestClient

from server.app.api.v1.deps import get_heap_pool, get_session_manager
from server.app.main import app
from server.app.gateway import backend_waits
from server.app.sessions.session_class import MemoryAwareSession
from tests.test_memory_api import LEASE, SID, _Backend, _HeapPool, _Manager

ROOT = Path(__file__).resolve().parents[1]
SCALA = ROOT / "server/repl/src/main/scala/repl/document/document_utils.scala"


def _scala_outdated_text() -> str:
    m = re.search(r'val OUTDATED_SNAPSHOT =\s*((?:"[^"]*"\s*\+?\s*)+)', SCALA.read_text(encoding="utf-8"))
    assert m, "Document_Utils.OUTDATED_SNAPSHOT not found"
    return "".join(re.findall(r'"([^"]*)"', m.group(1)))


def test_the_marker_is_scalas_text() -> None:
    assert backend_waits.OUTDATED_MARKER in _scala_outdated_text()


class _JavaError(py4j.protocol.Py4JJavaError):
    """A Py4JJavaError as Py4J raises it for a Scala `error(...)` (no gateway here)."""

    def __init__(self, msg: str) -> None:  # pylint: disable=super-init-not-called
        Exception.__init__(self, msg)
        self._msg = msg

    def __str__(self) -> str:
        return f"An error occurred while calling o1.hover_at.\n: isabelle.ERROR: {self._msg}"


ROUTES = [
    ("GET", "command_at_line?line=1", None, "command_at_line"),
    ("GET", "goals?line=1", None, "goals_at_line"),
    ("GET", "hover?line=1&col=1", None, "hover_at"),
    ("GET", "definition?line=1&col=1", None, "definition_at"),
    ("POST", "sledgehammer_at", {"line": 1, "timeout_s": 5}, "sledgehammer_at"),
    ("POST", "sledgehammer", {"timeout_s": 5}, "sledgehammer"),
]


@pytest.fixture
def client() -> Any:
    backend = _Backend()

    def outdated(*_a: Any, **_k: Any) -> Any:
        raise _JavaError(_scala_outdated_text())

    for _m, _u, _b, name in ROUTES:
        setattr(backend.raw, name, outdated)
    s = MemoryAwareSession(session_id=uuid.UUID(SID), session_theories=[], loaded_theories=["x"],
                           dependency_key="k", wrapper_theory=None, session_field="HOL",
                           backend=backend, task_group="default")
    s.entered_thy = "T"
    s.prover.mem_sampled_at = float("inf")
    app.dependency_overrides[get_session_manager] = lambda: _Manager(s)
    app.dependency_overrides[get_heap_pool] = lambda: _HeapPool()
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


@pytest.mark.parametrize("method,tail,body,_name", ROUTES, ids=[r[3] for r in ROUTES])
def test_ir52_an_outdated_snapshot_is_a_retry(client: Any, method: str, tail: str, body: Any,
                                              _name: str) -> None:
    r = client.request(method, f"/api/v1/sessions/{SID}/{tail}", headers=LEASE, json=body)
    assert r.status_code == 409, r.text[:300]
    assert r.json()["error"] == "snapshot_outdated" and r.headers["Retry-After"] == "1"


def test_ir55_the_slot_wait_shares_the_requests_deadline() -> None:
    """The lock wait used part of the budget: the slot wait gets only the rest, and its 409
    names the slot shortage, not the session."""
    import asyncio
    import time
    from types import SimpleNamespace

    from server.app.api.v1 import deps
    from server.app.errors import SlotsBusyError
    from server.app.automation.sledgehammer_slots import SledgehammerSlots

    slots = SledgehammerSlots(SimpleNamespace(memory_management_enabled=False), max_slots=1)
    slots.running = 1  # every slot taken elsewhere

    async def go() -> float:
        async with deps.sledgehammer_slot(SimpleNamespace(slots=slots), 0.4) as take:  # type: ignore[arg-type]
            await asyncio.sleep(0.3)  # the lock wait
            t0 = time.time()
            with pytest.raises(SlotsBusyError) as exc:
                await take()
            assert exc.value.error_word == "sledgehammer_slots_busy"
            return time.time() - t0

    assert asyncio.run(go()) < 0.25  # the rest of 0.4 s, not a second 0.4 s

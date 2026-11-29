"""MCP5-7 of the re-audit (fourth fix round C5): a test for each mutant the builder's MCP tests let
survive (``r5audit_MCP/mutate.py``).

- C1-m8: the ``isabelle_fill_sorries`` poll raises a 404 ``session_gone`` to the guard instead of
  shaping the job's last state (``fill_tools``);
- C1-m9: ``pool.read`` asks for the fill job after its own call lost the binding;
- C2-m4: stepwise's end release gives up on a 409 (no ``close_when_free``);
- C2-m5: stepwise's end release closes one session after another, so one busy session holds
  back the others inside the stdio grace;
- C3-m2: the HTTP app's shared release runs inside the session manager's lifespan, before the
  runs ended (a scratch session a cut run's end leaves would stay leased);
- A1-m10: a cancelled job's "not tried" list names rows that were tried: killed by
  ``tests/test_round2_fixes5_mcp_c3.py::test_c3_a_cancelled_job_lists_only_rows_never_tried``
  (the server's own job, a row tried and one never tried).

Fakes only: no server."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import Any, Dict, List

import httpx
import pytest

from tests.mcp.common.test_connections import _start_job, _StepwiseFake
from tests.mcp.common.test_lost_sessions import GONE, _Died200, _err
from tests.mcp.common.test_stdio_end import _Ctx, _Sess
from tests.mcp.lsp.test_lsp_connections import _clear, _thy

pytest.importorskip("mcp")


def _call(coro: Any) -> Dict[str, Any]:
    return json.loads(asyncio.run(coro))


@pytest.fixture(name="lsp")
def _lsp():
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel

    pool, fake = lsp_server.pool, _Died200()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


# ------------------------------------------------------------------------------- C1-m8, C1-m9


def test_c1_m8_the_fill_poll_shapes_a_session_gone_answer(tmp_path, lsp, monkeypatch):
    """isabelle_fill_sorries polls a running job; the poll answers 404 ``session_gone`` with the
    job's last state (``fill_job``): the tool answers that state shaped (its rows and the
    lost-session line), the binding drops the session; never the guard's bare translation."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp.config import Config  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    monkeypatch.setattr(Config, "FILL_POLL_S", 0.0)
    record = {
        "status": "error",
        "n": 1,
        "done": 1,
        "filled": 0,
        "error": "its prover died",
        "stopped_by": "session_lost",
        "patched_text": "",
        "final_check": {
            "status": "not_run",
            "cause": "session_lost",
            "loads": 0,
            "reason": "its prover died",
        },
        "results": [
            {
                "index": 3,
                "line": 2,
                "outcome": "skipped",
                "method": None,
                "reason": "not tried: its prover died",
            }
        ],
    }

    async def gone(sid, lease_id=None):
        raise _err(404, {**GONE, "fill_job": record}, "GET")

    fake.fill_status = gone
    f = _thy(tmp_path, "Poll")
    out = _call(fill_tools.isabelle_fill_sorries(file_path=f, patience_s=30.0))
    print("C1-m8:", out)
    assert out["error"] == "session_gone" and out["results"][0]["line"] == 2
    assert out["stopped_by"] == "session_lost" and out["continuing"] is False
    assert any("opens the file on a new session" in a for a in out["advice"])
    assert pool.peek_binding(f).lost is True


def test_c1_m9_a_read_that_lost_its_binding_asks_no_job_status(tmp_path, lsp):
    """A read while the file's fill job runs (pass 1) answers 200 ``discarded``: the binding is
    lost, so the read answers its own verdict at once. Asking the (now gone) job's status after
    it would read "no job" (a 404) as the job ending during the read, and answer
    ``fill_ended_during_call`` instead of the read's own ``discarded``."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel

    pool, fake = lsp
    f = _thy(tmp_path, "Read")
    sid = _start_job(pool, fake, f)
    plain = fake.fill_status
    asked: List[str] = []

    async def status(s, lease_id=None):
        asked.append(s)
        if s in fake.gone:  # the server discarded the session: its job answers 404 too
            raise _err(404, GONE, "GET")
        return await plain(s, lease_id)

    fake.fill_status = status
    out = _call(lsp_app.isabelle_sledgehammer(file_path=f))
    print("C1-m9:", out, "| status asked:", asked)
    assert out.get("state") == "discarded" and out.get("error") != "fill_ended_during_call"
    assert pool.peek_binding(f).lost is True
    assert asked.count(sid) == 2  # the sync's check and the read's own, none after it


# ------------------------------------------------------------------------------ C2-m4, C2-m5


class _BusyUntil(_StepwiseFake):
    """``busy[sid]``: the monotonic time until which a close of ``sid`` is refused (409); every
    accepted close is recorded with its time."""

    def __init__(self) -> None:
        super().__init__()
        self.busy: Dict[str, float] = {}
        self.closed_at: Dict[str, float] = {}
        self.t0 = time.monotonic()

    async def close_session(self, sid, lease_id=None):
        if time.monotonic() < self.busy.get(sid, 0.0):
            req = httpx.Request("DELETE", f"http://t/api/v1/sessions/{sid}")
            raise httpx.HTTPStatusError(
                "409",
                request=req,
                response=httpx.Response(
                    409,
                    json={"error": "session_busy", "state": "unchanged", "retry": "after_seconds"},
                    request=req,
                ),
            )
        self.closed_at[sid] = time.monotonic() - self.t0
        return await super().close_session(sid, lease_id)


def _stepwise(fake: Any, body: Any) -> Any:
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel

    saved = sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    try:
        return body(sw)
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


def test_c2_m4_the_end_closes_a_busy_theory_once_the_server_accepts():
    """The connection ends while its theory's session is busy (the first close is refused 409):
    the end offers the close again until the server accepts (``close_when_free``)."""
    fake = _BusyUntil()

    def body(sw):
        ctx = _Ctx(_Sess())

        async def go():
            await sw.enter_theory(name="T", ctx=ctx)
            fake.busy["t1"] = time.monotonic() + 0.3
            await sw.pool.release_connection(sw.pool.conn_key(ctx))
            return dict(fake.closed_at), sorted(e.session_id for e in sw.pool.registry.all())

        return asyncio.run(go())

    closed, left = _stepwise(fake, body)
    print("C2-m4:", closed, left)
    assert "t1" in closed and left == []


def test_c2_m5_the_end_closes_every_session_at_once():
    """The connection holds a busy theory (refused for 1.2 s) and a free batch record: the end
    offers both closes at once, so the free one is closed at once, not after the busy one."""
    from mcp_servers.common import KIND_BATCH  # pylint: disable=import-outside-toplevel

    fake = _BusyUntil()

    def body(sw):
        ctx = _Ctx(_Sess())
        key = sw.pool.conn_key(ctx)

        async def go():
            await sw.enter_theory(name="T", ctx=ctx)  # t1, recorded first
            sw.pool.registry.register("b2", "B2", KIND_BATCH, key, label="batch item B")
            fake.t0 = time.monotonic()
            fake.busy["t1"] = fake.t0 + 1.2
            await sw.pool.release_connection(key)
            return dict(fake.closed_at)

        return asyncio.run(go())

    closed = _stepwise(fake, body)
    print("C2-m5:", closed)
    assert set(closed) == {"t1", "b2"}
    assert closed["b2"] < 0.4 < 1.2 <= closed["t1"]


# ------------------------------------------------------------------------------------- C3-m2


def test_c3_m2_the_shared_release_runs_after_the_session_manager_ended_every_run():
    """``http_app``'s lifespan: the shared release (the scratch pool) runs once the session
    manager's own lifespan has exited, i.e. after every run was cancelled and its end ran (a
    scratch session such an end leaves is then closed too), never inside it."""
    from starlette.applications import Starlette  # pylint: disable=import-outside-toplevel

    from mcp_servers.common.connections import Connections, http_app  # pylint: disable=import-outside-toplevel

    order: List[str] = []

    @contextlib.asynccontextmanager
    async def manager_lifespan(_app):
        try:
            yield
        finally:
            await asyncio.sleep(0.05)  # the runs are cancelled; each run's end runs
            order.append("runs ended")

    class _Mcp:
        @staticmethod
        def streamable_http_app():
            return Starlette(lifespan=manager_lifespan)

    async def shared():
        order.append("shared release")

    async def release(_key):
        return []

    conns = Connections(release, lambda _k: [], release_shared=shared)
    app = http_app(_Mcp(), conns)

    async def go():
        async with app.router.lifespan_context(app):
            order.append("serving")

    asyncio.run(go())
    print("C3-m2:", order)
    assert order == ["serving", "runs ended", "shared release"]

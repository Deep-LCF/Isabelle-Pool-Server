"""The stepwise MCP's pool (``mcp_servers/stepwise/pool.py``): a connection's key, the chunk rendering,
the verify_batch fan-out."""

from __future__ import annotations

import asyncio
import gc
import weakref

import httpx

from mcp_servers.stepwise.pool import SessionPool


# REPL-11 (decision D1, D1-R2; D12 narrow): a post-report probe failure.
#
# verify_chunk rolls the chunk back and fails (error_kind probe_failed); a failed rollback
# leaves the state unknown and discards the session (session_poisoned); the document path
# keeps its report with proof_open null and probe_failed. The waits outlast the JVM's
# budgets. Stubs only; the live check is tests/live/test_seeds_second_server.py.


class _BatchClient:
    closed: list = []

    async def acquire_session(self, theories, field, reuse_dirty=True, **kw):
        return {"session_id": "s1", "lease_id": "L1"}

    async def enter_theory(self, sid, name, imports=None, lease_id=None):
        return {"success": True}

    async def verify_chunk(self, sid, chunk, timeout=None, lease_id=None):
        return {
            "success": False,
            "timed_out": False,
            "commands": [{"status": "ok"}],
            "execution_time": 0.1,
            "error": "rolled back",
            "proof_open": False,
            "used_sorry": False,
        }

    async def close_session(self, sid, lease_id=None):
        return {}


def test_verify_batch_copies_error_proof_open_and_used_sorry() -> None:
    pool = SessionPool()
    pool._client = _BatchClient()  # pylint: disable=protected-access
    (item,) = asyncio.run(
        pool.verify_batch(
            [{"name": "A", "chunk": "lemma a: True by simp"}],
            max_parallel=1,
            timeout=5.0,
            owner="c",
        )
    )
    assert item["error"] == "rolled back" and item["proof_open"] is False
    assert item["used_sorry"] is False and item["success"] is False


# Tests for the Phase 2/3 audit fixes (server code audit, internal working notes).
#
# Covers the pieces testable without a running Isabelle backend:
# - A3: base SessionError handler preserves the error detail (HTTP 500 + message)
# - A6: MemoryMonitor subtracts reclaimable inactive_file page cache
# - A7: a concurrently-closed backend surfaces as SessionNotFound (404), not a 500
# - A8: empty verify_chunk chunks are rejected at the schema (422)
# - B2: MCP pool keys connection state by the session object, weakly

# ------------------------------------------- B2: weak per-connection pool keys


def test_mcp_pool_conn_key_is_weak_and_not_recyclable():
    from mcp_servers.stepwise.pool import Current, SessionPool

    pool = SessionPool()

    class FakeSession:
        pass

    class FakeCtx:
        def __init__(self, session):
            self.session = session

    sess = FakeSession()
    key = pool.conn_key(FakeCtx(sess))
    # M7 (2026-11-20): the key is the connection's handle, which holds the session object only
    # weakly; the same object always gets the same handle
    assert key is not sess and key is pool.conn_key(FakeCtx(sess))
    pool._current[key] = Current(session_id="s1", lease_id="l1", theory="T")
    assert pool._current.get(pool.conn_key(FakeCtx(sess))).session_id == "s1"

    # When the connection's session object dies, its entry goes with it (at the pool's next
    # access; no event loop runs here, so it is dropped and its session recorded as residue) —
    # a new connection can never inherit stale state via a recycled id().
    ref = weakref.ref(sess)
    del sess
    gc.collect()
    assert ref() is None
    pool.conn_key(None)
    assert len(pool._current) == 0
    assert [r["session_id"] for r in pool.connections.residue] == ["s1"]
    assert pool.conn_key(FakeCtx(FakeSession())) is not key


def test_mcp_pool_falls_back_to_stable_sentinel():
    from mcp_servers.stepwise.pool import SessionPool

    pool = SessionPool()

    class NoSessionCtx:
        session = None

    k1 = pool.conn_key(NoSessionCtx())
    k2 = pool.conn_key(NoSessionCtx())
    assert k1 is k2 is pool._default_key


# ------------------------------------ pending_qed: MCP chunk rendering (rep3 fix)


def test_render_chunk_pending_qed_note():
    from mcp_servers.stepwise.app import _render_chunk

    report = {
        "success": True,
        "proof_open": True,
        "pending_qed": True,
        "used_sorry": False,
        "timed_out": False,
        "stuck_line": None,
        "execution_time": 0.5,
        "commands": [{"line": 1, "kind": "show", "status": "ok", "messages": []}],
    }
    out = _render_chunk(report, detail=False)
    assert "pending_qed=True" in out
    assert "bare `qed`" in out
    assert "proof is still OPEN" not in out  # pending_qed note takes precedence


def test_render_chunk_open_without_pending_qed_keeps_open_note():
    from mcp_servers.stepwise.app import _render_chunk

    report = {
        "success": True,
        "proof_open": True,
        "pending_qed": False,
        "used_sorry": False,
        "timed_out": False,
        "stuck_line": None,
        "execution_time": 0.5,
        "commands": [{"line": 1, "kind": "have", "status": "ok", "messages": []}],
    }
    out = _render_chunk(report, detail=False)
    assert "proof is still OPEN" in out
    assert "bare `qed`" not in out


# Stepwise pool: the verify_batch fan-out answers a memory 503 with the
# structured item (review d2bc679 B1) instead of the old opaque string.

FACTS = {
    "error": "memory_pressure",
    "state": "critical",
    "retry_after_s": 6,
    "memory": {"pressure_pct": 90.0, "available_mb": 900.0, "limit_mb": 14336.0},
    "evictable": [],
    "leased": [],
    "builds_in_flight": {"bigstep": 1, "heap": 0},
}


def _503():
    resp = httpx.Response(503, json=FACTS, request=httpx.Request("POST", "http://gym/acquire"))
    return httpx.HTTPStatusError("503", request=resp.request, response=resp)


class _Client:
    def __init__(self):
        self.n = 0
        self.closed = []

    async def acquire_session(self, theories, field, reuse_dirty=True, **kw):
        self.n += 1
        if self.n == 2:
            raise _503()  # the second create is refused for memory
        return {"session_id": f"s{self.n}", "lease_id": f"L{self.n}"}

    async def enter_theory(self, sid, name, imports=None, lease_id=None):
        return {"success": True}

    async def verify_chunk(self, sid, chunk, timeout=None, lease_id=None):
        return {
            "success": True,
            "timed_out": False,
            "commands": [{"status": "ok"}],
            "execution_time": 0.1,
        }

    async def close_session(self, sid, lease_id=None):
        self.closed.append(sid)
        return {}


def test_verify_batch_item_carries_memory_pressure_and_advice():
    pool = SessionPool()
    pool._client = _Client()
    items = [
        {"name": "A", "chunk": "lemma a: True by simp"},
        {"name": "B", "chunk": "lemma b: True by simp"},
    ]
    out = asyncio.run(pool.verify_batch(items, max_parallel=1, timeout=5.0, owner="conn"))
    a, b = sorted(out, key=lambda r: r["name"])
    assert a["success"] is True
    # the tier is memory_state; state is what the call left (an older server's admission
    # refusal: unchanged) — owner decision M3, 2026-11-20
    assert b["error"] == "memory_pressure" and b["memory_state"] == "critical"
    assert b["state"] == "unchanged"
    assert b["advice"] and any("tell the user" in x or "Retry" in x for x in b["advice"])
    assert "HTTPStatusError" not in str(b)
    assert pool.registry.all() == [] and pool._client.closed == ["s1"]  # nothing leaked

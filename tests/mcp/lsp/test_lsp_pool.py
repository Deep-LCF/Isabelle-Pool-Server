"""The LSP MCP's pool (``mcp_servers/lsp/pool.py``): its file bindings and scratch sessions, kept,
released and reopened."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from mcp_servers.lsp.pool import LspPool

from tests.test_mcp_lsp_server import FakeClient


# Lease-leak fix tests (isabelle-pool-server-lease-leak-issue.md):
# the public listing must never carry lease ids, the admin listing is
# token-gated, isabelle_close(destroy=…) is the sanctioned teardown, and the
# MCP rebind path survives another client destroying its session.
# No Isabelle backend needed.

# ------------------------------------------------------- MCP destroy path


def _pool_with_fake():
    pool = LspPool()
    pool._client = FakeClient()
    return pool


def test_close_default_releases(tmp_path):
    f = tmp_path / "T.thy"
    f.write_text("theory T imports Main begin\nend\n")
    pool = _pool_with_fake()
    asyncio.run(pool.get_binding(str(f)))
    assert asyncio.run(pool.close_binding(str(f))) is True
    assert pool._client.released == ["s1"]
    assert pool._client.closed == []


def test_close_destroy_tears_down(tmp_path):
    f = tmp_path / "T.thy"
    f.write_text("theory T imports Main begin\nend\n")
    pool = _pool_with_fake()
    asyncio.run(pool.get_binding(str(f)))
    assert asyncio.run(pool.close_binding(str(f), destroy=True)) is True
    assert pool._client.closed == ["s1"]
    assert pool._client.released == []


def test_rebind_after_external_destroy(tmp_path):
    """Acceptance #4: another client destroys the bound session. Owner decision M3
    (2026-11-20): the query that meets the 404 is not repeated on a fresh session within the
    call (it used to rebind and answer); it fails with the 404, and the caller's next query
    opens a fresh binding and answers.

    Note the path this exercises: `sync` short-circuits when the text is
    unchanged, so the 404 comes from `pool.call`, not from the sync path."""
    f = tmp_path / "T.thy"
    f.write_text("theory T imports Main begin\nlemma t: True by simp\nend\n")

    class DestroyingClient(FakeClient):
        def __init__(self):
            super().__init__()
            self.destroyed = set()

        async def close_session(self, session_id, lease_id=None):
            await super().close_session(session_id, lease_id=lease_id)
            self.destroyed.add(session_id)

        async def goals_at_line(self, session_id, line, lease_id=None):
            if session_id in self.destroyed:
                raise httpx.HTTPStatusError(
                    "404",
                    request=httpx.Request("GET", "http://test"),
                    response=httpx.Response(404),
                )
            return {"found": True, "goals_after": ["True"]}

    pool = LspPool()
    pool._client = DestroyingClient()

    async def run():
        binding = await pool.get_binding(str(f))
        await pool.sync(binding)
        assert binding.session_id == "s1"
        # "another client" destroys our session
        await pool._client.close_session("s1", lease_id="L1")
        with pytest.raises(httpx.HTTPStatusError):
            await pool.call(binding, lambda c, sid: c.goals_at_line(sid, 1))
        assert binding.lost is True and len(pool._client.acquired) == 1  # nothing repeated
        fresh = await pool.get_binding(str(f))  # the caller's next query
        await pool.sync(fresh)
        result = await pool.call(fresh, lambda c, sid: c.goals_at_line(sid, 1))
        return result, fresh

    result, binding = asyncio.run(run())
    assert result == {"found": True, "goals_after": ["True"]}
    assert binding.session_id == "s2"  # the next query's fresh session

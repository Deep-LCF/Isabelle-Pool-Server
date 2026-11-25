"""Second fix round after the re-audit of the round 2 fixes, MCP side (reviewer brief
2026-11-23, BUILDER_BRIEF_ROUND2_FIXES2 Part E, and the MCP pieces of A5 and C2; evidence in the
review's MCP.md). Fakes only: no server, no live call. The reviewer's scratch tests asserted the
wrong behaviour; these assert the right one.

- E1 (MCP3-1): at a stdio end (stdin EOF) and at SIGTERM the LSP MCP also closes its warm
  scratch sessions (shared by every connection, so never at a streamable-HTTP connection's
  end), and it offers every file's release at once, so one slow release holds back no other.
  The SIGTERM window (MCP3-3): a session whose operation ends after the SIGTERM but within
  ``TERM_BUDGET_S`` is closed.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys

import httpx
import pytest
from test_isolation_round2_mcp import DocFake, _until
from test_isolation_round_mcp import _clear, _thy
from test_round2_fixes_mcp import (
    CHILD,
    _child_env,
    _Ctx,
    _log_rows,
    _raw_session_then_sigterm,
    _sdk_session_then_end,
    _Sess,
)

pytest.importorskip("mcp")
needs_posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")


def _call(coro):
    return json.loads(asyncio.run(coro))


def _err(status: int, body: dict, method: str = "PUT", sid: str = "x",
         route: str = "document") -> httpx.HTTPStatusError:
    """The server's answer to a request on session ``sid`` (as the client sends it: the guard
    reads which session an answer is about from it, re-audit MCP5-1)."""
    req = httpx.Request(method, f"http://t/api/v1/sessions/{sid}/{route}")
    return httpx.HTTPStatusError(str(status), request=req,
                                 response=httpx.Response(status, json=body, request=req))


@pytest.fixture(name="doc")
def _doc():
    """The LSP process's own pool with a DocFake; emptied again after the test."""
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel
    pool, fake = lsp_server.pool, DocFake()
    saved = pool._client  # pylint: disable=protected-access
    pool._client = fake  # pylint: disable=protected-access
    _clear(pool)
    yield pool, fake
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


# ---------------------------------------------------------------------------- E1 (MCP3-1)
async def _sdk_calls_then_end(calls, tmp_path, busy_s: float = 0.0, busy_ids: str = ""):
    """mcp's own stdio client (the MCP-comparison harness's client) runs ``calls`` on the LSP
    MCP, then ends the session: stdin closed, SIGTERM 2 s later, SIGKILL 2 s after that. The
    child's log rows (create / release / close) and its stderr."""
    from mcp import ClientSession  # pylint: disable=import-outside-toplevel
    from mcp.client.stdio import (  # pylint: disable=import-outside-toplevel
        StdioServerParameters,
        stdio_client,
    )
    log, err = tmp_path / "child.log", tmp_path / "child.err"
    params = StdioServerParameters(command=sys.executable, env=_child_env(),
                                   args=[CHILD, "lsp", str(log), str(busy_s), busy_ids])
    with open(err, "w", encoding="utf-8") as errlog:
        async with stdio_client(params, errlog=errlog) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                for tool, args in calls:
                    res = await session.call_tool(tool, args)
                    assert not res.isError, res
    return _log_rows(log), err.read_text(encoding="utf-8")


def _scratch_ids(rows) -> list:
    return [r.split()[1] for r in rows if r.startswith("create ") and "label=scratch:" in r]


@needs_posix
def test_e1_a_stdio_end_closes_the_warm_scratch_sessions(tmp_path):
    """Reviewer's test_r3_stdio_scratch, inverted: isabelle_run_code keeps its scratch session
    warm (leased); the client ends the stdio session as the harness does. The file binding is
    released and the scratch session is closed before the process ends (it used to stay leased
    until the server's lease reaper, 7200 s)."""
    thy = _thy(tmp_path, "T")
    rows, err = asyncio.run(_sdk_calls_then_end([
        ("isabelle_open", {"file_path": thy}),
        ("isabelle_run_code", {"chunk": "lemma x: True by simp"}),
    ], tmp_path))
    print("E1 stdio end:", rows)
    scratch = _scratch_ids(rows)
    assert scratch, rows
    assert "release s1: ok" in rows
    assert f"close {scratch[0]}: ok" in rows, err[-2000:]
    assert rows.index(f"close {scratch[0]}: ok") < rows.index("child exit")


@needs_posix
def test_e1_a_sigterm_with_stdin_open_closes_the_warm_scratch_sessions(tmp_path):
    """A client that stops the MCP with SIGTERM alone (memscale's): the scratch session that
    isabelle_run_code left warm is closed before the process ends."""
    rows, err, code = asyncio.run(_raw_session_then_sigterm(
        "lsp", "isabelle_run_code", {"chunk": "lemma x: True by simp"}, tmp_path))
    print("E1 SIGTERM scratch:", rows, code)
    scratch = _scratch_ids(rows)
    assert scratch and f"close {scratch[0]}: ok" in rows, err[-2000:]
    assert code == -signal.SIGTERM


@needs_posix
def test_e1_a_busy_file_does_not_hold_back_the_scratch_close_at_a_stdio_end(tmp_path):
    """The file's session stays busy past the grace (30 s), so its close is offered again and
    again; the warm scratch session is closed meanwhile, within the grace, not after the file's
    close loop (which the process does not outlive)."""
    thy = _thy(tmp_path, "T")
    rows, err = asyncio.run(_sdk_calls_then_end([
        ("isabelle_open", {"file_path": thy}),
        ("isabelle_run_code", {"chunk": "lemma x: True by simp"}),
    ], tmp_path, busy_s=30.0, busy_ids="s1"))
    print("E1 busy file + scratch:", rows)
    scratch = _scratch_ids(rows)
    assert "release s1: 409 session_busy" in rows and "close s1: ok" not in rows
    assert scratch and f"close {scratch[0]}: ok" in rows, err[-2000:]


@needs_posix
def test_e1_a_close_accepted_in_the_sigterm_window(tmp_path):
    """MCP3-3 (the reviewer's test_r3_stdio_window_kill): the session stays busy 2.7 s after
    stdin closes, so its close is accepted after the SIGTERM (at +2 s) and within TERM_BUDGET_S.
    Fails when the SIGTERM does not wait for the end release (E1-f), when the end release is not
    registered for it (E1-g), or with no budget (E1-h)."""
    thy = _thy(tmp_path, "T")
    rows, err = asyncio.run(_sdk_session_then_end("lsp", 2.7, "isabelle_open",
                                                  {"file_path": thy}, tmp_path))
    print("E1 SIGTERM window:", rows)
    assert "release s1: 409 session_busy" in rows
    assert "close s1: ok" in rows, err[-1500:]


class _SlowFirst(DocFake):
    """s1's release takes 10 s (the server cancels its fill job and waits for its step to leave
    the session); every other release is at once."""

    async def release_session(self, session_id, lease_id=None):
        if session_id == "s1":
            await asyncio.sleep(10.0)
        return await super().release_session(session_id, lease_id)


def test_e1_a_slow_release_does_not_hold_back_the_others(tmp_path, doc):
    """Reviewer's test_r3_slow_release, inverted: a connection ends holding two files; the
    first file's release is slow. The second file is released at once (it used to wait behind
    the first, past the stdio grace)."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, _ = doc
    fake = _SlowFirst()
    pool._client = fake  # pylint: disable=protected-access
    ctx = _Ctx(_Sess())
    _call(lsp_app.isabelle_open(file_path=_thy(tmp_path, "Fill"), ctx=ctx))
    _call(lsp_app.isabelle_open(file_path=_thy(tmp_path, "Other"), ctx=ctx))
    conn = pool.conn_key(ctx)

    async def run():
        task = asyncio.ensure_future(pool.release_connection(conn))
        released = await _until(lambda: "s2" in fake.released, 1.0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return released

    released = asyncio.run(run())
    print("E1 slow release: s2 released within 1 s:", released, fake.released)
    assert released is True and "s1" not in fake.released


class _ScratchFake(DocFake):
    """Scratch closes: a session in ``busy`` refuses its close (409) ``refusals`` times."""

    def __init__(self):
        super().__init__()
        self.busy: set = set()
        self.refusals = 2
        self.close_calls: list = []

    async def close_session(self, session_id, lease_id=None):
        self.close_calls.append(session_id)
        if session_id in self.busy and self.refusals > 0:
            self.refusals -= 1
            raise _err(409, {"error": "session_busy", "detail": "busy", "state": "unchanged",
                             "retry": "after_seconds", "retry_after_s": 5}, "DELETE")
        return await super().close_session(session_id, lease_id)


def test_e1_the_scratch_end_closes_warm_in_use_and_deferred_sessions(doc):
    """``end_scratch`` (the process's end under stdio) closes every scratch session the process
    holds, at once: a warm one (in the queue), one a call still uses (busy: refused, then offered
    again until accepted), and one whose earlier close was deferred (``_retire_later``). The
    pool keeps none of them, and a late release of the one in use does not put it back."""
    pool, _ = doc
    fake = _ScratchFake()
    pool._client = fake  # pylint: disable=protected-access
    getattr(pool, "_retiring", {}).clear()  # nothing of another test's drops
    key = pool.scratch_key(None, None, ["Main"], None)

    async def run():
        warm = await pool.acquire_scratch(key)
        used = await pool.acquire_scratch(key)
        dropped = await pool.acquire_scratch(key)
        await pool.release_scratch(key, *warm)
        fake.busy = {used[0], dropped[0]}
        fake.refusals = 1  # the drop's own close is refused: its close is deferred
        await pool.drop_scratch(key, *dropped)
        fake.refusals = 2  # the end's first offer for the one in use is refused
        await asyncio.wait_for(pool.end_scratch(), 10.0)
        await pool.release_scratch(key, *used)  # the call that used it ends late
        return warm[0], used[0], dropped[0]

    warm, used, dropped = asyncio.run(run())
    print("E1 end_scratch: closes", fake.close_calls, "closed", fake.closed)
    assert {warm, used, dropped} <= set(fake.closed)
    assert [e for e in pool.registry.all() if e.kind == "scratch"] == []
    assert all(q.empty() for q in pool._scratch.values())  # pylint: disable=protected-access


def test_e1_a_stdio_run_end_releases_the_shared_pool_with_the_connections_at_once():
    """At a stdio end (stdin EOF) the run's end release covers the connection and what the
    process holds for every connection, together: a connection whose release is slow (a busy
    file whose close is offered again and again) does not hold back the shared release; under
    a streamable-HTTP run (no process end set) the shared release does not run."""
    from mcp_servers.common import connections as cn  # pylint: disable=import-outside-toplevel
    done: list = []

    class _Server:  # the low-level server's run: one MCP session that notes its connection
        async def run(self):
            cn.note_connection("conn")

    async def on_end(key):
        await asyncio.sleep(5.0)  # its busy file's close loop
        done.append(key)

    async def shared():
        done.append("shared")

    async def run(stdio: bool):
        server = _Server()
        cn.release_on_end(server, on_end, budget_s=1.0)
        if stdio:
            cn._PROCESS_END.set(shared)  # pylint: disable=protected-access  # as run_stdio does
        await server.run()  # returns once the end release ends (its budget: 1 s)

    asyncio.run(run(stdio=True))
    assert done == ["shared"]  # the shared release ran; the connection's was cut at 1 s
    done.clear()
    asyncio.run(run(stdio=False))
    assert done == []


def test_e1_end_all_releases_every_connection_and_the_shared_pool_at_once():
    """``Connections.end_all`` (a SIGTERM under stdio): every connection's release and the
    process's shared release run together; a slow one holds back none of the others."""
    from mcp_servers.common.connections import Connections  # pylint: disable=import-outside-toplevel
    done: list = []

    async def release(conn):
        if conn.label == "#1":
            await asyncio.sleep(5.0)
        done.append(conn.label)
        return []

    async def shared():
        done.append("shared")

    async def run():
        conns = Connections(release, lambda conn: [], release_shared=shared)
        held = [_Sess(), _Sess()]
        for sess in held:
            conns.key(sess)
        task = asyncio.ensure_future(conns.end_all())
        ok = await _until(lambda: {"#2", "shared"} <= set(done), 1.0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return ok

    assert asyncio.run(run()) is True, done


# ---------------------------------------------------------------------------- E2 (MCP3-2)
# The server's memory answers this round codes against (brief, Part E): a prover that died
# after Poly/ML's out-of-store line answers 503 memory_pressure, state discarded, retry unknown
# (owner Q4 (a)), memory_scope prover_cap; a fill POST whose load ran when a suspension began
# answers 503 memory_pressure, state kept (A5).
DIED = {"error": "memory_pressure", "state": "discarded", "retry": "unknown",
        "detail": "a document load ran out of memory: Run out of store - interrupting threads; "
                  "the prover died and the session was discarded; this is no verdict on the text",
        "memory_state": "ok", "memory_scope": "prover_cap", "heap_mb": 1900.0, "rss_mb": 2300.0,
        "probe_age_s": 4.0, "check": "/api/v1/memory",
        "memory": {"used_mb": 6000.0, "limit_mb": 14336.0}, "evictable": [], "leased": []}
SUSPENSION = {"since": 1795000000.0, "cause": "a step ran out of memory (Out of memory)"}
KEPT = {"error": "memory_pressure", "state": "kept", "retry": "unknown",
        "detail": "a memory error suspended every session while this POST loaded its text: no "
                  "fill job was started; the text stays loaded",
        "memory_state": "critical", "memory_scope": "container", "check": "/api/v1/memory",
        "suspension": SUSPENSION, "memory": {}, "evictable": [], "leased": []}


def _translate(status: int, body: dict, tools=None) -> dict:
    from mcp_servers.common import SessionRegistry  # pylint: disable=import-outside-toplevel
    from mcp_servers.common.memory_advice import (  # pylint: disable=import-outside-toplevel
        translate_http_error,
    )
    from mcp_servers.lsp.server import TOOLS  # pylint: disable=import-outside-toplevel
    return translate_http_error(_err(status, body), SessionRegistry(), "conn",
                                tools=tools or TOOLS)


def test_e2_a_prover_that_died_of_memory_says_the_session_is_gone():
    """Reviewer's test_r3_memory_answers (a), inverted: state discarded used to read "Nothing
    ran: the server admitted nothing". Now the first line says the prover died, the session is
    gone, the MCP dropped it and the next call starts on a new session; the scope line follows;
    no release advice (prover_cap)."""
    out = _translate(503, DIED)
    print("E2 discarded:", out["advice"])
    first = out["advice"][0]
    assert not first.startswith("Nothing ran")
    assert "prover died" in first and "gone" in first and "new session" in first
    assert "reopens it automatically" in first  # the LSP's own words for a new session
    assert out["state"] == "discarded" and out["retry"] == "unknown"
    assert out["memory_scope"] == "prover_cap"
    assert not any(line.startswith("Release") for line in out["advice"])


def test_e2_stepwise_names_its_own_way_to_a_new_session():
    from mcp_servers.stepwise.config import TOOLS  # pylint: disable=import-outside-toplevel
    out = _translate(503, DIED, tools=TOOLS)
    assert "enter_theory(name, imports) again" in out["advice"][0]


def test_e2_a_fill_post_stopped_by_a_suspension_says_its_text_stays_loaded():
    """Reviewer's test_r3_memory_answers (b), inverted: state kept (the POST loaded its text, no
    job started) used to read "Nothing ran: this session is suspended"."""
    out = _translate(503, KEPT)
    print("E2 kept:", out["advice"])
    first = out["advice"][0]
    assert not first.startswith("Nothing ran")
    assert "stays loaded" in first and "no job" in first
    assert out["state"] == "kept" and out["suspension"] == SUSPENSION
    assert any("suspended every session" in line for line in out["advice"])


@pytest.mark.parametrize("state, words", [
    ("unchanged", "Nothing ran"),
    ("rolled_back", "rolled back"),
    ("reset", "reset"),
    ("unknown", "unknown"),
    ("a_later_word", "a_later_word"),  # a word this MCP does not know yet: named, not "nothing"
])
def test_e2_every_state_word_has_its_own_first_line(state, words):
    """The first line follows ``state``; only ``unchanged`` says that nothing ran."""
    out = _translate(503, {**DIED, "state": state, "memory_scope": "container"})
    assert words in out["advice"][0]
    assert out["advice"][0].startswith("Nothing ran") == (state == "unchanged")


class _Dies(DocFake):
    """The load of ``bad`` kills its session's prover: 503 discarded, and the session is gone
    afterwards (a 404 for every later call on it)."""

    def __init__(self):
        super().__init__()
        self.bad = None
        self.gone: set = set()

    async def load_document(self, session_id, text, **kw):
        if session_id in self.gone:
            raise _err(404, {"error": "session_gone", "detail": "discarded",
                             "state": "discarded", "retry": "new_session"})
        if text == self.bad:
            self.gone.add(session_id)
            raise _err(503, DIED)
        return await super().load_document(session_id, text, **kw)


def test_e2_lsp_drops_a_discarded_session_and_the_next_call_starts_a_new_one(tmp_path, doc):
    """Reviewer's test_r3_discarded_binding, inverted: the load's prover dies (503, state
    discarded). The binding drops the session, so the next call opens the file on a new
    session and works (it used to answer session_gone first: only the third call worked)."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, _ = doc
    fake = _Dies()
    pool._client = fake  # pylint: disable=protected-access
    f = _thy(tmp_path, "Die")
    _call(lsp_app.isabelle_open(file_path=f))
    first_sid = pool.peek_binding(f).session_id
    with open(f, encoding="utf-8") as fh:
        t2 = fh.read().replace("sorry", "by auto")
    with open(f, "w", encoding="utf-8") as fh:
        fh.write(t2)
    fake.bad = t2
    answers = []
    for _ in range(2):
        out = _call(lsp_app.isabelle_source(file_path=f))
        answers.append((out.get("error"), out.get("state"), (out.get("advice") or [""])[0][:60]))
        fake.bad = None  # the agent changed nothing; the next load works
    print("E2 lsp:", answers)
    assert answers[0][:2] == ("memory_pressure", "discarded")
    assert answers[1][0] is None  # the second call works, on a new session
    assert pool.peek_binding(f).session_id != first_sid
    assert pool.registry.get(first_sid) is None


def test_e2_lsp_a_session_call_that_answers_discarded_drops_the_session(tmp_path, doc):
    """The same through a session call (``pool.call``: isabelle_restore here): its 503 with
    state discarded drops the binding's session; the next file call opens a new one."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, fake = doc

    async def restore(sid, checkpoint_id, lease_id=None):
        raise _err(503, DIED, "POST")
    fake.restore_checkpoint = restore
    f = _thy(tmp_path, "DieCall")
    _call(lsp_app.isabelle_open(file_path=f))
    first_sid = pool.peek_binding(f).session_id
    out = _call(lsp_app.isabelle_restore(file_path=f, checkpoint_id=1))
    assert out["state"] == "discarded" and pool.registry.get(first_sid) is None
    again = _call(lsp_app.isabelle_source(file_path=f))
    assert again.get("error") is None and pool.peek_binding(f).session_id != first_sid


def test_e2_a_scratch_session_whose_prover_died_is_not_handed_out_again(doc):
    """isabelle_run_code's scratch load answers 503 discarded: the scratch session is dropped,
    not put back warm; the next run_code takes a new one (it used to take the dead one and
    answer session_gone)."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, _ = doc
    fake = _Dies()
    pool._client = fake  # pylint: disable=protected-access
    fake.bad = "lemma x: True by simp"
    first = _call(lsp_app.isabelle_run_code(chunk="lemma x: True by simp"))
    fake.bad = None
    second = _call(lsp_app.isabelle_run_code(chunk="lemma x: True by simp"))
    print("E2 scratch:", first.get("error"), first.get("state"), "|", second, fake.created)
    assert first["error"] == "memory_pressure" and first["state"] == "discarded"
    assert second["success"] is True
    assert len(fake.created) == 2


def test_e2_stepwise_drops_a_discarded_theory_session():
    """stepwise: a verify_chunk whose prover died (503, state discarded) drops the connection's
    theory session (Current and its registry entry), so the next call asks for enter_theory
    instead of answering session_gone; rollback drops it the same way."""
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel
    from test_isolation_round2_mcp import _StepwiseFake  # pylint: disable=import-outside-toplevel

    class _DiesChunk(_StepwiseFake):
        async def verify_chunk(self, sid, text, timeout=None, lease_id=None):
            raise _err(503, DIED, "POST", sid, "verify_chunk")

        async def rollback(self, sid, lease_id=None):
            raise _err(503, DIED, "POST", sid, "rollback")

    fake, saved = _DiesChunk(), sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    ctx = _Ctx(_Sess())
    try:
        assert "entered theory" in asyncio.run(sw.enter_theory(name="T", ctx=ctx))
        key = sw.pool.conn_key(ctx)
        out = json.loads(asyncio.run(sw.verify_chunk(text="lemma x: True by auto", ctx=ctx)))
        print("E2 stepwise:", out["advice"][0])
        assert out["state"] == "discarded" and "enter_theory(name, imports) again" in out["advice"][0]
        assert key not in sw.pool._current  # pylint: disable=protected-access
        assert sw.pool.registry.get("t1") is None and out["your_sessions"] == []
        with pytest.raises(RuntimeError, match="enter_theory"):
            asyncio.run(sw.verify_chunk(text="lemma y: True by auto", ctx=ctx))
        assert "entered theory" in asyncio.run(sw.enter_theory(name="T", ctx=ctx))
        back = json.loads(asyncio.run(sw.rollback(ctx=ctx)))
        assert back["success"] is False and back["state"] == "discarded"
        assert key not in sw.pool._current  # pylint: disable=protected-access
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool.registry._memory_failures.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


def test_e2_is_lost_reads_the_404_words_and_the_discarded_state():
    from mcp_servers.common import is_lost  # pylint: disable=import-outside-toplevel
    assert is_lost(_err(503, DIED))
    assert is_lost(_err(404, {"error": "session_gone", "state": "discarded"}))
    assert not is_lost(_err(503, KEPT))
    assert not is_lost(_err(503, {**DIED, "state": "rolled_back"}))
    assert not is_lost(_err(404, {"error": "no_fill_job", "state": "unchanged"}))
    assert not is_lost(httpx.ReadTimeout("lost answer"))


# ---------------------------------------------------------------------- E3 (MCP3-4, MCP3-5)
ADMISSION = {"state": "warning", "memory": {},
             "admission": {"sessions": {"HOL": {"admit": True, "headroom_mb": 3188.0}},
                           "build": {"admit": False, "headroom_mb": -200.0}}}


@pytest.mark.parametrize("scope", ["container", "unknown"])
def test_e3_the_scope_line_names_the_facts_for_a_call_on_ones_own_session(scope):
    """MCP3-4: the scope line said the memory tool "says whether the server would admit the
    call now", but its `admission` is about a new session or a build. Now it names the facts
    that decide a call on one's own session (the tier `state`, the session's `suspended`) apart
    from `admission`, and promises no success."""
    out = _translate(503, {**DIED, "state": "rolled_back", "memory_scope": scope})
    line = next(ln for ln in out["advice"] if f"memory_scope {scope}" in ln)
    print("E3", scope, line)
    assert "would admit the call now" not in line
    assert "`state`" in line and "`suspended`" in line and "`admission`" in line
    assert "a new session or a build" in line and "fits in memory" in line


def test_e3_the_admission_facts_promise_no_success_for_a_step():
    """MCP3-4: the memory status's admission line is about a new session or a build only; for
    a call on a session one holds the tier and `suspended` decide, and nothing says its text
    fits."""
    from mcp_servers.common.memory_facts import admission_lines  # pylint: disable=import-outside-toplevel
    text = " ".join(admission_lines(ADMISSION))
    print("E3 admission:", text)
    assert "would admit a new session for HOL (headroom 3188 MB)" in text
    assert "would not admit a theory build (headroom -200 MB)" in text
    assert "about a new session or a build only" in text
    assert "`suspended` decide" in text and "no fact here says that its text fits" in text


def test_e3_no_unused_idle_release_constant_and_the_readme_tells_the_scratch_end():
    """MCP3-5: common/connections.py kept an unused IDLE_RELEASE_S (each server's Config has
    its own); the LSP README said the scratch sessions are reclaimed by the reaper "if the MCP
    dies", which every stdio end was before E1."""
    from mcp_servers.common import connections  # pylint: disable=import-outside-toplevel
    assert not hasattr(connections, "IDLE_RELEASE_S")
    readme = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "mcp_servers", "lsp", "README.md")
    with open(readme, encoding="utf-8") as fh:
        text = fh.read()
    assert "reclaimed by the\n  server's abandoned-lease reaper if the MCP dies" not in text
    assert "closes them when its process" in text


# ---------------------------------------------------------------------------- A5, MCP side
# The interactive sledgehammer answers (owner Q3): a proof that rests on sorry leaves
# `suggestions` (and the printed "Try this" list) and stays only in `rests_on_sorry`. An older
# server (before A5) still printed it; the MCP never offers it as a proof either way.
RESTING = [{"method": "by (metis bad_lemma)", "lemmas": ["bad_lemma"], "reason": None},
           {"method": "by (smt (verit) other)", "lemmas": [],
            "reason": "it could not be checked for sorry (timeout)"}]
OLD_SH = {"success": True, "outcome": "proved", "method": "by simp",
          "suggestions": ["cvc5: Try this: by (metis bad_lemma) (12 ms)",
                          "e: Try this: by simp (1 ms)",
                          "z3: Try this: by (smt (verit) other) (30 ms)"],
          "raw_output": "cvc5: Try this: by (metis bad_lemma) (12 ms)\ne: Try this: by simp (1 ms)\n"
                        "z3: Try this: by (smt (verit) other) (30 ms)",
          "rests_on_sorry": RESTING}
NEW_SH = {"success": False, "outcome": "rests_on_sorry", "method": None, "suggestions": [],
          "raw_output": "", "rests_on_sorry": RESTING[:1], "state": "unchanged",
          "retry": "change_input",
          "error": "every proof found rests on bad_lemma, which still contains sorry"}
OLD_AT = {"found": True, "outcome": "proved", "method": "by simp",
          "results": ["Try this: by (metis bad_lemma) (12 ms)", "Try this: by simp (1 ms)"],
          "rests_on_sorry": RESTING[:1]}


class _ShFake(DocFake):
    def __init__(self, tip, at):
        super().__init__()
        self.tip, self.at = tip, at

    async def sledgehammer(self, sid, timeout_s=30, lease_id=None):
        return dict(self.tip)

    async def sledgehammer_at(self, sid, line, subgoal=1, timeout_s=30, lease_id=None):
        return dict(self.at)


def _no_resting_offered(out: dict) -> None:
    printed = " ".join([*(out.get("suggestions") or []), *(out.get("results") or []),
                        out.get("raw_output") or ""])
    assert "bad_lemma" not in printed and "smt (verit) other" not in printed
    assert out["rests_on_sorry"]  # the list itself stays, as facts
    assert any("NOT proofs" in line and "Never paste" in line for line in out["advice"])


def test_a5_lsp_sledgehammer_never_offers_a_proof_that_rests_on_sorry(tmp_path, doc):
    """isabelle_sledgehammer at the tip and at a line: an older server's printed lists lose the
    resting proofs' lines (the clean one stays), and the advice says what rests_on_sorry is."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, _ = doc
    pool._client = _ShFake(OLD_SH, OLD_AT)  # pylint: disable=protected-access
    f = _thy(tmp_path, "Sh")
    tip = _call(lsp_app.isabelle_sledgehammer(file_path=f))
    at = _call(lsp_app.isabelle_sledgehammer(file_path=f, line=2))
    print("A5 lsp tip:", tip["suggestions"], tip["raw_output"], "| at:", at["results"])
    _no_resting_offered(tip)
    _no_resting_offered(at)
    assert tip["suggestions"] == ["e: Try this: by simp (1 ms)"] and tip["method"] == "by simp"
    assert at["results"] == ["Try this: by simp (1 ms)"]


def test_a5_lsp_sledgehammer_on_a_server_with_a5_adds_only_the_advice(tmp_path, doc):
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, _ = doc
    pool._client = _ShFake(NEW_SH, OLD_AT)  # pylint: disable=protected-access
    out = _call(lsp_app.isabelle_sledgehammer(file_path=_thy(tmp_path, "ShNew")))
    assert {k: v for k, v in out.items() if k != "advice"} == NEW_SH
    _no_resting_offered(out)


def test_a5_lsp_sledgehammer_without_resting_proofs_is_unchanged(tmp_path, doc):
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    pool, _ = doc
    clean = {**OLD_SH, "rests_on_sorry": [], "suggestions": ["e: Try this: by simp (1 ms)"],
             "raw_output": "e: Try this: by simp (1 ms)"}
    pool._client = _ShFake(clean, OLD_AT)  # pylint: disable=protected-access
    assert _call(lsp_app.isabelle_sledgehammer(file_path=_thy(tmp_path, "ShClean"))) == clean


def test_a5_stepwise_sledgehammer_never_offers_a_proof_that_rests_on_sorry():
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel
    from test_isolation_round2_mcp import _StepwiseFake  # pylint: disable=import-outside-toplevel

    class _Sh(_StepwiseFake):
        async def sledgehammer(self, sid, timeout_s=30, lease_id=None):
            return dict(OLD_SH)

    fake, saved = _Sh(), sw.pool._client  # pylint: disable=protected-access
    sw.pool._client = fake  # pylint: disable=protected-access
    ctx = _Ctx(_Sess())
    try:
        assert "entered theory" in asyncio.run(sw.enter_theory(name="T", ctx=ctx))
        out = json.loads(asyncio.run(sw.sledgehammer(ctx=ctx)))
        print("A5 stepwise:", out["suggestions"])
        _no_resting_offered(out)
    finally:
        sw.pool._client = saved  # pylint: disable=protected-access
        sw.pool.registry._entries.clear()  # pylint: disable=protected-access
        sw.pool._current.clear()  # pylint: disable=protected-access


def test_a5_the_tools_and_the_prompt_say_what_rests_on_sorry_is():
    """The docstrings the agent reads (and stepwise's prompt) say that a proof in
    rests_on_sorry is never to be pasted; none says that such a proof is in `suggestions`."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.stepwise import app as sw  # pylint: disable=import-outside-toplevel
    for doc_text in (lsp_app.isabelle_sledgehammer.__doc__, sw.sledgehammer.__doc__):
        assert "rests_on_sorry" in doc_text and "never" in doc_text.lower()
        assert "it is listed in" not in doc_text  # the old wording: listed among them
    prompt = sw.prove_theorem("lemma x: True")
    assert "rests_on_sorry" in prompt and "never" in prompt.lower()


# ---------------------------------------------------------------------------- C2, LSP side
# A job that the server (a memory error's suspension) or a DELETE is stopping shows `stopping:
# true` and an ETA of 0 until its steps have left the session (owner Q7); its status stays
# `running` meanwhile. The LSP's advice reads `stopping`: the job is ending; do not resubmit;
# poll until it is over.
def _stopping_body(status: str = "running", error=None) -> dict:
    return {"status": status, "stopping": status == "running", "n": 2, "done": 1, "filled": 1,
            "pass": 1,
            "results": [{"index": 3, "line": 2, "outcome": "proved", "method": "by simp"},
                        {"index": 5, "line": 4, "outcome": "pending", "method": None}],
            "patched_text": "theory T imports Main begin\nlemma a: True by simp\nend\n",
            "eta_s": {"typical": 0, "worst": 0}, "queue_position": -1, "parked": False,
            "error": error}


def test_c2_a_stopping_job_is_told_as_ending_not_as_running_on():
    """FILL3-2: the status said `running` with an ETA, and the LSP said "keeps running
    server-side (until max_total_s) ... isabelle_fill_cancel to stop it" next to "ended with an
    error". With `stopping`, the advice says the job is ending, not to resubmit or cancel
    again, and to poll until it is over; no ETA and no "keeps running"."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    body = _stopping_body(error="stopped by a memory error (a step ran out of memory)")
    out = fill_tools.shape(body, continuing=True)
    text = " ".join(out["advice"])
    print("C2 stopping:", out["advice"])
    assert out["stopping"] is True and out["continuing"] is True
    assert "is ending" in text and "isabelle_fill_status(file_path)" in text
    assert "Do not call isabelle_fill_sorries again" in text
    assert "keeps running server-side" not in text and "Remaining:" not in text
    assert "ended with an error" not in text and "stopped by a memory error" in text
    assert "will not be tried" in text and "[4]" in text  # the pending row


def test_c2_a_job_that_is_not_stopping_keeps_the_running_advice():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    body = {**_stopping_body(), "stopping": False, "eta_s": {"typical": 6.0, "worst": 35.0}}
    text = " ".join(fill_tools.shape(body, continuing=True)["advice"])
    assert "keeps running server-side" in text and "Remaining: typical 6.0 s" in text
    assert "is ending" not in text
    old = {k: v for k, v in body.items() if k != "stopping"}  # a server before C2
    assert "keeps running server-side" in " ".join(fill_tools.shape(old, True)["advice"])


class _StoppingFake(DocFake):
    """The file's fill job is stopping for ``polls`` status polls, then ends `error`."""

    def __init__(self, polls: int = 2):
        super().__init__()
        self.polls = polls

    async def fill_status(self, sid, lease_id=None):
        if self.polls > 0:
            self.polls -= 1
            return _stopping_body(error="stopped by a memory error")
        self.fill_state[sid] = "error"
        return _stopping_body("error", error="stopped by a memory error")

    async def fill_cancel(self, sid, lease_id=None):
        return {"cancelled": False, **_stopping_body(error="stopped by a memory error"),
                "state": "unknown", "retry": "check_state",
                "note": "the job's last step still runs"}


def test_c2_a_cancel_that_meets_a_stopping_job_keeps_following_it(tmp_path, doc):
    """isabelle_fill_cancel meets a job the server is stopping (its answer still says
    stopping): the advice says it is ending; the binding keeps following the job (a read is not
    served from the job's text, the file is not loaded under it) until a poll sees it over."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    from test_isolation_round2_mcp import _start_job  # pylint: disable=import-outside-toplevel
    pool, _ = doc
    fake = _StoppingFake(polls=0)
    pool._client = fake  # pylint: disable=protected-access
    f = _thy(tmp_path, "Stop")
    _start_job(pool, fake, f)
    out = _call(fill_tools.isabelle_fill_cancel(file_path=f))
    print("C2 cancel:", out["advice"])
    assert out["stopping"] is True and "is ending" in " ".join(out["advice"])
    binding = pool.peek_binding(f)
    assert binding.fill_job is True and binding.cached_text is None
    status = _call(fill_tools.isabelle_fill_status(file_path=f))
    assert status["status"] == "error" and status["continuing"] is False
    assert binding.fill_job is False


def test_c2_fill_sorries_polls_a_stopping_job_until_it_is_over(tmp_path, doc):
    """isabelle_fill_sorries keeps polling while the job is stopping, and answers once it is
    over (status error, the proof it found kept)."""
    from mcp_servers.lsp import app as lsp_app  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp.config import Config  # pylint: disable=import-outside-toplevel
    pool, _ = doc
    fake = _StoppingFake(polls=2)
    pool._client = fake  # pylint: disable=protected-access
    f = _thy(tmp_path, "StopPoll")
    _call(lsp_app.isabelle_open(file_path=f))
    saved = Config.FILL_POLL_S
    Config.FILL_POLL_S = 0.01
    try:
        out = _call(fill_tools.isabelle_fill_sorries(file_path=f, patience_s=30.0))
    finally:
        Config.FILL_POLL_S = saved
    print("C2 fill_sorries:", out["status"], out["advice"])
    assert out["status"] == "error" and out["continuing"] is False and fake.polls == 0
    assert out["results"][0]["outcome"] == "proved"


def test_c2_a_read_refused_during_a_stop_says_the_job_is_ending(tmp_path, doc):
    """A read that the job's split pass refuses (fill_in_flight): while the job is stopping,
    the advice says to poll until it is over (no "stop it with isabelle_fill_cancel")."""
    from mcp_servers.lsp.pool import fill_owns_document  # pylint: disable=import-outside-toplevel
    out = fill_owns_document({**_stopping_body(), "pass": 2}, "the split pass runs")
    print("C2 read:", out)
    assert out["fill"]["stopping"] is True
    text = " ".join(out["advice"])
    assert "is ending" in text and "isabelle_fill_cancel" not in text

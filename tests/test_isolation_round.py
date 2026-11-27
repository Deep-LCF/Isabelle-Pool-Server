"""The isolation and results round (reviewer's brief 2026-11-20, Parts A and B): one section per
item, each test failing before its fix. The fake is the reviewer's (verify J11): the real
``SessionManager``, the real routes through FastAPI's ``TestClient``, a real
``MemoryAwareSession`` whose backend calls are faked. No Isabelle, no server."""

from __future__ import annotations

import functools

import contextlib
import time
import uuid
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from server.app.api.v1.deps import get_heap_pool, get_session_manager
from server.app.main import app
from server.app.memory.prover_records import ProverEndState
from server.app.sessions.session_manager import SessionManager
from server.app.sessions.session_class import MemoryAwareSession
from tests.prover_fakes import prover_of

A_TEXT = 'lemma secret_of_A: "A" sorry\n'
B_TEXT = 'lemma b: "True" by simp\n'

SORRY_REPORT = {
    "success": True,
    "commands": [
        {"i": 2, "kind": "lemma", "line": 1, "node_line": 2,
         "range": {"start": {"line": 2, "col": 1}, "end": {"line": 2, "col": 22}}},
        {"i": 4, "kind": "sorry", "line": 1, "node_line": 2,
         "range": {"start": {"line": 2, "col": 24}, "end": {"line": 2, "col": 29}}},
    ],
}
NO_SORRY_REPORT = {"success": True, "commands": [SORRY_REPORT["commands"][0]]}


class _Backend:
    """Runs each call at once in the caller's thread; ``raw`` records the resets."""

    def __init__(self) -> None:
        self.resets = 0
        self.raw = type("Raw", (), {"reset": lambda _self: self._reset(),
                                    "current_thy_name_string": lambda _self: "T"})()

    def _reset(self) -> None:
        self.resets += 1

    def submit(self, fn: Any) -> Any:
        import concurrent.futures  # pylint: disable=import-outside-toplevel
        fut: Any = concurrent.futures.Future()
        try:
            fut.set_result(fn())
        except Exception as e:  # noqa: BLE001  pylint: disable=broad-exception-caught
            fut.set_exception(e)
        return fut

    def close(self) -> None:
        pass


def _session(sm: SessionManager) -> MemoryAwareSession:
    key = sm.build_dependency_key(["Main"], "HOL")
    s = MemoryAwareSession(session_id=uuid.uuid4(), session_theories=["Main"], loaded_theories=["Main"],
                           dependency_key=key, wrapper_theory=None, session_field="HOL",
                           backend=_Backend(), task_group="default")

    def load_document(text: str, *_a: Any, **_k: Any) -> Any:
        rep = SORRY_REPORT if "sorry" in text else NO_SORRY_REPORT
        s.last_chunk_report = {"report": rep, "execution_time": 0.01, "timestamp": time.time()}
        s.command_history.append({"type": "document_load", "command": text[:40], "success": True})
        return type("R", (), {"success": True, "error": None})()

    s.load_document = load_document  # type: ignore[method-assign]
    s.fill_queries.sledgehammer_at_command = lambda *a, **k: {  # type: ignore[method-assign]
        "found": True, "subgoals": 1, "results": ["Try this: by (simp add: A_private_fact) (1 ms)"]}
    s.prover.check_prover_dead = lambda *a, **k: False  # type: ignore[method-assign]
    s.prover.read_memory = lambda *a, **k: False  # type: ignore[method-assign]
    s.fill_queries.fill_check_at_command = lambda *a, **k: {"checked": True, "skip_proof": False, "oracles": [], "rests_on": [], "error": None}  # type: ignore[method-assign]  # FILL2-10
    with sm._lock:  # pylint: disable=protected-access
        sm._lru[s.session_id] = s  # pylint: disable=protected-access
    return s


@contextlib.asynccontextmanager
async def _no_lifespan(_app: Any) -> Any:
    yield


@pytest.fixture()
def world() -> Any:
    saved = app.router.lifespan_context
    app.router.lifespan_context = _no_lifespan
    sm = SessionManager()
    sm.memory_management_enabled = False
    sess = _session(sm)
    app.dependency_overrides[get_session_manager] = lambda: sm
    app.dependency_overrides[get_heap_pool] = lambda: object()
    try:
        yield sm, sess
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
        app.dependency_overrides.pop(get_heap_pool, None)
        app.router.lifespan_context = saved


def _acquire(client: TestClient, **extra: Any) -> Dict[str, Any]:
    r = client.post("/api/v1/sessions/acquire", json={"theories": ["Main"], "field": "HOL", **extra})
    assert r.status_code == 200, r.text
    return r.json()


def _fill_and_wait(client: TestClient, sid: str, lease: str, text: str) -> Dict[str, Any]:
    r = client.post(f"/api/v1/sessions/{sid}/fill_sorries",
                    json={"text": text, "try0_s": 0, "nitpick_s": 0, "split": False},
                    headers={"X-Lease-Id": lease})
    assert r.status_code == 202, r.text
    for _ in range(100):
        st = client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers={"X-Lease-Id": lease}).json()
        if st["status"] in ("done", "cancelled", "error"):
            return st
        time.sleep(0.05)
    raise AssertionError("job did not finish")


# --- A1 (J11): a fill job ends with its lease ------------------------------------------------


def test_a1_the_next_holder_never_reads_the_previous_holder_s_fill_job(world: Any) -> None:
    sm, sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid, lease_a = a["session_id"], a["lease_id"]
        assert sid == str(sess.session_id)
        st = _fill_and_wait(client, sid, lease_a, A_TEXT)
        assert st["status"] == "done" and "A_private_fact" in st["patched_text"]
        assert client.post(f"/api/v1/sessions/{sid}/release",
                           headers={"X-Lease-Id": lease_a}).status_code == 200
        assert sm.fill.fill_job(sid) is None  # forgotten with the lease

        b = _acquire(client)  # client B, the default reuse_dirty=True: the same session
        hb = {"X-Lease-Id": b["lease_id"]}
        assert b["session_id"] == sid and b["reused"] is True
        got = client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers=hb)
        assert got.status_code == 404 and got.json()["error"] == "no_fill_job"
        d = client.delete(f"/api/v1/sessions/{sid}/fill_sorries", headers=hb)
        assert d.status_code == 200 and d.json() == {"cancelled": False, "status": "none"}


def test_a1_a_post_with_no_sorry_forgets_the_older_job(world: Any) -> None:
    _sm, _sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid, h = a["session_id"], {"X-Lease-Id": a["lease_id"]}
        _fill_and_wait(client, sid, a["lease_id"], A_TEXT)
        p = client.post(f"/api/v1/sessions/{sid}/fill_sorries", json={"text": B_TEXT}, headers=h)
        assert p.status_code == 200 and p.json()["n"] == 0
        g = client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers=h)
        assert g.status_code == 404 and "secret_of_A" not in g.text


# --- A2 (J11b): the 404 session_gone gives the fill job to the holder's lease only -------------


def test_a2_session_gone_gives_the_fill_job_only_to_the_lease_that_held_it(world: Any) -> None:
    sm, sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid, lease_a = a["session_id"], a["lease_id"]
        assert any(e["session_id"] == sid for e in client.get("/api/v1/sessions").json()["sessions"])
        _fill_and_wait(client, sid, lease_a, A_TEXT)
        assert sm.discard_dead(sess.session_id, reason="prover_died") is True
        for path in (f"/api/v1/sessions/{sid}/fill_sorries", f"/api/v1/sessions/{sid}"):
            other = client.get(path, headers={"X-Lease-Id": "not-a-lease"})
            assert other.status_code == 404 and other.json()["error"] == "session_gone"
            assert "fill_job" not in other.json() and "A_private_fact" not in other.text
        own = client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers={"X-Lease-Id": lease_a})
        assert own.status_code == 404 and own.json()["error"] == "session_gone"
        assert "A_private_fact" in own.json()["fill_job"]["patched_text"]  # G18 kept for the holder
        assert lease_a not in str(sm.__dict__["_ended"])  # only a hash of the lease is kept


# --- A3 (J-N1, owner's option (a)): a used session that goes to a new lease starts clean ------


def _put_document(client: TestClient, sid: str, lease: str, text: str) -> Any:
    return client.put(f"/api/v1/sessions/{sid}/document", json={"text": text, "report": True},
                      headers={"X-Lease-Id": lease})


def test_a3_the_next_holder_sees_nothing_of_the_previous_holder(world: Any) -> None:
    sm, sess = world
    sess.save_checkpoint = lambda *a, **k: None  # type: ignore[method-assign]
    sess.checkpoints[1] = time.time()  # A's checkpoint
    sources: list = []

    def get_source() -> Any:  # the document as the backend holds it: A's text until a reset
        sources.append(sess.backend.resets)
        return "" if sess.backend.resets else "theory T imports Main begin\n" + A_TEXT

    sess.get_source = get_source  # type: ignore[method-assign]
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid, lease_a = a["session_id"], a["lease_id"]
        _fill_and_wait(client, sid, lease_a, A_TEXT)  # A's load, history, report and fill job
        assert sess.command_history and sess.last_chunk_report
        assert client.post(f"/api/v1/sessions/{sid}/release",
                           headers={"X-Lease-Id": lease_a}).status_code == 200

        b = _acquire(client)  # the default reuse_dirty=True gives B the same session
        hb = {"X-Lease-Id": b["lease_id"]}
        assert b["session_id"] == sid and b["reused"] is True
        h = client.get(f"/api/v1/sessions/{sid}/history", headers=hb)
        assert h.status_code == 200 and h.json()["history"] == []
        lr = client.get(f"/api/v1/sessions/{sid}/last_report", headers=hb)
        assert lr.status_code == 404 and "secret_of_A" not in lr.text
        info = client.get(f"/api/v1/sessions/{sid}", headers=hb).json()
        assert info["commands_executed"] == 0 and info["checkpoints"] == 0
        assert client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers=hb).status_code == 404
        src = client.get(f"/api/v1/sessions/{sid}/source", headers=hb)
        assert src.status_code == 200 and "secret_of_A" not in src.text  # reset before the read
        assert sess.backend.resets == 1 and sources == [1]
        client.get(f"/api/v1/sessions/{sid}/source", headers=hb)
        assert sess.backend.resets == 1  # owed once


def test_a3_a_load_as_the_first_call_resets_once(world: Any) -> None:
    """A whole-document load resets by itself: no second reset before it."""
    sm, sess = world
    loads: list = []

    def load_document(text: str, *_a: Any, **_k: Any) -> Any:  # the reset path of a real load
        from server.app.strict import strict_steps  # pylint: disable=import-outside-toplevel
        loads.append(sess.backend.resets)
        strict_steps.reset_document(sess, "the load's reset", unrun_safe=True)
        sess.last_chunk_report = {"report": NO_SORRY_REPORT, "execution_time": 0.0, "timestamp": 0.0}
        return type("R", (), {"success": True, "error": None, "output": ""})()

    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid = a["session_id"]
        _fill_and_wait(client, sid, a["lease_id"], A_TEXT)
        assert client.post(f"/api/v1/sessions/{sid}/release",
                           headers={"X-Lease-Id": a["lease_id"]}).status_code == 200
        b = _acquire(client)
        sess.load_document = load_document  # type: ignore[method-assign]
        r = _put_document(client, sid, b["lease_id"], "theory T imports Main begin\n" + B_TEXT)
        assert r.status_code == 200, r.text
        assert loads == [0] and sess.backend.resets == 1  # the load's own reset, not two


def test_a3_reuse_dirty_false_still_skips_a_used_session(world: Any) -> None:
    sm, _sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid = a["session_id"]
        client.get(f"/api/v1/sessions/{sid}/history", headers={"X-Lease-Id": a["lease_id"]})
        assert client.post(f"/api/v1/sessions/{sid}/release",
                           headers={"X-Lease-Id": a["lease_id"]}).status_code == 200
    with sm._lock:  # pylint: disable=protected-access
        assert sm._find_and_lease_session_locked(  # pylint: disable=protected-access
            lease_id="B", theories=["Main"], field="HOL", reuse_dirty=False) is None


# --- A4 (J-N2): every session end prunes the fill registry ------------------------------------


def test_a4_a_gateway_restart_prunes_the_fill_registry(world: Any) -> None:
    """A gateway restart ends every session, leased ones included: their jobs went nowhere."""
    sm, sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid = a["session_id"]
        _fill_and_wait(client, sid, a["lease_id"], A_TEXT)  # still leased: no release
        assert sm.fill.fill_job(sid) is not None
        sm.gateway_life.recover_locked()  # pylint: disable=protected-access
        assert sess.session_id not in sm._lru  # pylint: disable=protected-access
        assert sm.fill.fill_job(sid) is None


def test_a4_an_eviction_prunes_the_fill_registry(world: Any) -> None:
    """The reviewer's case: a job left in the registry when the session left the pool by an
    eviction (here the lease ended without the manager's release, as no path does today)."""
    sm, sess = world
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid = a["session_id"]
        _fill_and_wait(client, sid, a["lease_id"], A_TEXT)
    sess.release_lease()
    from server.app.memory import memory_plan  # noqa: PLC0415
    memory_plan.close_one(sm, sess.session_id, "evicted (test)", "memory")  # the relief's close
    assert sess.session_id not in sm._lru  # pylint: disable=protected-access
    assert sm.fill.fill_job(sid) is None


# --- B5 (J1–J4): the fill status says what happened -------------------------------------------
# The reviewer's minimal manager (a real FillJobs + the real tier-aware slots) and a fake session
# whose probe, hammer and load answer from tables.

import asyncio  # noqa: E402
import threading  # noqa: E402
from typing import Callable, List, Optional  # noqa: E402

from server.app.fill import fill_sorries as fs  # noqa: E402
from server.app.smallstep import session_ops  # noqa: E402
from server.app.automation.sledgehammer_slots import SledgehammerSlots  # noqa: E402
from server.app.memory.atp_attribution import AtpAttribution  # noqa: E402
from server.app.memory.memory_policy import MemoryPolicy  # noqa: E402


def _cmd(i: int, kind: str, line: int, col: int = 1) -> Dict[str, Any]:
    return {"i": i, "kind": kind, "line": line, "node_line": line + 1, "status": "ok",
            "range": {"start": {"line": line + 1, "col": col}, "end": {"line": line + 1, "col": col + 5}}}


ATOM = {"ok": True, "subgoals": 1, "goal": "A", "shape": "atom", "split": 1, "try0": ""}
CONJ = {"ok": True, "subgoals": 1, "goal": "C & D", "shape": "conj", "split": 2, "try0": ""}


class _FSess:
    prover = functools.cached_property(prover_of)  # its prover's memory (tests/prover_fakes.py)
    fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake
    def __init__(self, probes: Optional[Dict[Any, Dict[str, Any]]] = None,
                 hammer: Optional[Callable[["_FSess", int, int, bool], Any]] = None,
                 reload_report: Optional[Dict[str, Any]] = None) -> None:
        self.session_id = uuid.uuid4()
        self.theories: List[str] = []
        self.field = "HOL"
        self.active = 0
        self.last_chunk_report: Optional[Dict[str, Any]] = None
        self.probes = probes or {}
        self.hammer = hammer or (lambda s, i, g, isar: {"found": True, "subgoals": 1,
                                                         "results": ["Try this: by simp (1 ms)"]})
        self.reload_report = reload_report or {"success": True, "commands": []}
        self.loads: List[float] = []
        self.calls: List[tuple] = []
        self.pass2 = False
        self.sledgehammer_peak_bytes = 0
        self.prover_end_state = ProverEndState()  # the prover's end state, as a session keeps it

    def _acquire_request(self) -> None:
        self.active += 1

    def _release_request(self) -> None:
        self.active -= 1

    def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
        pass

    @property
    def in_use(self) -> bool:
        return self.active > 0

    def update_activity(self) -> None:
        pass

    def fill_probe_at_command(self, index: int, subgoal: int, try0_s: int, nitpick_s: int) -> Any:
        return self.probes.get(("p2", index) if self.pass2 else index, ATOM)

    def sledgehammer_at_command(self, index: int, subgoal: int, timeout_s: int, max_proofs: int,
                                provers: str, isar: bool = False) -> Any:
        self.calls.append((time.time(), index, subgoal, self.pass2))
        return self.hammer(self, index, subgoal, isar)

    def fill_check_at_command(self, index: int, text: str, check_s: int) -> Any:  # FILL2-10
        return {"checked": True, "skip_proof": False, "oracles": [], "rests_on": [], "error": None}

    def load_document(self, text: str, *_a: Any, **_k: Any) -> Any:
        self.loads.append(time.time())
        self.pass2 = True
        self.last_chunk_report = {"report": self.reload_report}
        return type("R", (), {"success": True, "error": None})()


class _Monitor:
    last_state = "ok"
    last_snapshot = None

    def read(self) -> None:  # the slots' fresh reading (the memory round): never critical here
        return None

    def state_for(self, _snap: Any) -> str:
        return "ok"


class _FMgr:
    gateway = None  # the pool's gateway JVM: none in this fake

    def __init__(self, n_slots: int = 2) -> None:
        self.memory = _Monitor()
        self.memory_management_enabled = True
        self.slots = SledgehammerSlots(self, n_slots)
        self.atp = AtpAttribution(self)  # no gateway: no solver is sampled
        self.memory_policy = MemoryPolicy(self)  # the pool's memory policy, with these facts
        self.memory_policy.memory_facts = self.memory_facts
        self.fill = fs.FillJobs(self)  # the pool's fill job registry over this fake

    def prover_pids(self) -> List[int]:
        return []

    def memory_facts(self, snap: Any = None) -> Dict[str, Any]:
        return {"state": "ok", "retry_after_s": 5}

    def discard_dead(self, sid: Any, reason: str = "prover_died") -> bool:
        return True


class FakeClock:
    """``time.time`` that moves only when a fake advances it (round 2 fixes E3): a deadline test
    then gives the same answer however loaded the machine is, since the job, its threads and the
    fakes read this clock. Use it as a context manager around ``asyncio.run``; ``sync(job)`` sets
    now to the job's ``created_at`` (``FillJob``'s default factory holds the real ``time.time``),
    before the job's task first runs."""

    def __init__(self) -> None:
        self.now = 0.0
        self._real: Any = None
        self._lock = threading.Lock()

    def time(self) -> float:
        with self._lock:
            return self.now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += seconds

    def sync(self, job: Any) -> Any:
        with self._lock:
            self.now = float(job.created_at)
        return job

    def __enter__(self) -> "FakeClock":
        self._real = time.time
        self.now = self._real()
        time.time = self.time  # type: ignore[assignment]
        return self

    def __exit__(self, *exc: Any) -> None:
        time.time = self._real  # type: ignore[assignment]


def _start(mgr: _FMgr, sess: _FSess, text: str, cmds: List[Dict[str, Any]], **kw: Any) -> fs.FillJob:
    args: Dict[str, Any] = dict(timeout_s=5, max_total_s=60, provers="", try0_s=0, nitpick_s=0,
                                split=False)
    args.update(kw)
    return mgr.fill.start_fill(sess, text=text, commands=cmds, **args)


THREE = 'lemma a: "A" sorry\nlemma b: "B" sorry\nlemma c: "C" sorry\n'
THREE_CMDS = [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, 14), _cmd(2, "lemma", 2), _cmd(3, "sorry", 2, 14),
              _cmd(4, "lemma", 3), _cmd(5, "sorry", 3, 14)]


def test_b5_j1_a_cancel_gives_every_untried_row_a_reason_and_keeps_the_step_s_proof() -> None:
    def slow(s: _FSess, i: int, g: int, isar: bool) -> Any:
        time.sleep(0.3)
        return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}

    async def go() -> Any:
        mgr, sess = _FMgr(), _FSess(hammer=slow)
        job = _start(mgr, sess, THREE, THREE_CMDS)
        await asyncio.sleep(0.1)  # the first step runs now
        assert sess.in_use
        cancelled = await mgr.fill.cancel_job(sess.session_id, sess)  # returns once the step ended
        return cancelled, job.to_dict(), sess

    cancelled, body, sess = asyncio.run(go())
    rows = [(r["outcome"], r["reason"], r["method"]) for r in body["results"]]
    assert cancelled is True and body["status"] == "cancelled" and len(sess.calls) == 1
    assert rows[0] == ("proved", None, "by simp")  # the step in flight: its proof is kept
    assert rows[1:] == [("skipped", "cancelled before this sorry was tried", None)] * 2
    assert "by simp" in body["patched_text"]


def test_b5_j2_a_target_skipped_for_its_budget_is_never_split() -> None:
    async def go() -> Any:
        mgr, sess = _FMgr(n_slots=1), _FSess(probes={0: CONJ})
        mgr.slots.running = 1  # every slot held by others: the step waits until max_total_s
        job = _start(mgr, sess, 'lemma a: "C & D" sorry\n', [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, 18)],
                     max_total_s=0.5, try0_s=1, split=True)
        while job.status not in ("done", "cancelled", "error"):
            await asyncio.sleep(0.05)
        return job, sess

    job, sess = asyncio.run(go())
    row = job.to_dict()["results"][0]
    assert not sess.loads  # no split pass, so no reload after the budget
    assert row["outcome"] == "skipped" and row["stage"] != "split"
    assert str(row["reason"]).startswith("max_total_s")


TWO = 'lemma a: "C & D"\n  sorry\nlemma b: "B"\n  sorry\n'
TWO_CMDS = [_cmd(0, "lemma", 1), _cmd(1, "sorry", 2, 3), _cmd(2, "lemma", 3), _cmd(3, "sorry", 4, 3)]
RELOAD = {"success": True, "commands": [
    _cmd(0, "lemma", 1), _cmd(1, "apply", 2), _cmd(2, "subgoal", 3), _cmd(3, "sorry", 3, 11),
    _cmd(4, "subgoal", 4), _cmd(5, "sorry", 4, 11), _cmd(6, "done", 5), _cmd(7, "lemma", 6), _cmd(8, "by", 7)]}


def test_b5_j3_j4_pass_two_status_text_and_the_leaf_verdicts() -> None:
    false_leaf = {"ok": True, "subgoals": 1, "goal": "D", "shape": "atom", "split": 1, "try0": "",
                  "nitpick": "genuine: x = 0"}

    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        if not s.pass2:
            if i == 0:
                return {"found": True, "subgoals": 1, "results": ["No proof found"]}
            return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}
        time.sleep(0.5)  # leaf 1: slow, so the status can be read meanwhile
        return {"found": True, "subgoals": 1, "results": ["Try this: by auto (1 ms)"]}

    async def go() -> Any:
        mgr = _FMgr()
        sess = _FSess(probes={0: CONJ, ("p2", 4): false_leaf}, hammer=hammer, reload_report=RELOAD)
        job = _start(mgr, sess, TWO, TWO_CMDS, try0_s=1, nitpick_s=1, split=True)
        mid = None
        while job.status not in ("done", "cancelled", "error"):
            if sess.pass2 and sess.calls and sess.calls[-1][3] and mid is None:
                mid = job.to_dict()
            await asyncio.sleep(0.05)
        return job, mid

    job, mid = asyncio.run(go())
    final = job.to_dict()
    assert mid is not None
    assert "subgoal by simp" not in mid["patched_text"]  # no other target's proof on a leaf (J3)
    assert "lemma b: \"B\"\n  by simp" in mid["patched_text"] and "subgoal sorry" in mid["patched_text"]
    assert mid["current"] < mid["n"] and mid.get("pass") == 2  # J4
    split_row = final["results"][0]
    assert split_row["outcome"] == "split" and split_row["split"] == {"k": 2, "proved": 1}
    leaves = split_row["leaves"]  # J4: the leaf verdicts, the false one included
    assert [(lf["leaf"], lf["outcome"]) for lf in leaves] == [(1, "proved"), (2, "false")]
    assert "genuine" in str(leaves[1]["reason"]) and leaves[0]["method"] == "by auto"


def test_b5_j4_current_stays_in_the_target_range_in_pass_two() -> None:
    conj3 = {"ok": True, "subgoals": 1, "goal": "C & D & E", "shape": "conj", "split": 3, "try0": ""}
    reload3 = {"success": True, "commands": [
        _cmd(0, "lemma", 1), _cmd(1, "apply", 2), _cmd(2, "subgoal", 3), _cmd(3, "sorry", 3, 11),
        _cmd(4, "subgoal", 4), _cmd(5, "sorry", 4, 11), _cmd(6, "subgoal", 5), _cmd(7, "sorry", 5, 11),
        _cmd(8, "done", 6)]}

    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        if s.pass2:
            time.sleep(0.2)
        return {"found": True, "subgoals": 1, "results": ["No proof found"]}

    async def go() -> Any:
        mgr = _FMgr()
        sess = _FSess(probes={0: conj3}, hammer=hammer, reload_report=reload3)
        job = _start(mgr, sess, 'lemma a: "C & D & E"\n  sorry\n', [_cmd(0, "lemma", 1), _cmd(1, "sorry", 2, 3)],
                     try0_s=1, split=True)
        seen = set()
        while job.status not in ("done", "cancelled", "error"):
            d = job.to_dict()
            seen.add((d["n"], d["current"], d.get("pass")))
            await asyncio.sleep(0.03)
        return seen

    seen = asyncio.run(go())
    assert all(cur < n for n, cur, _p in seen)
    assert any(p == 2 for _n, _c, p in seen)


# --- B6 (J10): nothing changes the document under a running fill job --------------------------


def test_b6_a_call_that_changes_the_document_is_refused_while_a_fill_job_runs(world: Any) -> None:
    sm, sess = world
    loads: list = []
    plain_load = sess.load_document

    def load_document(text: str, *a: Any, **k: Any) -> Any:
        loads.append(text)
        return plain_load(text, *a, **k)

    def slow_hammer(*_a: Any, **_k: Any) -> Any:
        time.sleep(0.4)
        return {"found": True, "subgoals": 1, "results": ["Try this: by simp (1 ms)"]}

    sess.load_document = load_document  # type: ignore[method-assign]
    sess.fill_queries.sledgehammer_at_command = slow_hammer  # type: ignore[method-assign]
    with TestClient(app, raise_server_exceptions=False) as client:
        a = _acquire(client)
        sid, h = a["session_id"], {"X-Lease-Id": a["lease_id"]}
        r = client.post(f"/api/v1/sessions/{sid}/fill_sorries",
                        json={"text": A_TEXT, "try0_s": 0, "nitpick_s": 0, "split": False}, headers=h)
        assert r.status_code == 202, r.text
        put = _put_document(client, sid, a["lease_id"], "theory T imports Main begin\n" + B_TEXT)
        assert put.status_code == 409 and put.json()["error"] == "fill_in_flight", put.text
        assert put.json()["state"] == "unchanged" and put.json()["retry"] == "after_seconds"
        step = client.post(f"/api/v1/sessions/{sid}/commands", json={"command": "lemma x: True"},
                           headers=h)
        assert step.status_code == 409 and step.json()["error"] == "fill_in_flight"
        assert client.get(f"/api/v1/sessions/{sid}/history", headers=h).status_code == 200  # a read
        assert loads == [A_TEXT]  # only the job's own load reached the document
        for _ in range(100):
            if client.get(f"/api/v1/sessions/{sid}/fill_sorries", headers=h).json()["status"] == "done":
                break
            time.sleep(0.05)
        after = _put_document(client, sid, a["lease_id"], "theory T imports Main begin\n" + B_TEXT)
        assert after.status_code != 409  # the job ended: the document is the client's again


# --- B7 (J12): max_total_s is kept ------------------------------------------------------------


def test_b7_no_step_starts_after_max_total_s() -> None:
    """The reviewer's case: a target with three subgoals, 0.3 s per step, a 0.4 s budget. On a
    fake clock (round 2 fixes E3): each step takes 0.3 s of it, nothing else takes any."""
    three = {"ok": True, "subgoals": 3, "goal": "A", "shape": "atom", "split": 1, "try0": ""}
    clock = FakeClock()

    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        clock.advance(0.3)
        return {"found": True, "subgoals": 3, "results": ["Try this: by simp (1 ms)"]}

    async def go() -> Any:
        mgr, sess = _FMgr(), _FSess(probes={0: three}, hammer=hammer)
        job = clock.sync(_start(mgr, sess, 'lemma a: "A" sorry\n',
                                [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, 14)], max_total_s=0.4, try0_s=1))
        while job.status not in ("done", "cancelled", "error"):
            await asyncio.sleep(0.02)
        return job, sess

    with clock:
        job, sess = asyncio.run(go())
    deadline = job.created_at + job.max_total_s
    assert not [t for t, *_ in sess.calls if t > deadline]  # no step started after the budget
    assert len(sess.calls) == 2  # the steps at 0.0 s and 0.3 s; the third (0.6 s) never started
    assert job.finished_at - job.created_at < job.max_total_s + 0.35  # at most the step in flight
    row = job.to_dict()["results"][0]
    assert row["outcome"] == "partial" and "max_total_s" in str(row["reason"])


def test_b7_no_split_reload_after_max_total_s() -> None:
    """A split target whose hammer step ends after the budget: no reload, the hammer's verdict.
    On a fake clock (round 2 fixes E3): the step takes 0.5 s of it."""
    clock = FakeClock()

    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        clock.advance(0.5)
        return {"found": True, "subgoals": 1, "results": ["No proof found"]}

    async def go() -> Any:
        mgr, sess = _FMgr(), _FSess(probes={0: CONJ}, hammer=hammer)
        job = clock.sync(_start(mgr, sess, 'lemma a: "C & D"\n  sorry\n',
                                [_cmd(0, "lemma", 1), _cmd(1, "sorry", 2, 3)],
                                max_total_s=0.3, try0_s=1, split=True))
        while job.status not in ("done", "cancelled", "error"):
            await asyncio.sleep(0.02)
        return job, sess

    with clock:
        job, sess = asyncio.run(go())
    assert len(sess.calls) == 1  # the hammer step started (before the budget ran out)
    assert not sess.loads  # the split pass's reload never started
    row = job.to_dict()["results"][0]
    assert row["outcome"] == "none" and row["stage"] == "sledgehammer"
    assert "max_total_s" in str(row["reason"])


# --- B2 (M-N3): an arbiter failure is no verdict, not "unsolved" ------------------------------

import importlib.util  # noqa: E402
import json  # noqa: E402
from pathlib import Path  # noqa: E402

_MCP_CMP = Path(__file__).resolve().parents[1] / "evaluation" / "MCP-comparison"


def test_b2_an_arbiter_failure_is_left_out_of_pass_at_1(monkeypatch: Any, tmp_path: Path,
                                                         capsys: Any) -> None:
    monkeypatch.syspath_prepend(str(_MCP_CMP))
    from common import arbiter  # pylint: disable=import-outside-toplevel
    from common.metrics import AttemptResult  # pylint: disable=import-outside-toplevel
    from common.problems import Problem  # pylint: disable=import-outside-toplevel

    class _Refused:
        def raise_for_status(self) -> None:
            raise RuntimeError("Server error '503 Service Unavailable'")  # httpx raises so

    class _Client:
        def __init__(self, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def verify_bigstep_text(self, **kw: Any) -> Any:
            return _Refused()

    monkeypatch.setattr(arbiter, "PoolAsyncClient", _Client)
    final = tmp_path / "P.thy"
    final.write_text('theory P imports Main begin\ntheorem t: "True" by simp\nend\n', encoding="utf-8")
    problem = Problem(name="P", theorem_name="t", imports=["Main"], statement='"True"',
                      full_text="", path=final)
    verdict = asyncio.run(arbiter.check(problem, final, gym_url="http://x"))
    failed = AttemptResult(system="isabelle_pool_server", problem="P", repeat=0)
    arbiter.record_verdict(failed, verdict)
    assert failed.arbiter_solved is False and failed.arbiter_no_verdict is True

    solved = AttemptResult(system="isabelle_pool_server", problem="P", repeat=1)
    arbiter.record_verdict(solved, {"solved": True, "ml_mode": "permissive"})
    assert solved.arbiter_no_verdict is False
    runs = tmp_path / "runs" / "isabelle_pool_server"
    runs.mkdir(parents=True)
    (runs / "results.jsonl").write_text(failed.to_json() + "\n" + solved.to_json() + "\n")
    spec = importlib.util.spec_from_file_location("mcp_cmp_analyze_b2", _MCP_CMP / "analyze.py")
    analyze = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(analyze)  # type: ignore[union-attr]
    analyze.summarize(tmp_path / "runs")
    out = capsys.readouterr().out
    row = next(l for l in out.splitlines() if l.startswith("| isabelle_pool_server |"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[2:6] == ["2", "1", "1.00", "1"]  # attempts, no verdict, pass@1, solved
    assert "P: isabelle_pool_server/.=1/1" in out
    assert "no verdict" in out

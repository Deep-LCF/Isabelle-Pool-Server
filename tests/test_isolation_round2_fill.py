"""The follow-up round to the isolation and results round (reviewer's brief 2026-11-20,
``BUILDER_BRIEF_ISOLATION_ROUND2.md``), Part C: the fill job's time limit and status. The tests
are the reviewer's scratch tests (``reaudit_FILL/test_fill_reaudit.py``) with their assertions
inverted, plus the pins of FILL-9; the fakes are the previous round's (``tests/test_isolation_round.py``,
B5 section: ``FillJobMixin`` with the real tier-aware slots, a fake session that answers from
tables). No Isabelle, no server."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Dict, List

from server.app.smallstep import session_ops
from tests import test_isolation_round as tir

_cmd, _FSess, _FMgr, _start, CONJ, ATOM = tir._cmd, tir._FSess, tir._FMgr, tir._start, tir.CONJ, tir.ATOM  # pylint: disable=protected-access
FakeClock = tir.FakeClock  # the deadline tests run on it (round 2 fixes E3)

TWO = tir.TWO            # 'lemma a: "C & D"\n  sorry\nlemma b: "B"\n  sorry\n'
TWO_CMDS = tir.TWO_CMDS
RELOAD = tir.RELOAD      # the split pass's report: leaves hosted at 2 and 4, lemma b proved

ONE = 'lemma a: "C & D"\n  sorry\n'
ONE_CMDS = [_cmd(0, "lemma", 1), _cmd(1, "sorry", 2, 3)]
RELOAD_ONE = {"success": True, "commands": [
    _cmd(0, "lemma", 1), _cmd(1, "apply", 2), _cmd(2, "subgoal", 3), _cmd(3, "sorry", 3, 11),
    _cmd(4, "subgoal", 4), _cmd(5, "sorry", 4, 11), _cmd(6, "done", 5)]}
CONJ3 = {"ok": True, "subgoals": 1, "goal": "C & D & E", "shape": "conj", "split": 3, "try0": ""}
ONE3 = 'lemma a: "C & D & E"\n  sorry\n'
RELOAD3 = {"success": True, "commands": [
    _cmd(0, "lemma", 1), _cmd(1, "apply", 2), _cmd(2, "subgoal", 3), _cmd(3, "sorry", 3, 11),
    _cmd(4, "subgoal", 4), _cmd(5, "sorry", 4, 11), _cmd(6, "subgoal", 5), _cmd(7, "sorry", 5, 11),
    _cmd(8, "done", 6)]}
NONE = {"found": True, "subgoals": 1, "results": ["No proof found"]}


async def _until_over(job: Any, limit: float = 20.0) -> None:
    """Until the job ends; a job that never ends fails the test (re-audit FILL3-5), not hangs it.
    The limit is real time (``time.monotonic``, which no fake clock replaces)."""
    t0 = time.monotonic()
    while job.status not in ("done", "cancelled", "error"):
        if time.monotonic() - t0 > limit:
            raise AssertionError(f"the job did not end in {limit:g} s: {job.status}")
        await asyncio.sleep(0.02)


async def _waits_for_the_lock(sess: Any) -> None:
    """Until an operation is queued for the session's lock (its check before the wait passed)."""
    lock = session_ops.op_lock(sess)
    t0 = time.monotonic()
    while not any(not w.done() for w in (lock._waiters or ())):  # pylint: disable=protected-access
        if time.monotonic() - t0 > 5:
            raise AssertionError("no operation waited for the session")
        await asyncio.sleep(0.002)


def _leaves(row: Dict[str, Any]) -> List[Any]:
    return [(lf["leaf"], lf["outcome"], lf["method"], lf["reason"]) for lf in row.get("leaves") or []]


# --- C1 (FILL-3): no parallel helper is acquired or loaded after max_total_s -------------------


def _helpers_world(clock: Any, starts: List[float], load_budgets: List[float],
                   released: List[Any]) -> Any:
    """parallel=4: each helper session takes 0.3 s of the fake clock to acquire."""

    class _Sib(_FSess):
        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            load_budgets.append(float(a[2]))  # the helper load's own timeout
            return super().load_document(text, *a, **k)

    class _Mgr(_FMgr):
        async def acquire_session(self, **kw: Any) -> Any:
            starts.append(time.time())
            clock.advance(0.3)  # a new session's prover start, scaled down
            await asyncio.sleep(0)
            sib = _Sib(reload_report={"success": True, "commands": tir.THREE_CMDS})
            return sib, False, uuid.uuid4().hex[:12]

        def release_session(self, sid: Any, lease: str) -> None:
            released.append(sid)

    async def go() -> Any:
        mgr, sess = _Mgr(n_slots=4), _FSess()
        job = clock.sync(_start(mgr, sess, tir.THREE, tir.THREE_CMDS, parallel=4, max_total_s=0.4))
        await _until_over(job)
        return job

    with clock:
        return asyncio.run(go())


def test_c1_no_helper_is_acquired_after_max_total_s() -> None:
    """parallel=4: each helper session takes 0.3 s to acquire; max_total_s 0.4. On a fake clock
    (round 2 fixes E3): only the acquires take time."""
    starts: List[float] = []
    load_budgets: List[float] = []
    clock = FakeClock()
    job = _helpers_world(clock, starts, load_budgets, [])
    deadline = job.created_at + job.max_total_s
    late = [round(t - deadline, 2) for t in starts if t > deadline]
    wall = job.finished_at - job.created_at
    print("\nC1 helper acquires after the deadline:", late, "| wall", round(wall, 2),
          "| helper load budgets:", [round(b, 2) for b in load_budgets])
    assert not late  # no acquire starts after the deadline
    assert len(starts) == 2  # at 0.0 s and 0.3 s; the next one (0.6 s) never started
    assert wall < job.max_total_s + 0.3  # at most the acquire in flight runs past it
    assert load_budgets and all(b <= job.max_total_s for b in load_budgets)  # bounded by what is left


def test_c1c_a_helper_acquired_with_no_time_left_goes_back_unloaded() -> None:
    """The second helper's acquire ends at 0.6 s, past max_total_s (0.4 s): it gets no load with
    a time limit of zero or less; it goes back unloaded (re-audit FILL-3; round 2 fixes E2,
    the reviewer's mutant C1c)."""
    starts: List[float] = []
    load_budgets: List[float] = []
    released: List[Any] = []
    clock = FakeClock()
    job = _helpers_world(clock, starts, load_budgets, released)
    print("\nC1c helper load budgets:", load_budgets, "| released:", len(released))
    assert [round(b, 3) for b in load_budgets] == [0.1]  # the first helper: the 0.1 s left
    assert all(b > 0 for b in load_budgets)  # never a load with no time left
    assert len(released) == 2  # the unloaded one at once, the loaded one when the job ends


# --- C2 (FILL-2): work that max_total_s cuts never reads as tried and failed -------------------


def test_c2_a_deadline_mid_pass_two_names_the_untried_leaf() -> None:
    """Leaf 1's step outlasts max_total_s; leaf 2 is never tried. On a fake clock (round 2
    fixes E3): leaf 1's step takes 0.4 s of it, nothing else takes any."""
    clock = FakeClock()

    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        if s.pass2:
            clock.advance(0.4)
        return NONE

    async def go() -> Any:
        mgr = _FMgr()
        sess = _FSess(probes={0: CONJ}, hammer=hammer, reload_report=RELOAD_ONE)
        job = clock.sync(_start(mgr, sess, ONE, ONE_CMDS, try0_s=1, split=True, max_total_s=0.3))
        await _until_over(job)
        return job.to_dict(), sess

    with clock:
        body, sess = asyncio.run(go())
    row = body["results"][0]
    leaf_calls = [c for c in sess.calls if c[3]]
    print("\nC2 row:", row["outcome"], row["stage"], repr(row["reason"]), "| leaves:", _leaves(row))
    assert len(leaf_calls) == 1  # leaf 2 was never tried
    assert "none proved" not in str(row["reason"]) or "not tried" in str(row["reason"])
    assert "max_total_s" in str(row["reason"])  # the LSP's budget advice keys on it
    assert _leaves(row)[1][:3] == (2, "skipped", None) and "max_total_s" in str(_leaves(row)[1][3])
    assert "subgoal sorry" not in body["patched_text"]  # no proved leaf: the skeleton is reverted


def test_c2_an_isar_retry_skipped_by_the_deadline_says_so() -> None:
    """A prover found a proof that did not reconstruct; the isar retry would start after
    max_total_s, so it is skipped: the row says why (atom goal: no split). On a fake clock
    (round 2 fixes E3): the step takes 0.4 s of it."""
    clock = FakeClock()

    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        clock.advance(0.4)
        return {"found": True, "subgoals": 1,
                "results": ["e: found a proof, but it could not be reconstructed"]}

    async def go() -> Any:
        mgr, sess = _FMgr(), _FSess(probes={0: ATOM}, hammer=hammer)
        job = clock.sync(_start(mgr, sess, 'lemma a: "A" sorry\n',
                                [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, 14)],
                                max_total_s=0.3, try0_s=1, isar=True))
        await _until_over(job)
        return job, sess

    with clock:
        job, sess = asyncio.run(go())
    row = job.to_dict()["results"][0]
    print("\nC2 isar: calls", [c[1:] for c in sess.calls], "row:", row["outcome"], repr(row["reason"]))
    assert len(sess.calls) == 1  # the isar retry never ran
    assert row["outcome"] == "none" and "max_total_s" in str(row["reason"]) and "isar" in str(row["reason"])


def test_c2_the_lsp_advises_calling_again_for_work_the_budget_cut() -> None:
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    tried = {"tried": True, "cut_by": None}  # C3 (fifth round)
    body = {"status": "done", "n": 3, "done": 3, "filled": 1, "patched_text": "…", "results": [
        {"line": 2, "outcome": "proved", "method": "by simp", "reason": None, **tried},
        {"line": 5, "outcome": "none", "method": None, "stage": "split",
         "reason": "split into 2 leaves: 1 tried, none proved; 1 not tried (max_total_s ran out)",
         **tried, "cut_by": "max_total_s"},  # the field the LSP reads, not the reason's words
        {"line": 8, "outcome": "none", "method": None, "reason": None, **tried},
    ]}
    advice = " ".join(fill_tools.shape(body, continuing=False)["advice"])
    print("\nC2 LSP advice:", advice)
    assert "prove by hand): line(s) [8]" in advice  # only the row that was tried and failed
    assert "part of the work on line(s) [5]" in advice and "isabelle_fill_sorries again" in advice


# --- C3 (FILL-4): the probe and the reload check the deadline once they hold the lock ---------


def test_c3_a_probe_that_waited_for_the_lock_past_the_deadline_does_not_run() -> None:
    """Another operation of the lease holds the session from before the deadline to after it. On
    the fake clock (second fix round C3, FILL3-5): the probe passes its check before the wait,
    the clock passes the deadline while it waits, so the check under the lock refuses it (C3a)."""
    probe_starts: List[float] = []
    clock = FakeClock()

    class _Sess(_FSess):
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake
        def fill_probe_at_command(self, *a: Any) -> Any:
            probe_starts.append(time.time())
            return super().fill_probe_at_command(*a)

    async def go() -> Any:
        mgr, sess = _FMgr(), _Sess()
        lock = session_ops.op_lock(sess)
        await lock.acquire()  # e.g. an interactive /sledgehammer of the same lease
        job = clock.sync(_start(mgr, sess, 'lemma a: "A" sorry\n', [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, 14)],
                                max_total_s=0.3, try0_s=1))
        await _waits_for_the_lock(sess)  # the probe's first check passed
        clock.advance(0.5)
        lock.release()
        await _until_over(job)
        return job, sess

    with clock:
        job, sess = asyncio.run(go())
    row = job.results[0]
    print("\nC3 probe starts:", probe_starts, "| hammer steps:", len(sess.calls), "| row:",
          row.outcome, row.reason)
    assert not probe_starts and not sess.calls
    assert row.outcome == "skipped" and "max_total_s" in str(row.reason)


def test_c3_a_reload_that_waited_for_the_lock_past_the_deadline_does_not_run() -> None:
    """Pass 1 ends before the deadline; another operation holds the session until after it.
    On a fake clock (round 2 fixes E3): pass 1's step takes 0.25 s of it, and the clock passes
    the deadline only once the reload waits for the lock, so the check under the lock is the
    one that refuses it (not the check before the wait). The refused reload loaded nothing, so
    ``pass`` reads 1 again (``split_started`` undone; round 2 fixes E2, the reviewer's mutant P2)."""
    import threading  # pylint: disable=import-outside-toplevel
    clock = FakeClock()
    queued = threading.Event()

    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        queued.wait(5)  # the other operation is queued for the session before this step ends
        clock.advance(0.25)
        return NONE

    async def go() -> Any:
        mgr = _FMgr()
        sess = _FSess(probes={0: CONJ}, hammer=hammer, reload_report=RELOAD_ONE)
        job = clock.sync(_start(mgr, sess, ONE, ONE_CMDS, try0_s=1, split=True, max_total_s=0.4))
        for _ in range(1000):  # pass 1's step runs
            if sess.calls:
                break
            await asyncio.sleep(0.005)
        lock = session_ops.op_lock(sess)
        ours = asyncio.ensure_future(lock.acquire())  # queued behind the step (FIFO)
        for _ in range(5):
            await asyncio.sleep(0)
        queued.set()
        await ours  # the step has ended; the reload asks for the session next
        for _ in range(2000):  # until the reload waits for the lock, its first check passed
            if job.split_started and any(not w.done() for w in (lock._waiters or ())):  # pylint: disable=protected-access
                break
            await asyncio.sleep(0.002)
        seen = (job.split_started, time.time() - job.created_at)
        clock.advance(0.3)  # 0.55 s: past max_total_s while the reload waits
        lock.release()
        await _until_over(job)
        return job, sess, seen

    with clock:
        job, sess, seen = asyncio.run(go())
    row = job.results[0]
    print("\nC3 reloads:", len(sess.loads), "| row:", row.outcome, row.stage, repr(row.reason),
          "| reload waiting at", seen)
    assert seen[0] is True and abs(seen[1] - 0.25) < 1e-6  # it waited for the lock before the deadline
    assert not sess.loads  # the reload never ran
    assert row.stage == "sledgehammer" and "max_total_s" in str(row.reason)  # the hammer's verdict
    assert job.to_dict()["pass"] == 1 and job.split_started is False  # nothing was loaded


# --- C4 (FILL-1): a cancel or an error during the split pass closes each split row ------------


def test_c4_a_late_leaf_proof_after_a_cancel_is_on_the_split_row_and_in_patched_text() -> None:
    """Leaf 1 fails, leaf 2's step is in flight when the job is cancelled and proves it."""
    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        if not s.pass2:
            return NONE if i == 0 else {"found": True, "subgoals": 1,
                                        "results": ["Try this: by simp (1 ms)"]}
        if i == 4:
            time.sleep(0.5)
            return {"found": True, "subgoals": 1, "results": ["Try this: by auto (1 ms)"]}
        return NONE

    async def go() -> Any:
        mgr = _FMgr()
        sess = _FSess(probes={0: CONJ}, hammer=hammer, reload_report=RELOAD)
        job = _start(mgr, sess, TWO, TWO_CMDS, try0_s=1, split=True)
        while not (sess.calls and sess.calls[-1][1] == 4 and sess.calls[-1][3]):
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        await mgr.fill.cancel_job(sess.session_id, sess)
        return job.to_dict()

    body = asyncio.run(go())
    row = body["results"][0]
    print("\nC4 split row:", row["outcome"], row["split"], repr(row["reason"]), "| leaves:", _leaves(row))
    print("C4 patched_text:", repr(body["patched_text"]))
    assert body["status"] == "cancelled"
    assert _leaves(row)[1][1:3] == ("proved", "by auto")  # the late proof is on the leaf
    assert row["split"] == {"k": 2, "proved": 1}           # ... on the split row
    assert "subgoal by auto" in body["patched_text"]       # ... and in patched_text


def test_c4_a_cancelled_split_whose_leaves_failed_is_reverted_and_every_untried_leaf_says_why() -> None:
    """Three leaves: leaf 1 fails, leaf 2 fails late (in flight at the cancel), leaf 3 untried."""
    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        if s.pass2 and i == 4:
            time.sleep(0.4)
        return NONE

    async def go() -> Any:
        mgr = _FMgr()
        sess = _FSess(probes={0: CONJ3}, hammer=hammer, reload_report=RELOAD3)
        job = _start(mgr, sess, ONE3, ONE_CMDS, try0_s=1, split=True)
        while not (sess.calls and sess.calls[-1][1] == 4 and sess.calls[-1][3]):
            await asyncio.sleep(0.01)
        await mgr.fill.cancel_job(sess.session_id, sess)
        return job.to_dict()

    body = asyncio.run(go())
    row = body["results"][0]
    print("\nC4b split row:", row["outcome"], row["split"], repr(row["reason"]), "| leaves:", _leaves(row))
    print("C4b patched_text:", repr(body["patched_text"]))
    assert row["outcome"] != "split" and "subgoal" not in body["patched_text"]  # reverted
    assert all(lf[3] for lf in _leaves(row) if lf[1] == "skipped")  # each untried leaf says why
    assert "cancelled" in str(row["reason"])


def test_c4_a_cancel_before_the_reload_leaves_no_unchecked_skeleton() -> None:
    """Target a is marked split; the cancel comes while target b runs: no reload ever ran."""
    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        if i == 2:
            time.sleep(0.4)
        return NONE

    async def go() -> Any:
        mgr = _FMgr()
        sess = _FSess(probes={0: CONJ}, hammer=hammer, reload_report=RELOAD)
        job = _start(mgr, sess, TWO, TWO_CMDS, try0_s=1, split=True)
        while not (sess.calls and sess.calls[-1][1] == 2):
            await asyncio.sleep(0.01)
        await mgr.fill.cancel_job(sess.session_id, sess)
        return job.to_dict(), sess

    body, sess = asyncio.run(go())
    row = body["results"][0]
    print("\nC4c rows:", [(r["outcome"], r["stage"], r["reason"]) for r in body["results"]])
    print("C4c reloads:", len(sess.loads), "patched_text:", repr(body["patched_text"]))
    assert not sess.loads and row["outcome"] != "split" and row["stage"] == "sledgehammer"
    assert "cancelled" in str(row["reason"]) and "for a second pass" not in str(row["reason"])
    assert "apply (intro" not in body["patched_text"]  # Isabelle never checked that skeleton


def test_c4_an_error_before_the_split_pass_closes_the_split_rows() -> None:
    """Target a is marked split; target b's step loses the session: the job ends `error`."""
    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        if i == 2:
            raise RuntimeError("the gateway went away")
        return NONE

    async def go() -> Any:
        mgr = _FMgr()
        sess = _FSess(probes={0: CONJ}, hammer=hammer, reload_report=RELOAD)
        job = _start(mgr, sess, TWO, TWO_CMDS, try0_s=1, split=True)
        await _until_over(job)
        return job.to_dict()

    body = asyncio.run(go())
    row = body["results"][0]
    print("\nC4d status:", body["status"], "| row:", row["outcome"], row["stage"], repr(row["reason"]))
    assert body["status"] == "error"
    assert row["outcome"] != "split" and "apply (intro" not in body["patched_text"]


# --- D1's server side (FILL-7, one part): `pass` is 2 from the start of the split-pass reload --


def test_pass_reads_two_while_the_split_pass_reloads() -> None:
    """The LSP MCP refuses file reads while the document is the split pass's (MCP-4); the
    document changes at the reload, so the status must say so from then on."""
    import threading  # pylint: disable=import-outside-toplevel
    gate, seen = threading.Event(), []

    class _Sess(_FSess):
        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            gate.wait(5)  # the reload runs until released
            return super().load_document(text, *a, **k)

    async def go() -> Any:
        mgr = _FMgr()
        sess = _Sess(probes={0: CONJ}, reload_report=RELOAD_ONE,
                     hammer=lambda s, i, g, isar: NONE)
        job = _start(mgr, sess, ONE, ONE_CMDS, try0_s=1, split=True)
        seen.append(job.to_dict()["pass"])
        for _ in range(200):  # until the reload holds the session
            if session_ops.op_lock(sess).locked() and not sess.calls[1:] and sess.calls:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        seen.append(job.to_dict()["pass"])
        gate.set()
        await _until_over(job)
        seen.append(job.to_dict()["pass"])
        return job

    asyncio.run(go())
    print("\npass before, during and after the reload:", seen)
    assert seen == [1, 2, 2]


# --- C5 (FILL-9): B7's deadline checks, each pinned on its own --------------------------------

TWO_SUBGOALS = {"found": True, "subgoals": 2, "results": ["Try this: by simp (1 ms)"]}


class _NoSlots(_FMgr):
    """No sledgehammer slots: the check after a slot grant does not exist here."""

    def __init__(self) -> None:
        super().__init__()
        self.slots = None  # type: ignore[assignment]


def test_c5_the_step_check_stops_a_later_subgoal_without_slots() -> None:
    """Subgoal 1's step ends past max_total_s; subgoal 2's step must not start (the check
    before a step; no slot, so no check after a grant). On the fake clock (C3, FILL3-5)."""
    clock = FakeClock()

    def hammer(s: _FSess, i: int, g: int, isar: bool) -> Any:
        clock.advance(0.4)
        return TWO_SUBGOALS

    async def go() -> Any:
        mgr, sess = _NoSlots(), _FSess(hammer=hammer)
        job = clock.sync(_start(mgr, sess, 'lemma a: "A" sorry\n', [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, 14)],
                                max_total_s=0.3))
        await _until_over(job)
        return job, sess

    with clock:
        job, sess = asyncio.run(go())
    row = job.results[0]
    print("\nC5 step check: calls", len(sess.calls), "| row:", row.outcome, row.reason)
    assert len(sess.calls) == 1 and row.outcome == "partial" and "max_total_s" in str(row.reason)


def test_c5_the_check_after_the_slot_grant_stops_a_step_that_waited_for_the_lock() -> None:
    """The step passes its first check, then waits for the session past max_total_s (on the fake
    clock, C3, FILL3-5: the check after the slot's grant is the one that refuses it, M8)."""
    clock = FakeClock()

    async def go() -> Any:
        mgr, sess = _FMgr(), _FSess()
        lock = session_ops.op_lock(sess)
        await lock.acquire()  # another operation of the lease
        job = clock.sync(_start(mgr, sess, 'lemma a: "A" sorry\n', [_cmd(0, "lemma", 1), _cmd(1, "sorry", 1, 14)],
                                max_total_s=0.3))  # try0_s 0, nitpick_s 0, no split: no probe
        await _waits_for_the_lock(sess)  # the step's first check passed
        clock.advance(0.5)
        lock.release()
        await _until_over(job)
        return job, sess

    with clock:
        job, sess = asyncio.run(go())
    row = job.results[0]
    print("\nC5 post-grant check: calls", len(sess.calls), "| row:", row.outcome, row.reason)
    assert not sess.calls and row.outcome == "skipped" and "max_total_s" in str(row.reason)


def test_c5_the_probe_check_answers_at_once_past_the_deadline() -> None:
    """A probe asked for after max_total_s does not even wait for the session."""
    import types  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_stages  # pylint: disable=import-outside-toplevel

    async def go() -> Any:
        sess = _FSess()
        lock = session_ops.op_lock(sess)
        await lock.acquire()  # held for the whole test
        job = types.SimpleNamespace(try0_s=1, nitpick_s=0, split=False, created_at=time.time() - 5,
                                    max_total_s=1.0)
        row = types.SimpleNamespace(target=types.SimpleNamespace(index=0, host_index=0))
        try:
            return await asyncio.wait_for(fill_stages.probe_target(_FMgr().fill, job, row, sess), 0.5)
        finally:
            lock.release()

    assert asyncio.run(go()) == {}


def test_c5_a_split_no_leaf_of_which_was_tried_returns_to_the_hammers_verdict() -> None:
    """The reload ends past max_total_s: pass 2 tries no leaf, so the split is undone (M11; on the
    fake clock, C3, FILL3-5)."""
    clock = FakeClock()

    class _Sess(_FSess):
        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            clock.advance(0.4)
            return super().load_document(text, *a, **k)

    async def go() -> Any:
        mgr = _FMgr()
        sess = _Sess(probes={0: CONJ}, hammer=lambda s, i, g, isar: NONE, reload_report=RELOAD_ONE)
        job = clock.sync(_start(mgr, sess, ONE, ONE_CMDS, try0_s=1, split=True, max_total_s=0.3))
        await _until_over(job)
        return job.to_dict(), sess

    with clock:
        body, sess = asyncio.run(go())
    row = body["results"][0]
    print("\nC5 unsplit: reloads", len(sess.loads), "| row:", row["outcome"], row["stage"], repr(row["reason"]))
    assert len(sess.loads) == 1 and not [c for c in sess.calls if c[3]]  # no leaf step ran
    assert row["stage"] == "sledgehammer" and row["outcome"] == "none" and "max_total_s" in row["reason"]
    assert "apply (intro" not in body["patched_text"]

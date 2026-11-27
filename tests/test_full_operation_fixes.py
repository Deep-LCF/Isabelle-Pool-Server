"""The full-operation audit's merge gate (REVIEW_FULL_OPERATION.md §3), host side: one section
per finding, each failing before its fix. Live counterparts: tests/live/test_full_operation_live.py.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict

import pytest

from server.app.core.config import Server
from server.app.errors import Retry, SessionBusyError, State
from server.app.fill import fill_splits

from test_fill_job import _cmd, _JobMgr, _Session
from test_memory_api import LEASE, SID, _session  # noqa: F401  (harness)
from test_memory_api import api  # noqa: F401  pylint: disable=unused-import
from test_review_caller_reporting import _Releasing


# ----- F11: a cancelled fill job's caller finds the session free --------------------------------

class _ProbeSession(_Session):
    """The fill fake with a slow try0 probe and the ``in_use`` bookkeeping ``start_op`` uses."""
    fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

    def __init__(self, replies: Dict[Any, Any], probe_delay: float) -> None:
        super().__init__(replies)
        self.probe_delay, self.active = probe_delay, 0

    def _acquire_request(self) -> None:
        self.active += 1

    def _release_request(self) -> None:
        self.active -= 1

    def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
        pass

    @property
    def in_use(self) -> bool:
        return self.active > 0

    def fill_probe_at_command(self, index: int, subgoal: int, try0_s: int, nitpick_s: int) -> Dict[str, Any]:
        time.sleep(self.probe_delay)
        return {"ok": True, "subgoals": 1, "goal": "A", "shape": "atom", "split": 1, "try0": ""}


_CMDS = [_cmd(2, "lemma", 1), _cmd(4, "sorry", 1, col=12)]


def test_f11_cancel_job_returns_once_the_probe_left_the_session() -> None:
    async def go() -> Any:
        s = _ProbeSession({(2, 1): {"found": True, "subgoals": 1, "results": ["No proof found"]}}, 0.5)
        mgr = _JobMgr()
        mgr.fill.start_fill(s, text="lemma a: A sorry\n", commands=_CMDS, timeout_s=20, max_total_s=600,
                       provers="", try0_s=5, nitpick_s=0)
        await asyncio.sleep(0.1)  # the probe is in its thread now; it never sets ``inflight``
        assert s.in_use
        cancelled = await mgr.fill.cancel_job(s.session_id)
        return cancelled, s.in_use, mgr.fill.fill_status(s.session_id)["status"]

    cancelled, in_use, status = asyncio.run(go())
    assert cancelled and status == "cancelled"
    assert not in_use, "cancel_job returned while the job's probe still held the session"


def test_f11_release_still_busy_after_cancelling_says_the_job_was_cancelled(api) -> None:  # noqa: F811
    class _Busy(_Releasing):
        def release_session(self, session_id: Any, lease_id: str) -> bool:
            raise SessionBusyError("Session is busy and cannot be released")

    r = api(_Busy(_session(), {"status": "running", "filled": 0})).post(
        f"/api/v1/sessions/{SID}/release", headers=LEASE)
    body = r.json()
    assert r.status_code == 409 and body["error"] == "session_busy", r.text
    assert body["state"] == "unchanged" and "fill job was cancelled" in body["detail"], body
    assert body["fill_job"]["status"] == "cancelled", body


def test_f11_cancel_reaches_the_job_with_the_callers_session(api) -> None:  # noqa: F811
    seen: Dict[str, Any] = {}

    class _Seen(_Releasing):
        async def cancel_job(self, session_id: Any, session: Any = None, **kw: Any) -> bool:
            seen["session"] = session
            return await super().cancel_job(session_id, session, **kw)

    sess = _session()
    r = api(_Seen(sess, {"status": "running", "filled": 0})).post(
        f"/api/v1/sessions/{SID}/release", headers=LEASE)
    assert r.status_code == 200 and r.json()["fill_job"]["status"] == "cancelled", r.text
    assert seen["session"] is sess


def test_f11_the_admin_close_reports_the_job_it_cancelled(api, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(Server, "ADMIN_TOKEN", "admin-secret")
    r = api(_Releasing(_session(), {"status": "running", "filled": 0})).delete(
        f"/api/v1/sessions/{SID}", headers={"X-Admin-Token": "admin-secret"})
    body = r.json()
    assert r.status_code == 200 and body["fill_job"]["status"] == "cancelled", r.text
    assert "cancelled" in body["note"], body


def test_f11_an_admin_close_still_busy_says_the_job_was_cancelled(api, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(Server, "ADMIN_TOKEN", "admin-secret")

    class _Busy(_Releasing):
        def close_session(self, session_id: Any, **kw: Any) -> bool:
            raise SessionBusyError("Session is busy and cannot be closed")

    r = api(_Busy(_session(), {"status": "running", "filled": 0})).delete(
        f"/api/v1/sessions/{SID}", headers={"X-Admin-Token": "admin-secret"})
    body = r.json()
    assert r.status_code == 409 and body["fill_job"]["status"] == "cancelled", r.text



# ----- F10: the live layer's closing fails its test (TEST_PLAN A1) ------------------------------

def _closing(statuses: list, monkeypatch: Any) -> Any:
    """A LiveSession whose DELETE answers ``statuses`` in turn (the last one repeats)."""
    import httpx  # pylint: disable=import-outside-toplevel
    from live import support  # pylint: disable=import-outside-toplevel

    calls: list = []

    def answer(request: Any) -> Any:
        calls.append(request.method)
        status = statuses[min(len(calls), len(statuses)) - 1]
        headers = {"Retry-After": "1"} if status == 409 else {}
        return httpx.Response(status, headers=headers, json={"error": "e", "state": "unchanged"})

    monkeypatch.setattr(support.time, "sleep", lambda s: None)
    api = support.Api("http://live.test")
    api.http = httpx.Client(base_url="http://live.test", transport=httpx.MockTransport(answer))
    return support.LiveSession(api, "sid-1", "lease-1"), calls, support


def test_f10_a_busy_close_is_waited_out(monkeypatch) -> None:
    s, calls, _ = _closing([409, 200], monkeypatch)
    with s:
        pass
    assert calls == ["DELETE", "DELETE"]


@pytest.mark.parametrize("statuses", [[500], [403], [409]])
def test_f10_a_close_that_fails_fails_the_test(monkeypatch, statuses: list) -> None:
    s, _calls, support = _closing(statuses, monkeypatch)
    monkeypatch.setattr(support, "CLOSE_RETRY_S", 0.5)  # a 409 for ever: shorter than its Retry-After
    with pytest.raises(AssertionError, match="close of session sid-1 answered"):
        with s:
            pass


def test_f10_a_session_already_gone_closes_quietly(monkeypatch) -> None:
    s, calls, _ = _closing([404], monkeypatch)
    with s:
        pass
    assert calls == ["DELETE"]


def test_f10_the_test_s_own_error_stays_the_reported_one(monkeypatch, capsys) -> None:
    s, _calls, _ = _closing([500], monkeypatch)
    with pytest.raises(KeyError):
        with s:
            raise KeyError("the test's own failure")
    assert "close of session sid-1 answered 500" in capsys.readouterr().out


# ----- F6: the small-step eval scripts decide on `success`, never on wording ---------------------

# today's failure texts (Isabelle's, Scala's step timeout, success_checker's PIDE fallback): none
# holds the word "error", so the old classifier took each for an accepted warning
_FAILED_STEP_TEXTS = [
    "Failed to finish proof⌂:\ngoal (1 subgoal):\n 1. False",
    'Undefined fact: "foo_bar"',
    "Command timed out after 30000 ms (still running) — rolled back, the document is unchanged; "
    "retry with a larger timeout",
    "a command of this step failed (PIDE status failed) without an error message",
    "Warning: introduced fixed type variable",
]


@pytest.mark.parametrize("text", _FAILED_STEP_TEXTS)
def test_f6_a_failed_step_is_never_accepted(text: str) -> None:
    from evaluation.scripts.eval_stats import step_accepted  # pylint: disable=import-outside-toplevel

    assert step_accepted({"success": False, "error": text}) is False
    assert step_accepted({"success": True, "error": None}) is True


def test_f6_the_eval_script_stops_at_a_failed_step(tmp_path) -> None:
    from evaluation.scripts import eval_smallstep_server_client_1_worker_no_reuse as ev  # pylint: disable=import-outside-toplevel

    thy = tmp_path / "T.thy"
    thy.write_text('theory T imports Main begin\nlemma a: "False" by simp\nlemma b: "True" by simp\nend\n')

    class _Client:
        def __init__(self) -> None:
            self.steps = 0

        async def create_session(self, imports: Any, field: Any) -> Dict[str, Any]:
            return {"session_id": "s", "lease_id": "l"}

        async def enter_theory(self, *a: Any, **k: Any) -> Dict[str, Any]:
            return {"success": True}

        async def execute_command(self, sid: str, command: str, **k: Any) -> Dict[str, Any]:
            self.steps += 1
            if "False" in command:
                return {"success": False, "error": _FAILED_STEP_TEXTS[0], "subgoals": []}
            return {"success": True, "error": None, "subgoals": []}

        async def close_session(self, *a: Any, **k: Any) -> Dict[str, Any]:
            return {"success": True}

    client = _Client()
    res = asyncio.run(ev.run_theory(client, thy, field="HOL", timeout=10, print_steps=False))  # type: ignore[arg-type]
    assert res.ok is False and res.accepted_steps < res.total_steps, res
    assert not res.steps[-1].accepted and "Failed to finish proof" in (res.steps[-1].error or "")


# ----- F8: every documented `docker run` of the server is reachable, and on this host only -------

def _docker_runs(path: Any) -> list:
    """The `docker run` commands of a file: shell continuations (`\\`, and `\\\\` in a heredoc)
    joined, and a comment block's lines joined (a command quoted across `#` lines)."""
    import re  # pylint: disable=import-outside-toplevel

    text = re.sub(r"\\{1,2}\n\s*", " ", path.read_text(encoding="utf-8"))
    text = re.sub(r"\n#\s*", " ", text)
    return [m.group(0) for m in re.finditer(r"docker run[^\n`]*", text)]


def test_f8_the_turnkey_run_lines_listen_inside_and_publish_on_this_host() -> None:
    from pathlib import Path  # pylint: disable=import-outside-toplevel

    root = Path(__file__).resolve().parent.parent
    files = [root / "deploy" / "export_turnkey.sh", root / "deploy" / "Dockerfile.export",
             root / "docs" / "INSTALL_MANUAL.md"]
    runs = [(f.name, r) for f in files for r in _docker_runs(f) if "8000" in r]
    assert len(runs) >= 3, runs
    for name, run in runs:
        assert "ISABELLE_SERVER_HOST=0.0.0.0" in run, (name, run)  # else nothing reaches it
        assert "-p 127.0.0.1:8000:8000" in run and " -p 8000:" not in run, (name, run)


# ----- F3: a proved split leaf is written with its proof, whatever its form ----------------------

def _split_row(k: int) -> Any:
    from server.app.fill import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_stages as st  # pylint: disable=import-outside-toplevel

    r = fs.TargetResult(target=fs.SorryTarget(4, 2, 2, 3, 3, 8, "lemma"))
    r.stage, r.split_k = st.STAGE_SPLIT, k
    return r


def test_f3_isar_and_apply_leaves_are_written_with_their_proofs() -> None:
    from server.app.fill import fill_stages as st  # pylint: disable=import-outside-toplevel

    isar = "proof -\n  show ?thesis by simp\nqed"
    chain = "apply simp\ndone"
    r = _split_row(3)
    st.finish_split(r, [isar, "by auto", chain], None)
    assert r.outcome == "proved" and r.split_proved == 3, r
    assert "sorry" not in r.replacement, r.replacement
    rows = r.replacement.split("\n")
    assert rows[0] == fill_splits.SPLIT_INTRO and rows[-1] == "done", rows
    assert "subgoal proof -" in rows and "subgoal by auto" in rows and "subgoal apply simp" in rows, rows
    assert "  qed" in rows and "  done" in rows, rows  # continuation lines stay inside their subgoal


def test_f3_a_row_reported_proved_never_keeps_a_sorry() -> None:
    from server.app.fill import fill_stages as st  # pylint: disable=import-outside-toplevel

    for methods in (["by simp", None], [None, "proof -\nqed"], ["using f by blast", "apply auto\ndone"]):
        r = _split_row(2)
        st.finish_split(r, list(methods), None)
        if r.outcome == "proved":
            assert "sorry" not in r.replacement, (methods, r.replacement)
        else:
            assert r.outcome == "split" and r.replacement.count("subgoal sorry") == 1, (methods, r.replacement)


# ----- F4: the split pass gives each split its own leaves, by where its skeleton lies ------------

def _cmd4(i: int, kind: str, line: int, col: int = 3) -> Dict[str, Any]:
    return {"i": i, "kind": kind, "line": line, "node_line": line + 1,
            "range": {"start": {"line": line + 1, "col": col}, "end": {"line": line + 1, "col": col + 5}}}


def test_f4_a_text_s_own_subgoal_sorry_never_takes_a_split_s_leaves() -> None:
    from server.app.fill import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_stages as st  # pylint: disable=import-outside-toplevel

    # the submitted text: L1 with two own `subgoal sorry` (pass-1 targets that stay open), then
    # L2's sorry, which pass 1 split into two leaves
    text = ('lemma L1: "A \\<and> B"\n  apply (rule conjI)\n  subgoal sorry\n  subgoal sorry\n  done\n'
            'lemma L2: "C \\<and> D"\n  sorry\n')
    own1 = fs.SorryTarget(3, 2, 3, 4, 11, 16, "subgoal")
    own2 = fs.SorryTarget(5, 4, 4, 5, 11, 16, "subgoal")
    l2 = fs.SorryTarget(9, 8, 7, 8, 3, 8, "lemma")
    job = fs.FillJob(session_id="s", text=text, timeout_s=30, max_total_s=600, provers="",
                     targets=[own1, own2, l2])
    split = job.results[2]
    split.stage, split.outcome, split.split_k = st.STAGE_SPLIT, st.OUTCOME_SPLIT, 2
    split.replacement = fill_splits.split_skeleton(2)
    patched, bad = job.patched_text()
    assert not bad and patched.split("\n")[7:9] == ["  subgoal sorry", "  subgoal sorry"], patched
    # the reload's report: the own sorries at lines 3, 4; L2's skeleton leaves at lines 8, 9
    cmds = [_cmd4(0, "lemma", 1), _cmd4(1, "apply", 2), _cmd4(2, "subgoal", 3), _cmd4(3, "sorry", 3, 11),
            _cmd4(4, "subgoal", 4), _cmd4(5, "sorry", 4, 11), _cmd4(6, "done", 5),
            _cmd4(7, "lemma", 6), _cmd4(8, "apply", 7), _cmd4(9, "subgoal", 8), _cmd4(10, "sorry", 8, 11),
            _cmd4(11, "subgoal", 9), _cmd4(12, "sorry", 9, 11), _cmd4(13, "done", 10)]
    spans = st.skeleton_spans(job, bad)
    leaves = st.split_leaves(st.new_leaf_targets(cmds), spans)
    assert [t.line for t in leaves] == [8, 9], leaves  # the text's own lines 3, 4 are not leaves
    leaf_results = [fs.TargetResult(target=t) for t in leaves]
    for lr, rep in zip(leaf_results, ["by simp", "by auto"]):
        lr.outcome, lr.replacement = "proved", rep
    grouped = st.leaf_methods_by_split([split], leaf_results, spans)
    assert grouped[l2.index] == ["by simp", "by auto"], grouped
    st.finish_split(split, grouped[l2.index], None)
    assert split.outcome == "proved", split


def test_f4_two_splits_each_get_their_own_leaves() -> None:
    from server.app.fill import fill_sorries as fs  # pylint: disable=import-outside-toplevel
    from server.app.fill import fill_stages as st  # pylint: disable=import-outside-toplevel

    text = 'lemma a: "A \\<and> B"\n  sorry\nlemma b: "C \\<and> D \\<and> E"\n  sorry\n'
    ta = fs.SorryTarget(2, 1, 2, 3, 3, 8, "lemma")
    tb = fs.SorryTarget(5, 4, 4, 5, 3, 8, "lemma")
    job = fs.FillJob(session_id="s", text=text, timeout_s=30, max_total_s=600, provers="", targets=[ta, tb])
    for r, k in zip(job.results, (2, 3)):
        r.stage, r.outcome, r.split_k, r.replacement = st.STAGE_SPLIT, st.OUTCOME_SPLIT, k, fill_splits.split_skeleton(k)
    patched, bad = job.patched_text()
    spans = st.skeleton_spans(job, bad)
    assert spans == {2: (3, 4), 5: (8, 10)}, (spans, patched)  # the leaves' lines (re-audit G4)
    lines = patched.split("\n")
    assert all(lines[n - 1].strip() == "subgoal sorry" for n in (3, 4, 8, 9, 10)), patched


# ----- F5: a parallel job's helper sessions are released, and an error stops every worker -------

class _Helper(_ProbeSession):
    """A fill fake whose sledgehammer step takes ``delay`` s (or raises), with ``in_use``."""
    fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

    def __init__(self, delay: float = 0.0, fail: bool = False) -> None:
        super().__init__(_PAR_REPLIES, 0.0)
        self.delay, self.fail = delay, fail

    def sledgehammer_at_command(self, index: int, subgoal: int, timeout_s: int, max_proofs: int,
                                provers: str) -> Any:
        if self.fail:
            time.sleep(0.05)
            raise RuntimeError("Python wait expired while the backend ran (stand-in)")
        return super().sledgehammer_at_command(index, subgoal, timeout_s, max_proofs, provers)


_PAR_CMDS: list = []
_PAR_REPLIES: Dict[Any, Any] = {}
for _k in range(6):
    _PAR_CMDS += [_cmd(2 + 4 * _k, "lemma", _k + 1), _cmd(4 + 4 * _k, "sorry", _k + 1, col=12)]
    _PAR_REPLIES[(2 + 4 * _k, 1)] = {"found": True, "subgoals": 1, "results": ["No proof found"]}
_PAR_TEXT = "".join(f"lemma l{k}: A sorry\n" for k in range(6))


class _ParMgr(_JobMgr):
    def __init__(self, helper: Any) -> None:
        super().__init__()
        self.helper, self.released, self.closed = helper, [], []

    def release_session(self, sid: Any, lease: str) -> bool:
        if self.helper.in_use:
            raise SessionBusyError("busy and cannot be released")
        self.released.append(sid)
        return True

    def close_session(self, sid: Any, **kw: Any) -> bool:
        self.closed.append(sid)
        return True


def _parallel_job(monkeypatch: Any, primary: Any, helper: Any) -> Any:
    from server.app.fill import fill_stages  # pylint: disable=import-outside-toplevel

    async def one_helper(manager: Any, job: Any, session: Any, n: int) -> list:
        return [(helper, "lease-h")]

    monkeypatch.setattr(fill_stages, "acquire_siblings", one_helper)
    mgr = _ParMgr(helper)
    job = mgr.fill.start_fill(primary, text=_PAR_TEXT, commands=_PAR_CMDS, timeout_s=20, max_total_s=600,
                         provers="", try0_s=0, nitpick_s=0, split=False, parallel=2)
    return mgr, job


def test_f5_a_worker_error_stops_the_other_workers_and_releases_the_helper(monkeypatch) -> None:
    async def go() -> Any:
        helper = _Helper(delay=0.3)
        mgr, job = _parallel_job(monkeypatch, _Helper(fail=True), helper)
        await asyncio.wait_for(job.task, 10.0)
        n_end, rows_end = len(helper.calls), [r.outcome for r in job.results]
        await asyncio.sleep(1.0)
        return job, mgr, helper, n_end, rows_end

    job, mgr, helper, n_end, rows_end = asyncio.run(go())
    assert job.status == "error", job.status
    assert len(helper.calls) == n_end, "a helper worker went on after the job ended"
    assert [r.outcome for r in job.results] == rows_end, "rows changed after the job ended"
    assert mgr.released == [helper.session_id] and not helper.in_use, (mgr.released, mgr.closed)


def test_f5_a_cancel_releases_the_helper_once_its_step_has_ended(monkeypatch) -> None:
    async def go() -> Any:
        helper, primary = _Helper(delay=0.5), _Helper(delay=0.5)
        mgr, job = _parallel_job(monkeypatch, primary, helper)
        await asyncio.sleep(0.2)  # both workers are in a step's thread now
        assert helper.in_use
        await mgr.fill.cancel_job(primary.session_id)
        return mgr, helper, job

    mgr, helper, job = asyncio.run(go())
    assert job.status == "cancelled"
    assert mgr.released == [helper.session_id] and not helper.in_use, (mgr.released, mgr.closed)


def test_f5_a_cancel_while_helpers_are_acquired_releases_them() -> None:
    from server.app.fill import fill_stages  # pylint: disable=import-outside-toplevel
    from server.app.fill.fill_sorries import FillJob  # pylint: disable=import-outside-toplevel

    class _Slow(_ProbeSession):
        def load_document(self, *a: Any, **k: Any) -> Any:
            time.sleep(0.5)
            return None

    class _Acq(_ParMgr):
        async def acquire_session(self, **kw: Any) -> Any:
            return self.helper, True, "lease-h"

    async def go() -> Any:
        helper = _Slow({}, 0.0)
        mgr = _Acq(helper)
        job = FillJob(session_id="p", text="x", timeout_s=5, max_total_s=60, provers="", targets=[],
                      parallel=2, load_timeout=5)
        task = asyncio.ensure_future(fill_stages.acquire_siblings(mgr.fill, job, _ProbeSession({}, 0.0), 1))
        await asyncio.sleep(0.1)  # the helper is acquired and loading
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await asyncio.sleep(0.8)
        return mgr, helper

    mgr, helper = asyncio.run(go())
    assert mgr.released == [helper.session_id], "a helper acquired before the cancel stayed leased"


# ----- F12: a load's answer says what the load left, also without a report ----------------------

def _verdict() -> Any:
    from server.app.strict import strict_steps  # pylint: disable=import-outside-toplevel

    return strict_steps.Verdict(used_sorry=False, oracles=[])


@pytest.mark.parametrize("flags, report, want", [
    ({"timed_out": True, "inserted": True, "in_node": False}, None, ("reset", "larger_timeout")),
    ({"timed_out": False, "inserted": False, "in_node": False}, None, ("reset", "change_input")),
    ({"timed_out": False, "inserted": True, "in_node": True}, None, ("kept", "change_input")),
    ({}, {"timed_out": True, "commands": [{"i": 0}]}, ("reset", "larger_timeout")),
    ({}, {"timed_out": False, "commands": []}, ("reset", "change_input")),
    ({}, {"timed_out": False, "commands": [{"i": 0}]}, ("kept", "change_input")),
])
def test_f12_a_failed_load_says_what_it_left(flags: Dict[str, bool], report: Any, want: Any) -> None:
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from server.app.api.v1.outcomes import document_outcome  # pylint: disable=import-outside-toplevel

    result = SimpleNamespace(success=False, **{"timed_out": False, "inserted": False, "in_node": False, **flags})
    assert document_outcome(False, _verdict(), None, report, False, result) == want


# ----- F13: a session any holder called is never handed out as clean ----------------------------

def test_f13_a_leased_call_marks_the_session_used(api) -> None:  # noqa: F811
    from test_memory_api import _Manager  # pylint: disable=import-outside-toplevel

    sess = _session()
    assert vars(sess).get("used") is None
    r = api(_Manager(sess)).get(f"/api/v1/sessions/{SID}", headers=LEASE)
    assert r.status_code == 200, r.text
    assert vars(sess).get("used") is True


def test_f13_acquire_with_reuse_dirty_false_skips_a_used_session() -> None:
    import uuid  # pylint: disable=import-outside-toplevel

    from server.app.smallstep.session import _Isabelle_Session  # pylint: disable=import-outside-toplevel
    from server.app.sessions.session_manager import SessionManager  # pylint: disable=import-outside-toplevel

    sm = SessionManager()
    key = sm.build_dependency_key(["Main"], "HOL")
    s = _Isabelle_Session(session_id=uuid.uuid4(), session_theories=["Main"], session_field="HOL",
                          backend=object(), dependency_key=key)
    sm._lru[s.session_id] = s  # pylint: disable=protected-access

    def find(reuse_dirty: bool) -> Any:
        with sm._lock:  # pylint: disable=protected-access
            got = sm._find_and_lease_session_locked(  # pylint: disable=protected-access
                lease_id="B", theories=["Main"], field="HOL", reuse_dirty=reuse_dirty)
        if got is not None:
            got.release_lease()
        return got

    assert find(False) is s  # never called: clean
    vars(s)["used"] = True  # a holder called it (enter_theory, verify_chunk, … or a read)
    assert s.command_history == []
    assert find(False) is None
    assert find(True) is s


# ----- F14: enter_theory with imports on a theory that already holds text -------------------------

def _entering(node: str) -> Any:
    import uuid  # pylint: disable=import-outside-toplevel
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from server.app.smallstep.session import _Isabelle_Session  # pylint: disable=import-outside-toplevel

    ok = SimpleNamespace(messages_json=lambda: "[]", statuses_json=lambda: '["ok"]', total_output=lambda: "",
                         in_node=lambda: True, inserted=lambda: True, timed_out=lambda: False)

    class _Raw:
        def __init__(self) -> None:
            self.node, self.steps = node, []

        def enter_thy(self, name: str) -> Any:
            return SimpleNamespace(messages_json=lambda: "[]", statuses_json=lambda: "[]", total_output=lambda: "")

        def get_source(self) -> Any:
            return SimpleNamespace(total_output=lambda: self.node)

        def step(self, text: str, budget_ms: int, rollback_failed: bool) -> Any:
            self.steps.append((text, rollback_failed))
            self.node += text
            return ok

    class _Backend:
        def __init__(self) -> None:
            self.raw = _Raw()

        def submit(self, fn: Any) -> Any:
            import concurrent.futures  # pylint: disable=import-outside-toplevel

            fut: Any = concurrent.futures.Future()
            try:
                fut.set_result(fn())
            except Exception as e:  # pylint: disable=broad-exception-caught
                fut.set_exception(e)
            return fut

    return _Isabelle_Session(session_id=uuid.uuid4(), session_theories=["Main"], session_field="HOL",
                             backend=_Backend(), dependency_key="k")


def test_f14_a_fresh_theory_gets_its_header_rolled_back_on_failure_in_both_modes() -> None:
    s = _entering("")
    s.enter_thy("Foo", imports=["Main"])
    assert s.backend.raw.steps == [("theory Foo imports Main begin", True)]


def test_f14_the_same_header_again_is_a_no_op() -> None:
    s = _entering("theory Foo imports Main begin")
    s.enter_thy("Foo", imports=["Main"])
    assert s.backend.raw.steps == []


@pytest.mark.parametrize("node", ["theory Foo imports Main begin\nlemma a: True by simp",
                                  'theory Foo imports "HOL-Library.Multiset" begin'])
def test_f14_a_theory_that_holds_other_text_is_refused_before_anything_is_inserted(node: str) -> None:
    from server.app.errors import Refused  # pylint: disable=import-outside-toplevel

    s = _entering(node)
    with pytest.raises(Refused) as exc:
        s.enter_thy("Foo", imports=["Main"])
    err = exc.value
    assert err.status == 409 and err.error_word == "theory_already_begun", vars(err)
    assert err.state == State.UNCHANGED and err.retry == Retry.CHANGE_INPUT, vars(err)
    assert s.backend.raw.steps == [] and s.backend.raw.node == node


# ----- F9: a timed-out build is killed with its prover, which runs in a session of its own --------

@pytest.mark.skipif(not __import__("sys").platform.startswith("linux"),
                    reason="needs /proc and setsid: runs in the container (no Isabelle)")
def test_f9_a_killed_build_takes_its_detached_process_with_it() -> None:
    from server.app.bigstep import build_verify  # pylint: disable=import-outside-toplevel
    from server.app.core import process_tree  # pylint: disable=import-outside-toplevel

    async def go() -> Any:
        env, mark = build_verify.build_env()
        # a stand-in build: a shell (the group leader) whose child leaves the group with setsid,
        # as Isabelle's bash_process does for the build's Poly/ML process
        proc = await asyncio.create_subprocess_exec(
            "bash", "-c", "setsid sleep 300 & sleep 300", stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=env, start_new_session=True)
        detached: list = []
        for _ in range(50):
            detached = [p for p in process_tree.marked(build_verify.BUILD_MARK_KEY, mark)
                        if process_tree.pgid_of(p) not in (None, proc.pid)]
            if detached:
                break
            await asyncio.sleep(0.1)
        assert detached, "the stand-in never detached"
        await build_verify.kill_build_tree(proc, mark=mark, reap_timeout=10.0)
        return detached, [p for p in detached if process_tree.running(p)]

    detached, alive = asyncio.run(go())
    assert not alive, f"the detached process {alive} outlived the build's kill"



# ----- re-audit G5: the tests that mutations of the fixes showed to be missing ------------------
# (REVIEW_FULL_OPERATION_ROUND2 §2 G5; the mutations are in the re-audit's agents/ reports)

def test_g5_f4_end_to_end_the_text_s_own_subgoal_sorry_lines_take_no_leaf() -> None:
    """Agent F, through start_fill: the audit's case (L1's own `subgoal sorry` lines, then L2's
    split); the builder's F4 tests failed on the old tree only by a missing name."""
    from test_premerge_fixes import _CONJ, _proved, _split_session, run_split_job  # pylint: disable=import-outside-toplevel

    text = ('lemma L1: "A \\<and> B"\n  apply (rule conjI)\n  subgoal sorry\n  subgoal sorry\n  done\n'
            'lemma L2: "C \\<and> D"\n  sorry\n')
    cmds = [_cmd(0, "lemma", 1), _cmd(1, "apply", 2), _cmd(2, "subgoal", 3), _cmd(3, "sorry", 3, col=11),
            _cmd(4, "subgoal", 4), _cmd(5, "sorry", 4, col=11), _cmd(6, "done", 5),
            _cmd(7, "lemma", 6), _cmd(8, "sorry", 7, col=3)]
    reload_cmds = cmds[:8] + [_cmd(8, "apply", 7), _cmd(9, "subgoal", 8), _cmd(10, "sorry", 8, col=11),
                              _cmd(11, "subgoal", 9), _cmd(12, "sorry", 9, col=11), _cmd(13, "done", 10)]
    s = _split_session({(9, 1): _proved("by simp"), (11, 1): _proved("by auto")}, {7: _CONJ}, reload_cmds)
    body = run_split_job(s, text, cmds)
    assert body["results"][2]["outcome"] == "proved", body["results"][2]
    assert "subgoal by simp\n  subgoal by auto" in body["patched_text"], body["patched_text"]
    assert body["patched_text"].count("subgoal sorry") == 2  # L1's own, untouched


def test_g5_f4_a_proved_apply_chain_before_a_split_does_not_move_its_leaves() -> None:
    """A two-subgoal lemma proved by a three-line apply chain, then a split. Since the seventh
    round (owner D2, LEMMA8-1) the split pass reloads the submitted text with only the split
    skeletons in: the proved chain is not in that text, so it moves no leaf (Agent F's mutation
    M4d, "only split replacements move the later spans", is now the rule); the final patched_text
    holds both."""
    from test_premerge_fixes import _CONJ, _split_session, run_split_job  # pylint: disable=import-outside-toplevel
    from test_premerge_fixes import _proved  # pylint: disable=import-outside-toplevel

    text = 'lemma a: "A \\<and> B"\n  apply (rule conjI)\n  sorry\nlemma L2: "C \\<and> D"\n  sorry\n'
    cmds = [_cmd(0, "lemma", 1), _cmd(1, "apply", 2), _cmd(2, "sorry", 3, col=3),
            _cmd(3, "lemma", 4), _cmd(4, "sorry", 5, col=3)]
    # the split pass's text: a's own sorry stays (its proved chain is not in it), L2's skeleton in
    reload_cmds = [_cmd(0, "lemma", 1), _cmd(1, "apply", 2), _cmd(2, "sorry", 3, col=3),
                   _cmd(3, "lemma", 4), _cmd(4, "apply", 5), _cmd(5, "subgoal", 6),
                   _cmd(6, "sorry", 6, col=11), _cmd(7, "subgoal", 7), _cmd(8, "sorry", 7, col=11),
                   _cmd(9, "done", 8)]
    two = {"ok": True, "subgoals": 2, "goal": "A", "shape": "atom", "split": 1, "try0": ""}
    replies = {(1, 1): {"found": True, "subgoals": 2, "results": ["outcome=some", "method=by simp"]},
               (1, 2): {"found": True, "subgoals": 2, "results": ["outcome=some", "method=by blast"]},
               (5, 1): _proved("by simp"), (7, 1): _proved("by auto")}
    body = run_split_job(_split_session(replies, {1: two, 3: _CONJ}, reload_cmds), text, cmds)
    rows = body["results"]
    assert rows[0]["outcome"] == "proved" and rows[1]["outcome"] == "proved", rows
    assert "subgoal by simp\n  subgoal by auto" in body["patched_text"], body["patched_text"]


def test_g5_f5_after_an_error_the_helper_takes_no_new_target(monkeypatch) -> None:
    """Agent F (mutation M5a: an error waits for the other workers instead of cancelling them)."""
    async def go() -> Any:
        helper = _Helper()
        plain = helper.fill_queries.sledgehammer_at_command

        def slow(*a: Any, **k: Any) -> Any:
            time.sleep(0.3)
            return plain(*a, **k)

        helper.fill_queries.sledgehammer_at_command = slow  # type: ignore[method-assign]
        _mgr, job = _parallel_job(monkeypatch, _Helper(fail=True), helper)
        await asyncio.wait_for(job.task, 10.0)
        return job, helper

    job, helper = asyncio.run(go())
    assert job.status == "error"
    assert len(helper.calls) <= 1, f"the helper ran {len(helper.calls)} steps after the primary's error"


def test_g5_f5_a_helper_whose_load_failed_is_released() -> None:
    """Mutation M5e: a helper whose load did not reproduce the command count was never released."""
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from server.app.fill import fill_stages  # pylint: disable=import-outside-toplevel
    from server.app.fill.fill_sorries import FillJob  # pylint: disable=import-outside-toplevel

    class _Mismatch(_ProbeSession):
        def load_document(self, *a: Any, **k: Any) -> Any:
            self.last_chunk_report = {"report": {"commands": [1, 2, 3]}}  # not the primary's count
            return SimpleNamespace(success=True)

    class _Acq(_ParMgr):
        async def acquire_session(self, **kw: Any) -> Any:
            return self.helper, True, "lease-h"

    helper = _Mismatch({}, 0.0)
    mgr = _Acq(helper)
    job = FillJob(session_id="p", text="x", timeout_s=5, max_total_s=60, provers="", targets=[],
                  parallel=2, load_timeout=5)
    got = asyncio.run(fill_stages.acquire_siblings(mgr.fill, job, _ProbeSession({}, 0.0), 1))
    assert got == [] and mgr.released == [helper.session_id], (got, mgr.released, mgr.closed)


_RUNNERS = ["run_isabelle_pool_server.py", "run_isabelle_pool_server_lsp.py", "run_isabelle_mcp.py",
            "run_autocorrode_iq.py"]


@pytest.mark.parametrize("runner", _RUNNERS)
def test_g5_f7_every_runner_records_the_score_with_the_server_s_mode(runner: str) -> None:
    """Mutation M7b: a runner that set `arbiter_solved` itself dropped `ml_mode`. Each runner
    passes the arbiter's verdict to record_verdict, and sets the score nowhere else (only False,
    when there is no final file to check). Since round 4 (D1) the four runners end an attempt
    through one helper, ``common.attempt_end.finish_attempt``, which they give their own
    ``check`` and ``record_verdict``: the helper records the arbiter's verdict."""
    import ast  # pylint: disable=import-outside-toplevel
    from pathlib import Path  # pylint: disable=import-outside-toplevel

    cmp_dir = Path(__file__).resolve().parents[1] / "evaluation" / "MCP-comparison"
    tree = ast.parse((cmp_dir / runner).read_text(encoding="utf-8"))
    ends = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and ast.unparse(n.func) == "finish_attempt"]
    assert len(ends) == 1, f"{runner}: finish_attempt is called {len(ends)} times"
    kw = {k.arg: ast.unparse(k.value) for k in ends[0].keywords}
    assert kw.get("check") == "check" and kw.get("record_verdict") == "record_verdict", kw
    helper = ast.parse((cmp_dir / "common" / "attempt_end.py").read_text(encoding="utf-8"))
    recorded = [f for f in ast.walk(helper) if isinstance(f, ast.AsyncFunctionDef)
                and any(isinstance(n, ast.Call) and ast.unparse(n) == "record_verdict(result, verdict)"
                        for n in ast.walk(f))]
    assert len(recorded) == 1, f"record_verdict(result, verdict) is called {len(recorded)} times"
    assert any(isinstance(n, ast.Assign) and [ast.unparse(t) for t in n.targets] == ["verdict"]
               and isinstance(n.value, ast.Await) for n in ast.walk(recorded[0])), \
        "the recorded verdict is not the arbiter's"
    for t in (tree, helper):
        for n in ast.walk(t):
            if isinstance(n, (ast.Assign, ast.AnnAssign)):
                targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                if any(ast.unparse(x) in ("result.arbiter_solved", "result.arbiter_ml_mode")
                       for x in targets):
                    assert ast.unparse(n.value) == "False", f"{runner}: {ast.unparse(n)}"


_ACCEPTING_ERROR_TEXTS = _FAILED_STEP_TEXTS[:3]


@pytest.mark.parametrize("text", _ACCEPTING_ERROR_TEXTS)
def test_g5_f6_the_with_reuse_script_stops_at_a_failed_step(monkeypatch, tmp_path, text: str) -> None:
    """Mutation M6a: the with-reuse script with its warning rescue put back (agent I's probe: before
    F6 it answered ok=True with every step accepted)."""
    from evaluation.scripts import eval_smallstep_server_client_with_reuse as ev  # pylint: disable=import-outside-toplevel

    class _Client:
        def __init__(self, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def acquire_session(self, **kw: Any) -> Dict[str, Any]:
            return {"session_id": "s", "lease_id": "l", "reused": False}

        async def enter_theory(self, *a: Any, **k: Any) -> Dict[str, Any]:
            return {"success": True}

        async def execute_command(self, sid: str, command: str, **k: Any) -> Dict[str, Any]:
            if '"False"' in command:
                return {"success": False, "error": text, "subgoals": []}
            return {"success": True, "error": None, "subgoals": []}

        async def release_session(self, *a: Any, **k: Any) -> Dict[str, Any]:
            return {"success": True}

    monkeypatch.setattr(ev, "PoolAsyncClient", _Client)
    thy = tmp_path / "T.thy"
    thy.write_text('theory T imports Main begin\nlemma b: "True" by simp\nlemma a: "False" by simp\n'
                   'lemma c: "True" by simp\nend\n', encoding="utf-8")
    res = asyncio.run(ev.run_theory("http://x", thy, field="HOL", timeout=10, print_steps=False, worker_id=0))
    assert res.ok is False and res.accepted_steps < res.total_steps, res

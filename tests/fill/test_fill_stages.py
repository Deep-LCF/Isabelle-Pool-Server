"""The staged fill (2026-11-10): try0 before the hammer, nitpick verdicts,
the isar retry, intro-splitting with a second pass, stage counts.

Fakes only: a session whose probe and sledgehammer answers are scripted, a
manager with the mixin's ``_run_step`` replaced by a recording stub.
"""

from __future__ import annotations

import asyncio
import functools
from types import SimpleNamespace
from typing import Any, List

import pytest

from server.app.core.config import Server
from server.app.errors import StrictRefused
from server.app.fill import fill_sorries as fs
from server.app.fill import fill_splits
from server.app.fill import fill_stages as st
from server.app.memory.prover_records import ProverEndState
from server.app.smallstep import session_ops
from server.app.strict import strict_steps
from tests.fakes.hosts import FakePool
from tests.fakes.prover import prover_of


def _target(index=3, host=2, line=2, host_kind="have"):
    return fs.SorryTarget(
        index=index,
        host_index=host,
        line=line,
        node_line=line,
        col=3,
        end_col=8,
        host_kind=host_kind,
    )


def _job(**kw):
    text = kw.pop("text", 'lemma a: "P"\n  sorry\n')
    j = fs.FillJob(
        session_id="s",
        text=text,
        timeout_s=30,
        max_total_s=600.0,
        provers="",
        targets=[_target()],
        **kw,
    )
    return j


class _Manager:
    """The job registry for the stage functions: ``_run_step`` scripted per (subgoal, isar),
    returning StepResults in order; the fake is its own pool."""

    host = property(lambda self: self)

    def __init__(self, steps):
        self.steps, self.calls = list(steps), []
        self.slots = None

    async def _run_step(self, job, target, subgoal, session, slots, isar=False):
        self.calls.append((target.index, subgoal, isar))
        s = self.steps.pop(0)
        s.subgoal = subgoal
        return s


class _Session:
    prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)
    fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

    def _acquire_request(self) -> None:  # session_ops counts an operation: nothing to count
        pass

    def _release_request(self) -> None:
        pass

    def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
        pass

    def __init__(self, probe):
        self.probe, self.probes = probe, []
        self.prover_end_state = ProverEndState()  # the prover's end state, as a session keeps it

    def fill_probe_at_command(self, host_index, subgoal, try0_s, nitpick_s):
        self.probes.append((host_index, subgoal, try0_s, nitpick_s))
        return self.probe

    def fill_check_at_command(
        self, host_index, text, check_s
    ):  # FILL2-10: no sorry under the proof
        self.checks = getattr(self, "checks", []) + [(host_index, text)]
        return {"checked": True, "skip_proof": False, "oracles": [], "rests_on": [], "error": None}


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro) if False else asyncio.run(coro)


# ---- pure helpers ---------------------------------------------------------


def test_needs_isar_retry_only_when_a_proof_did_not_reconstruct():
    assert st.needs_isar_retry(["cvc4: One-line proof reconstruction failed: by (metis foo)"])
    assert st.needs_isar_retry(["vampire found a proof...", "Timed out"])
    assert not st.needs_isar_retry(["No proof found", "Timed out"])
    assert not st.needs_isar_retry(["e: Try this: by simp (1 ms)"])
    assert not st.needs_isar_retry([])


def test_split_skeleton_and_leaves():
    assert (
        fill_splits.split_skeleton(2)
        == "apply (intro conjI impI allI ballI iffI)\nsubgoal sorry\nsubgoal sorry\ndone"
    )
    out = fill_splits.split_with_leaves(3, ["by simp", None, "using assms by blast"])
    assert out.split("\n") == [
        "apply (intro conjI impI allI ballI iffI)",
        "subgoal by simp",
        "subgoal sorry",
        "subgoal using assms by blast",
        "done",
    ]


def test_replacement_accepts_an_isar_proof_for_one_subgoal():
    isar = "proof -\n  have 1 = 1 by simp\n  then show ?thesis by blast\nqed"
    assert fs.replacement_for(1, [isar]) == isar
    assert fs.replacement_for(2, [isar, "by simp"]) is None


def test_nitpick_verdict_parsing():
    assert st.nitpick_verdict("genuine:n = 2") == ("genuine", "n = 2")
    assert st.nitpick_verdict("none") == ("none", "")
    assert st.nitpick_verdict("") == ("", "")


# ---- stages on one target ----------------------------------------------------


def test_try0_settles_a_target_without_the_hammer():
    job = _job()
    r = job.results[0]
    m = _Manager([])
    s = _Session(
        {
            "ok": True,
            "subgoals": 1,
            "goal": "1 + 1 = 2",
            "shape": "atom",
            "split": 1,
            "try0": "by simp",
            "nitpick": "",
        }
    )
    run(st.run_target(m, job, r, s, None))
    assert r.outcome == "proved" and r.replacement == "by simp" and r.stage == "try0"
    assert m.calls == [] and s.probes == [(2, 1, 5, 10)]
    assert job.patched_text()[0] == 'lemma a: "P"\n  by simp\n'
    assert job.stage_counts() == {"try0": 1}


def test_genuine_counterexample_marks_the_target_false_and_skips_the_hammer():
    job = _job()
    r = job.results[0]
    m = _Manager([])
    s = _Session(
        {
            "ok": True,
            "subgoals": 1,
            "goal": "n < 5",
            "shape": "all",
            "split": 1,
            "try0": "",
            "nitpick": "genuine:n = 5",
        }
    )
    run(st.run_target(m, job, r, s, None))
    assert r.outcome == "false" and r.stage == "nitpick" and "n = 5" in r.reason and m.calls == []
    assert r.to_dict()["nitpick"] == "genuine" and job.stage_counts() == {"nitpick": 1}


def test_hammer_runs_after_try0_fails_and_isar_retry_is_asked_once():
    job = _job()
    r = job.results[0]
    failed = fs.StepResult(1, "none", lines=["e: One-line proof reconstruction failed"], subgoals=1)
    isar_ok = fs.StepResult(
        1,
        "proved",
        method="proof -\n  show ?thesis by simp\nqed",
        subgoals=1,
        checked="proof -\n  show ?thesis by simp\nqed",
    )  # its check accepted it
    m = _Manager([failed, isar_ok])
    s = _Session(
        {
            "ok": True,
            "subgoals": 1,
            "goal": "g",
            "shape": "atom",
            "split": 1,
            "try0": "",
            "nitpick": "none",
        }
    )
    run(st.run_target(m, job, r, s, None))
    assert m.calls == [(3, 1, False), (3, 1, True)]
    assert r.outcome == "proved" and r.stage == "isar" and r.replacement.startswith("proof -")


def test_plain_failure_is_not_retried_and_a_conjunction_is_split():
    job = _job()
    r = job.results[0]
    m = _Manager([fs.StepResult(1, "none", lines=["No proof found", "Timed out"], subgoals=1)])
    s = _Session(
        {
            "ok": True,
            "subgoals": 1,
            "goal": "A ∧ B",
            "shape": "conj",
            "split": 2,
            "try0": "",
            "nitpick": "none",
        }
    )
    run(st.run_target(m, job, r, s, None))
    assert m.calls == [(3, 1, False)]
    assert (
        r.stage == "split"
        and r.outcome == "split"
        and r.replacement == fill_splits.split_skeleton(2)
    )
    assert "sorry" in job.patched_text()[0] and "subgoal sorry" in job.patched_text()[0]
    # an atom is not split; the stage is the hammer and the outcome its verdict
    job2 = _job()
    r2 = job2.results[0]
    m2 = _Manager([fs.StepResult(1, "timeout", lines=["Timed out"], subgoals=1)])
    s2 = _Session(
        {
            "ok": True,
            "subgoals": 1,
            "goal": "g",
            "shape": "atom",
            "split": 1,
            "try0": "",
            "nitpick": "unknown",
        }
    )
    run(st.run_target(m2, job2, r2, s2, None))
    assert r2.stage == "sledgehammer" and r2.outcome == "timeout" and r2.replacement is None


def test_split_is_off_when_disabled_or_multi_subgoal():
    job = _job(split=False)
    r = job.results[0]
    m = _Manager([fs.StepResult(1, "none", lines=["No proof found"], subgoals=1)])
    s = _Session(
        {
            "ok": True,
            "subgoals": 1,
            "goal": "A ∧ B",
            "shape": "conj",
            "split": 2,
            "try0": "",
            "nitpick": "",
        }
    )
    run(st.run_target(m, job, r, s, None))
    assert r.stage == "sledgehammer" and r.outcome == "none"


# ---- the second pass ----------------------------------------------------------


def test_finish_split_keeps_proved_leaves_and_reverts_an_empty_split():
    job = _job()
    r = job.results[0]
    r.stage, r.outcome, r.shape, r.split_k, r.replacement = (
        "split",
        "split",
        "conj",
        2,
        fill_splits.split_skeleton(2),
    )
    st.finish_split(r, ["by simp", None], None)
    assert (
        r.outcome == "split"
        and r.split_proved == 1
        and "subgoal by simp" in r.replacement
        and "subgoal sorry" in r.replacement
    )
    assert r.to_dict()["split"] == {"k": 2, "proved": 1}
    st.finish_split(r, ["by simp", "by blast"], None)
    assert r.outcome == "proved" and r.split_proved == 2 and "sorry" not in r.replacement
    st.finish_split(r, [None, None], "all timed out")
    assert r.outcome == "none" and r.replacement is None and "none proved" in r.reason


def test_leaf_results_are_grouped_under_their_split_in_document_order():
    a = SimpleNamespace(target=_target(index=3), split_k=2)
    b = SimpleNamespace(target=_target(index=9), split_k=1)
    leaves = [
        SimpleNamespace(target=SimpleNamespace(line=3), outcome="proved", replacement="by simp"),
        SimpleNamespace(target=SimpleNamespace(line=4), outcome="none", replacement=None),
        SimpleNamespace(target=SimpleNamespace(line=8), outcome="proved", replacement="by auto"),
    ]
    g = st.leaf_methods_by_split([a, b], leaves, {3: (2, 5), 9: (7, 9)})  # by line (audit F4)
    assert g == {3: ["by simp", None], 9: ["by auto"]}


def test_new_leaf_targets_are_the_subgoal_hosted_sorries():
    cmds = [
        {"i": 0, "kind": "lemma", "line": 1},
        {"i": 1, "kind": "apply", "line": 2},
        {"i": 2, "kind": "subgoal", "line": 3},
        {"i": 3, "kind": "sorry", "line": 3, "range": {"start": {"col": 9}, "end": {"col": 14}}},
        {"i": 4, "kind": "have", "line": 6},
        {"i": 5, "kind": "sorry", "line": 7, "range": {"start": {"col": 3}, "end": {"col": 8}}},
    ]
    leaves = st.new_leaf_targets(cmds)
    assert [t.index for t in leaves] == [3] and leaves[0].host_kind == "subgoal"


def test_run_split_pass_reloads_and_closes_out(monkeypatch):
    job = _job(text='lemma a: "A ∧ B"\n  sorry\n')
    r = job.results[0]
    r.stage, r.outcome, r.shape, r.split_k, r.replacement = (
        "split",
        "split",
        "conj",
        2,
        fill_splits.split_skeleton(2),
    )
    patched = job.patched_text()[0]
    assert "subgoal sorry" in patched

    class S:
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake
        last_chunk_report = None

        def _acquire_request(self) -> None:  # session_ops counts an operation: nothing to count
            pass

        def _release_request(self) -> None:
            pass

        def in_use_changed(self) -> None:  # an operation's start or end: nothing to rank
            pass

        def load_document(self, text, thy, imports, timeout, report):
            # the reloaded document: two subgoal-hosted sorries on lines 3 and 4
            self.last_chunk_report = {
                "report": {
                    "commands": [
                        {"i": 0, "kind": "lemma", "line": 1},
                        {"i": 1, "kind": "apply", "line": 2},
                        {"i": 2, "kind": "subgoal", "line": 3},
                        {
                            "i": 3,
                            "kind": "sorry",
                            "line": 3,
                            "range": {"start": {"col": 9}, "end": {"col": 14}},
                        },
                        {"i": 4, "kind": "subgoal", "line": 4},
                        {
                            "i": 5,
                            "kind": "sorry",
                            "line": 4,
                            "range": {"start": {"col": 9}, "end": {"col": 14}},
                        },
                    ]
                }
            }
            return SimpleNamespace(success=True)

        def fill_probe_at_command(self, *a):
            return {
                "ok": True,
                "subgoals": 1,
                "goal": "g",
                "shape": "atom",
                "split": 1,
                "try0": "",
                "nitpick": "",
            }

    m = _Manager(
        [
            fs.StepResult(1, "proved", method="by simp", subgoals=1, checked="by simp"),
            fs.StepResult(1, "none", lines=["No proof found"], subgoals=1),
        ]
    )
    monkeypatch.setattr(st, "run_with_memory_hooks", lambda call, sess, mgr: (call(), None))
    run(st.run_split_pass(m, job, S(), None, fs.TargetResult))
    assert len(job.leaf_results) == 2 and job.text.startswith('lemma a: "A ∧ B"')
    assert r.outcome == "split" and r.split_proved == 1
    final = job.patched_text()[0]
    assert "subgoal by simp" in final and "subgoal sorry" in final and final.count("sorry") == 1
    assert job.stage_counts() == {"split": 1}


# Round 3 fix-round review, the fill job (REVIEW_IMPL_ROUND3_ROUND2.md):
#
# - IR-47: the split pass reloaded its text with no strict check, so a strict timeout there was
#   kept, against Q1; it is now checked as the fill input was, and a refusal reverts the splits;
# - IR-53: an outdated snapshot was an unexplained `error` row with `subgoals: 0`, and try0 and
#   nitpick were skipped silently; such a target is now skipped with a reason;
# - IR-56: the previous job's done-callback cleared a new job's flag (reviewer L's `l5`).

OUTDATED = {"ok": False, "found": False, "subgoals": -1, "outdated": True, "error": "outdated"}


def test_ir53_an_outdated_probe_skips_the_target_with_a_reason() -> None:
    job = _job()
    r = job.results[0]
    m = _Manager([])
    run(st.run_target(m, job, r, _Session(OUTDATED), None))
    assert m.calls == [] and r.outcome == "skipped" and r.reason == st.OUTDATED_REASON
    assert r.to_dict()["subgoals"] == -1


def test_ir53_an_outdated_step_is_skipped_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class S:
        prover = functools.cached_property(prover_of)  # its prover's memory (tests/fakes/prover.py)
        fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

        def sledgehammer_at_command(self, *a: Any, **k: Any) -> Any:
            return OUTDATED

    async def start_op(session: Any, fn: Any, wait_s: float, take_slot: Any = None) -> Any:
        fut: "asyncio.Future[Any]" = asyncio.get_running_loop().create_future()
        fut.set_result(fn())
        return fut

    monkeypatch.setattr(session_ops, "start_op", start_op)
    monkeypatch.setattr(fs, "run_with_memory_hooks", lambda call, sess, mgr: (call(), None))
    # the registry over a pool with no ATP attribution
    mgr = fs.FillJobs(FakePool(atp=SimpleNamespace(track_sledgehammer=lambda sess: _Null())))
    job = _job()
    r = job.results[0]
    step = run(mgr._run_step(job, r.target, 1, S(), None))  # pylint: disable=protected-access
    assert step.outcome == "skipped" and step.reason == st.OUTDATED_REASON and step.subgoals == -1


# what session_ops reads of a session: its request count and the hook of an operation's start
# and end (nothing to count or rank here)
_OPS = dict(
    _acquire_request=lambda: None, _release_request=lambda: None, in_use_changed=lambda: None
)


class _Null:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *a: Any) -> None:
        return None


def _split_job() -> Any:
    job = _job(text='lemma a: "A ∧ B"\n  sorry\n')
    r = job.results[0]
    r.stage, r.outcome, r.shape, r.split_k, r.replacement = (
        "split",
        "split",
        "conj",
        2,
        fill_splits.split_skeleton(2),
    )
    return job, r


def test_ir47_a_strict_refusal_of_the_reload_reverts_the_splits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    checked: List[bool] = []

    def refuse(sess: Any, **kw: Any) -> Any:
        checked.append(kw.get("refuse_oracles", False))
        raise StrictRefused(["fact `x` rests on cooper"])

    monkeypatch.setattr(strict_steps, "check_document", refuse)
    monkeypatch.setattr(st, "run_with_memory_hooks", lambda call, sess, mgr: (call(), None))
    job, r = _split_job()
    sess = SimpleNamespace(
        last_chunk_report={"report": {"commands": []}},
        load_document=lambda *a: SimpleNamespace(success=True),
        **_OPS,
    )
    run(st.run_split_pass(_Manager([]), job, sess, None, fs.TargetResult))
    assert checked == [False]  # every strict refusal of the reload is raised by load() (IR-61)
    assert "the strict check refused the reload" in (r.reason or ""), r.reason


def test_ir47_permissive_reloads_are_not_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", True)
    monkeypatch.setattr(strict_steps, "check_document", lambda *a, **k: pytest.fail("checked"))
    monkeypatch.setattr(st, "run_with_memory_hooks", lambda call, sess, mgr: (call(), None))
    job, r = _split_job()
    sess = SimpleNamespace(
        last_chunk_report={"report": {"commands": []}},
        load_document=lambda *a: SimpleNamespace(success=True),
        **_OPS,
    )
    run(st.run_split_pass(_Manager([]), job, sess, None, fs.TargetResult))
    assert "refused the reload" not in (r.reason or "") and job.error is None


def test_ir56_an_old_jobs_callback_leaves_a_new_jobs_flag() -> None:
    async def go() -> None:
        session = SimpleNamespace()
        gate = asyncio.Event()

        async def job1() -> None:
            return None  # its last step: the job's status already reads "done" inside it

        async def job2() -> None:
            await gate.wait()

        t1 = asyncio.ensure_future(job1())
        session_ops.mark_fill_job(session, t1)
        started: List[Any] = []

        async def new_request() -> None:  # a POST …/fill_sorries in the same loop turn
            t2 = asyncio.ensure_future(job2())
            session_ops.mark_fill_job(session, t2)
            started.append(t2)

        asyncio.ensure_future(new_request())
        for _ in range(3):
            await asyncio.sleep(0)
        assert t1.done() and not started[0].done()
        assert session.fill_job_active is True  # the old callback did not clear it
        gate.set()
        await started[0]
        await asyncio.sleep(0)
        assert session.fill_job_active is False

    asyncio.run(go())

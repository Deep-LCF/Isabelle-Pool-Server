"""Round 3 W-round review IR-61 (REVIEW_IMPL_ROUND3_ROUND3.md): a strict split-pass reload
that timed out was named "reload refused by the strict check", and the document reset that
came with it (and with every strict refusal of the reload, Q1) was reported nowhere; the job
ended `done`. Owner, 2026-11-17: the job ends `status: "error"`, its `error` says what stopped
the reload and that the document was reset, and its rows and `patched_text` stay (the pass-1
proofs kept, the splits reverted).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List

import pytest

from server.app.core.config import Server
from server.app.errors import StrictRefused
from server.app.fill import fill_sorries as fs
from server.app.fill import fill_splits
from server.app.fill import fill_stages as st
from server.app.strict import strict_steps
from tests.fakes.hosts import FakePool
from tests.fill.test_fill_stages import _job, _Manager, run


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


def _sess(timed_out: bool, resets: List[int]) -> Any:
    return SimpleNamespace(
        last_chunk_report={"report": {"commands": [], "timed_out": timed_out}},
        load_document=lambda *a: SimpleNamespace(success=not timed_out),
        backend=SimpleNamespace(raw=SimpleNamespace(reset=lambda: resets.append(1))),
        _call_backend=lambda fn, timeout=None: fn(),
        _reset_bookkeeping=lambda: None,
        # session_ops: the request count and the hook of an operation's start and end
        _acquire_request=lambda: None,
        _release_request=lambda: None,
        in_use_changed=lambda: None,
    )


@pytest.fixture(autouse=True)
def strict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", False)
    monkeypatch.setattr(st, "run_with_memory_hooks", lambda call, sess, mgr: (call(), None))


def test_a_timed_out_reload_says_it_timed_out_and_that_the_document_was_reset() -> None:
    resets: List[int] = []
    job, r = _split_job()
    run(st.run_split_pass(_Manager([]), job, _sess(True, resets), None, fs.TargetResult))
    assert resets == [1]  # the real check_document reset it (Q1)
    assert "did not finish within its timeout" in (r.reason or "") and "refused" not in r.reason
    assert job.error and "did not finish" in job.error and "document was reset" in job.error
    assert r.replacement is None and r.outcome == "none"  # the split was reverted


def test_a_refused_reload_says_the_document_was_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(sess: Any, **kw: Any) -> Any:
        raise StrictRefused(["line 3: `eval`"])  # check_document has reset the document

    monkeypatch.setattr(strict_steps, "check_document", refuse)
    job, r = _split_job()
    run(st.run_split_pass(_Manager([]), job, _sess(False, []), None, fs.TargetResult))
    assert "line 3: `eval`" in (r.reason or "")
    assert job.error and "line 3: `eval`" in job.error and "document was reset" in job.error


def test_the_job_ends_in_error_and_keeps_its_results(monkeypatch: pytest.MonkeyPatch) -> None:
    job, r = _split_job()
    proved = fs.TargetResult(target=r.target)
    proved.outcome, proved.replacement = "proved", "by simp"

    async def no_pass(*a: Any, **k: Any) -> None:
        return None

    async def failed_reload(self: Any, j: Any, session: Any, slots: Any) -> None:
        j.error = "split pass: the strict check could not run (x); the document was reset"

    monkeypatch.setattr(st, "run_pass", no_pass)
    monkeypatch.setattr(fs.FillJobs, "_run_split_pass", failed_reload)
    mgr = fs.FillJobs(FakePool(slots=None))  # a pool with no slots (no step runs)
    run(mgr._run_fill(job, SimpleNamespace()))  # pylint: disable=protected-access
    body = job.to_dict()
    assert body["status"] == "error" and "document was reset" in body["error"]
    assert len(body["results"]) == 1 and "patched_text" in body

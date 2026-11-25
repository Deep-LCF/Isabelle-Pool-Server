"""B6 of the round-2 fixes (``BUILDER_BRIEF_ROUND2_FIXES.md`` Part B; owner, 2026-11-21, decision 3
= the reviewer's M6): memscale's recovery measurement and T6's larger-budget try come back, gated
by the server's memory facts, not by a timer. Each reads ``GET /api/v1/memory`` until it says the
call would be admitted, then tries ONCE. The read is a poll of the facts (an interval and an
upper bound, both named constants), not a retry of the call; a bound reached is recorded and
the call is not tried. The 60 s close retry stays removed.

The facts' shape is the main builder's (round 4): ``admission: {sessions: {<field>: {admit,
headroom_mb}}, build: {admit, headroom_mb}}``, ``suspension: {active, since, cause,
sessions_marked}``, ``suspended`` in each session row. Fakes only: no server, no tool."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "evaluation" / "memory_scaling", ROOT / "evaluation" / "training_metrics"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from memscale import experiments  # noqa: E402
from tests.test_memscale_experiments import FakeIPS, _workload  # noqa: E402
from tests.test_trainmetrics_t6 import Fake, _cell, _events, _setup  # noqa: E402


def _facts(admit: bool, *, field: str = "HOL", state: str = "ok") -> Dict[str, Any]:
    return {"state": state, "memory": {"used_mb": 1.0},
            "admission": {"sessions": {field: {"admit": admit, "headroom_mb": 100.0 if admit else -5.0}},
                          "build": {"admit": admit, "headroom_mb": 0.0}},
            "suspension": {"active": False, "since": None, "cause": None, "sessions_marked": 0},
            "evictable": [], "leased": []}


def _gate_mod() -> Any:
    from memscale import admission  # pylint: disable=import-outside-toplevel
    return admission


def _no_sleep(monkeypatch: Any) -> List[float]:
    waits: List[float] = []

    async def no_sleep(s: float, *_a: Any) -> None:
        waits.append(s)

    monkeypatch.setattr(experiments.asyncio, "sleep", no_sleep)
    return waits


class _Watched(FakeIPS):
    """FakeIPS whose memory facts come from ``answers`` in order (the last one repeats); every
    read and every session start after the release go into one ``log``."""

    def __init__(self, answers: List[Any], refuse_at: int = 3, before: Any = None) -> None:
        super().__init__(refuse_at=refuse_at)
        self.answers, self.log, self.reads = list(answers), [], 0
        self.before = _facts(False) if before is None else before  # E3's check at the start
        self.before_reads = 0

    async def memory_rows(self) -> Dict[str, Any]:
        if not self.released:  # round 5 (D4): E3 reads the facts once before its first session
            self.before_reads += 1
            return self.before
        ans = self.answers[min(self.reads, len(self.answers) - 1)]
        self.reads += 1
        self.log.append(("read", self.reads))
        if isinstance(ans, BaseException):
            raise ans
        return ans

    async def start_session(self, i: int) -> None:
        if self.released:
            self.log.append(("start", i))
        await super().start_session(i)


def _pressure(monkeypatch: Any, tmp_path: Path, drv: Any, **kw: Any) -> Dict[str, Any]:
    monkeypatch.setattr(experiments, "_dmesg_oom", lambda: [])
    return asyncio.run(experiments.pressure(drv, _workload(tmp_path), tmp_path / "p",
                                            max_sessions=10, **kw))


def test_b6_memscale_recovery_waits_for_the_server_then_tries_once(monkeypatch: Any,
                                                                   tmp_path: Path) -> None:
    """No try until the endpoint admits; exactly one try after (the brief's test)."""
    waits = _no_sleep(monkeypatch)
    drv = _Watched([_facts(False), _facts(False), _facts(True)])
    body = _pressure(monkeypatch, tmp_path, drv)
    assert drv.log == [("read", 1), ("read", 2), ("read", 3), ("start", 4)], drv.log
    admission = _gate_mod()
    assert waits == [admission.ADMIT_POLL_S] * 2
    gate = body["recovery_gate"]
    assert gate["decision"] == "admitted" and gate["polls"] == 3 and gate["read_errors"] == 0
    assert gate["max_s"] == admission.ADMIT_MAX_S and gate["poll_s"] == admission.ADMIT_POLL_S
    assert body["recovery_s"] is not None and body["recovery_admit_s"] is not None
    assert body["recovery_s"] >= body["recovery_admit_s"] and "recovery_try_s" in body
    assert body["outcome"] == "ok" and "recovery_error" not in body


def test_b6_memscale_a_bound_reached_is_recorded_and_not_tried(monkeypatch: Any,
                                                               tmp_path: Path) -> None:
    _no_sleep(monkeypatch)
    drv = _Watched([_facts(False)])
    body = _pressure(monkeypatch, tmp_path, drv, admit_poll_s=1.0, admit_max_s=0.0)
    assert not any(x[0] == "start" for x in drv.log) and drv.reads == 1
    assert body["recovery_gate"]["decision"] == "bound_reached"
    assert body["recovery_s"] is None and "bound reached" in body["recovery_error"]
    assert body["recovery_admit_s"] is None


def test_b6_memscale_the_field_is_the_workload_s(monkeypatch: Any, tmp_path: Path) -> None:
    """The admission row read is the workload's field (HOL here), not another field's."""
    _no_sleep(monkeypatch)
    other_field = _facts(True, field="HOL-Analysis")
    other_field["admission"]["sessions"]["HOL"] = {"admit": False, "headroom_mb": -1.0}
    drv = _Watched([other_field, _facts(True)])
    body = _pressure(monkeypatch, tmp_path, drv)
    assert drv.log == [("read", 1), ("read", 2), ("start", 4)]
    assert body["recovery_gate"]["polls"] == 2


def test_b6_memscale_a_failed_read_is_counted_and_the_wait_goes_on(monkeypatch: Any,
                                                                  tmp_path: Path) -> None:
    _no_sleep(monkeypatch)
    drv = _Watched([{"error": "ConnectError"}, httpx.ReadTimeout("t"), _facts(True)])
    body = _pressure(monkeypatch, tmp_path, drv)
    gate = body["recovery_gate"]
    assert gate["decision"] == "admitted" and gate["read_errors"] == 2 and gate["polls"] == 1
    assert drv.log[-1] == ("start", 4)


def test_b6_memscale_a_server_without_the_facts_gives_no_word_and_no_try(monkeypatch: Any,
                                                                        tmp_path: Path) -> None:
    """Round 5 (D4; owner, 2026-11-23, Q6 (ii) (a)): a gate that meets facts with no
    ``admission`` (an IPS server older than round 4, past E3's check at the start) records
    ``no_admission_facts`` and does not try; before, it tried once at once."""
    waits = _no_sleep(monkeypatch)
    drv = _Watched([{"state": "ok", "memory": {}}])
    body = _pressure(monkeypatch, tmp_path, drv)
    assert drv.log == [("read", 1)] and waits == []
    assert body["recovery_gate"]["decision"] == "no_admission_facts"
    assert body["recovery_s"] is None and "recovery_try_s" not in body


def test_b6_memscale_a_tool_with_no_memory_endpoint_is_tried_once(monkeypatch: Any,
                                                                  tmp_path: Path) -> None:
    """PIDE: no memory endpoint by design: one try, recorded ``ungated`` (round 5, D4;
    ``no_endpoint`` before)."""
    _no_sleep(monkeypatch)
    drv = FakeIPS(refuse_at=3)
    body = _pressure(monkeypatch, tmp_path, drv)
    assert body["recovery_gate"]["decision"] == "ungated" and body["recovery_s"] is not None
    assert body["admission_preflight"]["gate"] == "ungated"


def test_b6_memscale_cli_takes_the_bounds(monkeypatch: Any) -> None:
    from memscale import run_experiment  # pylint: disable=import-outside-toplevel
    seen: Dict[str, Any] = {}

    async def fake_amain(args: Any) -> int:
        seen.update(vars(args))
        return 0

    monkeypatch.setattr(run_experiment, "amain", fake_amain)
    monkeypatch.setattr(run_experiment.os, "chdir", lambda _p: None)
    run_experiment.main(["--exp", "pressure", "--tool", "ips", "--heap", "HOL"])
    admission = _gate_mod()
    assert seen["admit_poll_s"] == admission.ADMIT_POLL_S
    assert seen["admit_max_s"] == admission.ADMIT_MAX_S


# --- T6: the larger-budget try of a failed advance, gated by the facts --------------------------


class _T6(Fake):
    """The T6 fake server with memory facts. The reads between block 0's second verify (its
    failed advance) and its next verify answer from ``answers`` (the last one repeats) and go
    into ``log`` with block 0's verify calls; the cell's tier poller's reads outside that window
    answer free facts."""

    def __init__(self, originals: Any, answers: List[Any], block: str, **kw: Any) -> None:
        super().__init__(originals, **kw)
        self.answers, self.block, self.log, self.reads = list(answers), block, [], 0
        self.block_verifies = 0

    async def memory_status(self) -> Dict[str, Any]:
        if self.block_verifies != 2:
            return _step_facts(False)  # the tier poller
        ans = self.answers[min(self.reads, len(self.answers) - 1)]
        self.reads += 1
        self.log.append("read")
        return ans

    async def verify_chunk(self, sid: str, chunk: str, timeout: Any = None, **kw: Any) -> Any:
        if chunk == self.block:
            self.block_verifies += 1
            self.log.append(f"verify@{timeout}")
        return await super().verify_chunk(sid, chunk, timeout, **kw)


def _step_facts(suspended: bool, state: str = "ok") -> Dict[str, Any]:
    """Round 5's shape (B6): ``suspended`` on the session's row in ``sessions`` and ``leased``."""
    facts = _facts(True, state=state)
    row = {"session_id": "s1", "leased": True, "suspended": suspended}
    facts["sessions"] = [row]
    facts["leased"] = [row]
    facts["suspension"] = {"active": suspended, "since": None, "cause": None,
                           "sessions_marked": int(suspended)}
    return facts


def _t6_bounds(monkeypatch: Any, max_s: float = 600.0) -> None:
    from trainmetrics import t6_core  # pylint: disable=import-outside-toplevel
    monkeypatch.setattr(t6_core, "ADMIT_POLL_S", 0.0)  # no real sleep in the test
    monkeypatch.setattr(t6_core, "ADMIT_MAX_S", max_s)


def test_b6_t6_a_failed_advance_waits_for_the_server_then_tries_once(monkeypatch: Any,
                                                                     tmp_path: Path) -> None:
    """The corpus candidate and the first advance of block 0 fail; the server first says the
    session is suspended at critical (twice), then the tier drops: it would run the step. One
    try at 600 s after that, which proves; the file goes on (round 5: a suspended session's
    step runs below critical, re-audit EVAL3-1)."""
    _t6_bounds(monkeypatch)
    files, census, originals = _setup(tmp_path, names=("Ta",))
    block = files[0].blocks[0]
    srv = _T6(originals, [_step_facts(True, "critical"), _step_facts(True, "critical"),
                          _step_facts(True)], block, flaky={block: 2})
    body = _cell(tmp_path, srv, files, census, workers=1)
    at_600 = [i for i, x in enumerate(srv.log) if x == "verify@600.0"]
    reads = [i for i, x in enumerate(srv.log) if x == "read"]
    assert len(at_600) == 1 and len(reads) == 3 and max(reads) < at_600[0], srv.log
    ev = _events(tmp_path)
    (wait,) = [e for e in ev if e["kind"] == "admit_wait"]
    assert wait["decision"] == "admitted" and wait["polls"] == 3 and wait["index"] == 0
    adv = [e for e in ev if e["kind"] == "advance" and e.get("index") == 0]
    assert [bool(e.get("retried")) for e in adv] == [False, True] and adv[1]["proved"]
    assert adv[1]["budget_s"] == 600.0
    s = body["summary"]
    assert s["advances"]["retried"] == 1 and not s["stopped"]
    assert s["advances"]["admit_waits"]["n"] == 1
    assert s["advances"]["admit_waits"]["by_decision"] == {"admitted": 1}


def test_b6_t6_a_bound_reached_stops_the_file_without_a_try(monkeypatch: Any,
                                                            tmp_path: Path) -> None:
    _t6_bounds(monkeypatch, max_s=0.0)
    files, census, originals = _setup(tmp_path, names=("Ta",))
    block = files[0].blocks[0]
    srv = _T6(originals, [_step_facts(True, "critical")], block, flaky={block: 2})
    body = _cell(tmp_path, srv, files, census, workers=1)
    assert "verify@600.0" not in srv.log  # (the cell's tier poller reads once more at its end)
    assert body["summary"]["stopped"] == [("Ta", 0, "advance_failed")]
    (wait,) = [e for e in _events(tmp_path) if e["kind"] == "admit_wait"]
    assert wait["decision"] == "bound_reached" and wait["polls"] == 1
    assert body["summary"]["advances"]["admit_waits"]["bound_reached"] == 1


def test_b6_t6_the_one_try_that_fails_stops_the_file(monkeypatch: Any, tmp_path: Path) -> None:
    """Exactly one try at the maximum budget: if it does not prove, the file stops."""
    _t6_bounds(monkeypatch)
    files, census, originals = _setup(tmp_path, names=("Ta",))
    block = files[0].blocks[0]
    srv = _T6(originals, [_step_facts(False)], block, flaky={block: 3})
    body = _cell(tmp_path, srv, files, census, workers=1)
    assert srv.log.count("verify@600.0") == 1
    assert body["summary"]["stopped"] == [("Ta", 0, "advance_failed")]


@pytest.mark.parametrize("facts,want", [
    (_step_facts(False), True),
    (_step_facts(True), True),  # below critical the step runs (EVAL3-1)
    (_step_facts(True, "critical"), False),
    (_step_facts(False, "critical"), True),  # not marked: a step has no memory check
    ({**_facts(True), "sessions": [], "suspension": {"active": False}}, True),  # not in the pool
    ({**_facts(True), "sessions": [], "suspension": {"active": True}}, True),  # another's mark
    ({"state": "ok", "leased": []}, None),  # a server before round 4
], ids=["free", "suspended", "suspended at critical", "critical", "no row, no suspension",
        "no row, a suspension", "no facts"])
def test_b6_step_admits(facts: Dict[str, Any], want: Any) -> None:
    assert _gate_mod().step_admits(facts, "s1") is want


def test_b6_the_close_retry_stays_removed(monkeypatch: Any) -> None:
    """``replay.close_all`` closes each session once (E3); B6 brings back no close retry."""
    from tests.test_round2_decisions_eval import test_e3_close_all_closes_each_session_once
    test_e3_close_all_closes_each_session_once(monkeypatch)

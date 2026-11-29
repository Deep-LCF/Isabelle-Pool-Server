"""The judge of a prover's end (``memory.prover_judge``): one pure function from a dead prover's
records, the trigger and the memory facts to the caller's answer, tested as a table. No I/O, no
session. ``docs/MEMORY.md``, "A prover's death".

The kill rule (the common procedure of supervisors): a kill by signal 9 is a
memory death only when the cgroup's OOM-kill count rose since the prover was last seen alive;
otherwise a death with ``killed_by: signal_9``, ``memory_cause: unknown`` and words that say the
server cannot tell who sent it."""

from __future__ import annotations

import time
from typing import Any, Dict

import pytest

from server.app.memory import prover_judge
from server.app.memory.prover_judge import Facts, Trigger, judge
from server.app.memory.prover_records import PolyLine, Record

T0 = time.time()
ROS = "Run out of store - interrupting threads"
FTR = "Failed to recover - exiting"
K137 = dict(rc=137, rc_text="Return code: 137 (KILL SIGNAL)")
E1 = dict(rc=1, rc_text="Return code: 1 (ERROR)")
E143 = dict(rc=143, rc_text="Return code: 143 (TERMINATION SIGNAL)")
ROSE = dict(oom_before=3, oom_after=4)
BEFORE = (PolyLine(ROS, T0 - 60), PolyLine(FTR, T0 - 55))  # printed before this call began
OLD_ROS = (PolyLine(ROS, T0 - 600),)  # an old line the prover recovered from
NOW_ROS = (PolyLine(ROS, T0 + 1),)
STEP = Trigger(what="a step", reports=True, since=T0)
READ = Trigger(what="a proof-state read", reports=False, since=T0)
WARN = Facts(tier="warning")
CRIT = Facts(tier="critical")
GW_OOM = 'the gateway JVM ran out of memory (thread "x" died: java.lang.OutOfMemoryError)'
HEDGED = "cannot tell who sent it"

ROWS: Dict[str, Any] = {
    # name: (record, trigger, facts, expected fields; "_in" / "_out" check a text)
    "kill_no_oom_count_on_a_report_route": (
        Record(**K137),
        STEP,
        WARN,
        dict(
            memory=False,
            status=200,
            error_kind="prover_died",
            state="discarded",
            retry="new_session",
            memory_scope=None,
            stopped_by="session_lost",
            killed_by="signal_9",
            memory_cause="unknown",
            detail_in=["killed by signal 9", HEDGED, "Return code: 137 (KILL SIGNAL)"],
            detail_out=["ran out of memory", "OOM killer does"],
            why_in=["killed by signal 9", HEDGED, "so the server discarded it"],
        ),
    ),
    "kill_no_oom_count_elsewhere": (
        Record(**K137),
        READ,
        WARN,
        dict(
            memory=False,
            status=404,
            state="discarded",
            retry="new_session",
            killed_by="signal_9",
            memory_cause="unknown",
            detail_in=[HEDGED],
        ),
    ),
    "kill_no_oom_count_at_critical": (
        Record(**K137),
        READ,
        CRIT,
        dict(memory=False, status=404, memory_cause="unknown"),
    ),
    "kill_oom_count_rose": (
        Record(**K137, **ROSE),
        READ,
        WARN,
        dict(
            memory=True,
            status=503,
            state="discarded",
            retry="unknown",
            memory_scope="container",
            stopped_by="memory_error",
            killed_by="signal_9",
            memory_cause="kernel_oom_kill",
            detail_in=[
                "a proof-state read failed",
                "killed by signal 9",
                "OOM-kill count",
                "Return code: 137 (KILL SIGNAL)",
            ],
            why_in=["killed by signal 9", "OOM-kill count", "so the server discarded it"],
        ),
    ),
    "kill_oom_count_unchanged": (
        Record(**K137, oom_before=4, oom_after=4),
        STEP,
        WARN,
        dict(memory=False, status=200, killed_by="signal_9", memory_cause="unknown"),
    ),
    "exit_line_before_the_call": (
        Record(**E1, lines=BEFORE),
        STEP,
        WARN,
        dict(
            memory=True,
            status=503,
            memory_scope="prover_cap",
            memory_cause="poly_ml_out_of_store",
            killed_by=None,
            detail_in=["a step ran out of memory", FTR],
            detail_out=["could not read"],
            why_in=["ran out of memory and died (Poly/ML: " + FTR],
        ),
    ),
    "exit_line_at_critical": (
        Record(**E1, lines=BEFORE),
        STEP,
        CRIT,
        dict(memory_scope="container"),
    ),
    "exit_line_then_kill": (
        Record(**K137, lines=BEFORE),
        STEP,
        WARN,
        dict(  # Poly/ML exits 1
            memory=False, status=200, killed_by="signal_9", memory_cause="unknown"
        ),
    ),
    "exit_line_then_oom_kill": (
        Record(**K137, lines=BEFORE, **ROSE),
        STEP,
        WARN,
        dict(memory=True, memory_cause="kernel_oom_kill", memory_scope="container"),
    ),
    "exit_line_end_unreadable": (
        Record(rc=None, lines=BEFORE),
        STEP,
        WARN,
        dict(memory=True, memory_cause="poly_ml_out_of_store"),
    ),
    "exit_line_then_rc2": (
        Record(rc=2, rc_text="Return code: 2 (FAILURE)", lines=BEFORE),
        STEP,
        WARN,
        dict(memory=False, status=200),
    ),
    "line_in_the_call_then_rc1": (
        Record(**E1, lines=NOW_ROS),
        STEP,
        WARN,
        dict(memory=True, memory_scope="prover_cap", detail_in=[ROS]),
    ),
    "old_recovered_line_then_kill": (
        Record(**K137, lines=OLD_ROS),
        STEP,
        WARN,
        dict(
            memory=False,
            status=200,
            killed_by="signal_9",
            memory_cause="unknown",
            why_in=["killed by signal 9", HEDGED],
        ),
    ),
    "old_recovered_line_then_rc1": (
        Record(**E1, lines=OLD_ROS),
        STEP,
        WARN,
        dict(
            memory=False,
            status=200,
            error_kind="prover_died",
            state="discarded",
            retry="new_session",
            detail_in=["Return code: 1 (ERROR)"],
        ),
    ),
    "rc1_on_a_report_route": (
        Record(**E1),
        STEP,
        WARN,
        dict(
            memory=False,
            status=200,
            error_kind="prover_died",
            state="discarded",
            retry="new_session",
            stopped_by="session_lost",
            memory_scope=None,
            killed_by=None,
            memory_cause=None,
            detail_in=["prover process died", "Return code: 1 (ERROR)"],
            why_in=["its prover process died", "Return code: 1 (ERROR)"],
        ),
    ),
    "rc1_elsewhere": (
        Record(**E1),
        READ,
        WARN,
        dict(
            memory=False,
            status=404,
            state="discarded",
            retry="new_session",
            detail_in=["Return code: 1 (ERROR)"],
        ),
    ),
    "rc143": (
        Record(**E143),
        READ,
        WARN,
        dict(memory=False, status=404, detail_in=["Return code: 143"]),
    ),
    "memory_record_unreadable_rc1": (
        Record(**E1, readable=False),
        STEP,
        WARN,
        dict(
            memory=False,
            status=200,
            error_kind="prover_died",
            memory_record="unreadable",
            detail_in=["could not read", "memory", "Return code: 1 (ERROR)"],
            why_in=["could not read", "memory"],
        ),
    ),
    "memory_record_unreadable_kill": (
        Record(**K137, readable=False),
        STEP,
        WARN,
        dict(
            memory=False,
            status=200,
            killed_by="signal_9",
            memory_cause="unknown",
            memory_record="unreadable",
            detail_in=["could not read", HEDGED],
        ),
    ),
    "memory_record_unreadable_kill_oom_rose": (
        Record(**K137, readable=False, **ROSE),
        STEP,
        WARN,
        dict(memory=True, status=503, memory_scope="container", memory_record="unreadable"),
    ),
    "end_not_recorded": (
        Record(rc=None),
        READ,
        WARN,
        dict(
            memory=False,
            status=404,
            detail_in=["could not read how the prover ended"],
            why_in=["could not read how the prover ended"],
        ),
    ),
    "gateway_out_of_memory": (
        Record(gateway_end="replaced", gateway_cause=GW_OOM, gateway_memory=True),
        STEP,
        WARN,
        dict(
            memory=False,
            status=404,
            stopped_by="memory_error",
            memory_scope="gateway",
            memory_cause="gateway_out_of_memory",
            gateway_killed_by=None,
            why_in=["the server restarted its gateway (" + GW_OOM],
        ),
    ),
    "gateway_exited": (
        Record(gateway_end="replaced", gateway_cause="the gateway JVM exited with code 3"),
        STEP,
        WARN,
        dict(
            memory=False,
            status=404,
            stopped_by="session_lost",
            memory_scope=None,
            memory_cause=None,
            why_in=["the gateway JVM exited with code 3"],
        ),
    ),
    "gateway_killed_no_oom_count": (
        Record(gateway_end="replaced", gateway_cause="killed", gateway_killed=True),
        STEP,
        WARN,
        dict(
            status=404,
            stopped_by="session_lost",
            memory_scope=None,
            memory_cause="unknown",
            killed_by=None,
            gateway_killed_by="signal_9",
            why_in=["the gateway JVM was killed by signal 9", HEDGED],
        ),
    ),
    "gateway_killed_oom_count_rose": (
        Record(gateway_end="replaced", gateway_cause="killed", gateway_killed=True, **ROSE),
        STEP,
        WARN,
        dict(
            status=404,
            stopped_by="memory_error",
            memory_scope="gateway",
            memory_cause="kernel_oom_kill",
            killed_by=None,
            gateway_killed_by="signal_9",
        ),
    ),
    "death_found_before_the_call": (
        Record(**E1, lines=BEFORE),
        Trigger("a step", True, T0, False),
        WARN,
        dict(
            memory=True,
            call_ran=False,
            detail_in=["a step did not run", FTR],
            why_in=["ran out of memory and died (Poly/ML: " + FTR],
        ),
    ),
}


@pytest.mark.parametrize("name", list(ROWS))
def test_row(name: str) -> None:
    record, trigger, facts, want = ROWS[name]
    got = judge(record, trigger, facts)
    for key, value in want.items():
        if key.endswith("_in"):
            text = getattr(got, key[:-3])
            for word in value:
                assert word in text, (name, key, word, text)
        elif key.endswith("_out"):
            text = getattr(got, key[:-4])
            for word in value:
                assert word not in text, (name, key, word, text)
        else:
            have = getattr(got, key)
            have = getattr(have, "value", have)
            assert have == value, (name, key, have, value)


def test_the_judge_is_pure() -> None:
    """The same input gives the same answer, and the record is not changed."""
    record = Record(**K137)
    assert judge(record, STEP, WARN) == judge(record, STEP, WARN)
    assert record == Record(**K137)


@pytest.mark.parametrize("window", ["life", "call"])
def test_the_dead_prover_window_has_both_values(monkeypatch: Any, window: str) -> None:
    """The switch-back rule keeps both values: "life" reads Poly/ML's memory exit anywhere since
    the prover started (a kept run that died between calls is memory); "call" reads only the
    lines printed since the call began."""
    monkeypatch.setattr(prover_judge, "DEAD_PROVER_WINDOW", window)
    got = judge(Record(**E1, lines=BEFORE), STEP, WARN)
    assert got.memory is (window == "life")
    assert (got.memory_cause == "poly_ml_out_of_store") is (window == "life")
    assert judge(Record(**E1, lines=NOW_ROS), STEP, WARN).memory is True  # the call's own line


def test_a_death_found_before_the_call_names_no_text_of_it() -> None:
    got = judge(Record(**K137, **ROSE), Trigger("a proof-state read", False, T0, False), WARN)
    first = got.detail.split(";")[0]
    assert "did not run" in first and "ran out of memory" not in first and "failed" not in first
    assert got.fields() == {
        "killed_by": "signal_9",
        "memory_cause": "kernel_oom_kill",
        "memory_record": None,
        "call_ran": False,
        "gateway_killed_by": None,
    }
    hedged = judge(Record(**K137), Trigger("a proof-state read", False, T0, False), WARN)
    assert "did not run" in hedged.detail.split(";")[0] and hedged.call_ran is False


def test_no_answer_claims_memory_for_a_bare_signal_9() -> None:
    """No word of a bare kill's answer says it was memory (the rule-A words are gone)."""
    for trigger in (STEP, READ):
        got = judge(Record(**K137), trigger, WARN)
        for text in (got.detail, got.why, got.cause):
            assert "OOM killer does" not in text and "ran out of memory" not in text, text


# --- the record's facts, apart from the verdict's branch ------------------------------------------
def test_a_line_in_the_call_then_a_kill_says_killed_by_signal_9() -> None:
    """Poly/ML's line during the call, then a kill by signal 9: the verdict is the line's memory
    death, and ``killed_by`` is the record's code (137: signal 9)."""
    got = judge(Record(**K137, lines=NOW_ROS), STEP, WARN)
    assert got.memory and got.memory_cause == "poly_ml_out_of_store", got
    assert got.killed_by == "signal_9", got


def test_a_line_in_the_call_then_rc1_names_no_kill() -> None:
    got = judge(Record(**E1, lines=NOW_ROS), STEP, WARN)
    assert got.memory and got.killed_by is None, got


# --- a reset's new prover that did not start ---------------------------------------------------
START_LINE = "Session start failed for session='HOL': Session startup failed:"


@pytest.mark.parametrize("rose", [False, True], ids=["no_rise", "count_rose"])
def test_a_reset_start_failure_is_a_death_whose_cause_is_unknown(rose: bool) -> None:
    """The reset stopped the old prover and the JVM failed to start the new one: no prover runs.
    Isabelle records no exit for a prover that ends before its start completes, so the server
    cannot tell why: a death (never memory), ``memory_cause: unknown``, no kill; the count's rise
    during the call is said as a fact."""
    record = Record(start_failed=START_LINE, **(ROSE if rose else {}))
    for trigger, status in ((STEP, 200), (READ, 404)):
        got = judge(record, trigger, CRIT if rose else WARN)
        assert (got.memory, got.status, got.error_kind) == (False, status, "prover_died"), got
        assert (got.state.value, got.retry.value) == ("discarded", "new_session"), got
        assert (got.memory_cause, got.killed_by, got.memory_scope) == ("unknown", None, None)
        assert "did not start" in got.detail and START_LINE in got.detail, got.detail
        assert "did not start" in got.why and got.stopped_by == "session_lost", got.why
        assert ("OOM-kill count" in got.detail) is rose, got.detail
        assert "ran out of memory" not in got.detail, got.detail

"""The record of a dead prover (``memory.prover_records.read``): Isabelle's end is read first, with
its bounded wait, then Poly/ML's lines, so a memory exit Isabelle delivered with the end is seen;
when the code is 1 (Poly/ML's own exit code) and no exit line is there yet, the lines are read
once more after a short bound (as containerd reads its OOM record again after the exit). The
lines reach the JVM on Isabelle's dispatcher thread, after the ``Terminated`` phase is set."""
from __future__ import annotations

import time
from typing import Any

import pytest

from server.app.memory import prover_records
from server.app.smallstep.internal_models import SmallStepExecuteResult
from tests.fakes import prover_world as W
from tests.memory.test_memory_api import FACTS, api  # noqa: F401  (fixture)


def _dies(world: W.World, rc: int, late: Any, delay: float) -> Any:
    def step(*_a: Any, **_k: Any) -> Any:
        world.late_lines, world.late_delay = list(late), delay
        world.cur.die(rc)
        return SmallStepExecuteResult(success=False, output="", subgoals=[], execution_time=0.1,
                                      error="Interrupt")
    return step


def _step(api: Any, monkeypatch: Any, rc: int, late: Any, delay: float) -> Any:
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS, world)
    s = W.make_session(sm, world)
    s.execute_command = _dies(world, rc, late, delay)  # type: ignore[method-assign]
    began = time.time()
    body = api(sm).post(f"{W.U}/commands", json={"command": "by auto"}, headers=W.LEASE).json()
    return body, time.time() - began, world


@pytest.mark.parametrize("delay", [0.0, 0.1], ids=["with_the_end", "after_the_end"])
def test_poly_mls_exit_line_delivered_after_the_end_is_read(api: Any, monkeypatch: Any,
                                                           delay: float) -> None:
    body, _took, _world = _step(api, monkeypatch, 1, [W.ROS, W.FTR], delay)
    assert body["error"] == "memory_pressure" and W.FTR in body["detail"], body
    assert body["memory_cause"] == "poly_ml_out_of_store" and body["state"] == "discarded", body


def test_a_code_1_with_no_exit_line_is_read_twice_within_its_bound(api: Any,
                                                                  monkeypatch: Any) -> None:
    body, took, world = _step(api, monkeypatch, 1, [], 0.0)
    assert body["error_kind"] == "prover_died" and "Return code: 1 (ERROR)" in body["error"], body
    assert world.calls["store_lines_since"] == 2, world.calls  # once, then once more
    assert took < prover_records.EXIT_LINE_WAIT_S + 2.0, took


def test_another_code_is_read_once(api: Any, monkeypatch: Any) -> None:
    body, _took, world = _step(api, monkeypatch, 137, [], 0.0)
    assert body["error_kind"] == "prover_died" and body["killed_by"] == "signal_9", body
    assert world.calls["store_lines_since"] == 1, world.calls

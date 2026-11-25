"""D4 of the second fix round (``BUILDER_BRIEF_ROUND2_FIXES2.md`` Part D; owner, 2026-11-23,
Q6 (ii) (a); the re-audit's choice row 11): no word, no try.

- An IPS server whose ``GET /api/v1/memory`` has no ``admission`` is older than the memory
  facts: a wrong setup. The MCP-comparison preflight refuses it as the arbiter (exit status 3,
  no run folder); a T6 cell and memscale's E3 refuse it before they start (``outcome:
  refused``, nothing runs); a gate that meets such facts anyway does not try
  (``no_admission_facts``).
- A system with no memory endpoint by design (PIDE, I/Q, the Isabelle MCP) gets one try,
  recorded ``ungated`` (``no_endpoint`` before).
- A heap with no estimate row is not "no facts" (EVAL3-4): D2's fallback.

Before (``22733a5``): ``no_admission_facts`` and ``no_endpoint`` both tried once at once, with
no word, and nothing refused an old server. Fakes only: no server, no tool."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

from tests.eval_runner_world import MEMORY_FACTS, SERVER_ROOT, SOLVED, runner_world
from tests.test_round2_fixes_eval_d4 import _install, _mods, _problems, _refused, _run

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "evaluation" / "memory_scaling", ROOT / "evaluation" / "training_metrics"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from memscale import admission  # noqa: E402

OLD_MEMORY = {"state": "ok", "memory": {"used_mb": 1.0}, "builds_in_flight": {},
              "evictable": [], "leased": []}  # a server before round 4: no admission


async def _no_sleep(_s: float) -> None:
    return None


# --- the gate: no word, no try; no endpoint, one try recorded ungated -------------------------


def test_d4_a_gate_with_no_admission_facts_does_not_try() -> None:
    async def read() -> Dict[str, Any]:
        return OLD_MEMORY

    gate = asyncio.run(admission.wait_until_admitted(
        read, lambda f: admission.session_admits(f, "HOL"), sleep=_no_sleep))
    assert gate.decision == "no_admission_facts" and not gate.try_call and gate.polls == 1
    step = asyncio.run(admission.wait_until_admitted(
        read, lambda f: admission.step_admits(f, "s1"), sleep=_no_sleep))
    assert step.decision == "no_admission_facts" and not step.try_call


def test_d4_a_system_with_no_memory_endpoint_is_tried_once_ungated() -> None:
    gate = asyncio.run(admission.wait_until_admitted(
        None, lambda f: admission.session_admits(f, "HOL"), sleep=_no_sleep))
    assert gate.decision == "ungated" and gate.try_call and gate.polls == 0
    assert asyncio.run(admission.require_facts(None))["gate"] == "ungated"


@pytest.mark.parametrize("decision,tries", [("admitted", True), ("ungated", True),
                                            ("bound_reached", False),
                                            ("no_admission_facts", False)])
def test_d4_only_the_server_s_word_or_no_endpoint_tries(decision: str, tries: bool) -> None:
    assert admission.Gate(decision, 0.0, 0, 0, 5.0, 600.0).try_call is tries


@pytest.mark.parametrize("answer", [OLD_MEMORY, {"error": "ConnectError: refused"},
                                    RuntimeError("read timed out"), ["not", "a", "dict"]],
                         ids=["no admission", "a failed read", "an exception", "not JSON object"])
def test_d4_require_facts_refuses_an_ips_server_without_them(answer: Any) -> None:
    async def read() -> Any:
        if isinstance(answer, BaseException):
            raise answer
        return answer

    with pytest.raises(admission.FactsRefused) as info:
        asyncio.run(admission.require_facts(read))
    assert "GET /api/v1/memory" in str(info.value)


def test_d4_require_facts_passes_a_server_with_them() -> None:
    async def read() -> Dict[str, Any]:
        return MEMORY_FACTS

    out = asyncio.run(admission.require_facts(read))
    assert out == {"gate": "gated", "state": "ok", "enforced": True}


# --- the MCP-comparison preflight ------------------------------------------------------------


def test_d4_the_preflight_refuses_an_arbiter_with_no_memory_facts(monkeypatch: Any,
                                                                 tmp_path: Path) -> None:
    srv = _install(monkeypatch)
    srv.memory = dict(OLD_MEMORY)
    msg = _refused(monkeypatch, _problems(monkeypatch, tmp_path, ["Main"]))
    assert "no admission facts" in msg and "arbiter.gym_url" in msg, msg
    assert srv.posts == [] and srv.memory_gets == 1  # read once, before any probe


def test_d4_the_preflight_refuses_when_the_memory_facts_cannot_be_read(monkeypatch: Any,
                                                                      tmp_path: Path) -> None:
    srv = _install(monkeypatch)
    srv.memory = RuntimeError("404 not_found")
    msg = _refused(monkeypatch, _problems(monkeypatch, tmp_path, ["Main"]))
    assert "GET /api/v1/memory" in msg and "failed" in msg, msg
    assert srv.posts == []


def test_d4_the_preflight_keeps_the_memory_facts(monkeypatch: Any, tmp_path: Path) -> None:
    srv = _install(monkeypatch)
    out = _run(monkeypatch, _problems(monkeypatch, tmp_path, ["Main"]))
    assert out["memory"] == {"state": "ok", "enforced": True} and srv.memory_gets == 1


def test_d4_a_runner_refuses_an_arbiter_with_no_memory_facts(monkeypatch: Any, tmp_path: Path,
                                                             capsys: Any) -> None:
    world = runner_world(monkeypatch, tmp_path, "run_isabelle_pool_server", SOLVED, agent="done",
                         stale=False, preflight=True)
    arbiter, *_x = _mods(monkeypatch)
    real = arbiter.PoolAsyncClient

    class _Old(real):  # type: ignore[misc,valid-type]
        async def memory_status(self) -> Dict[str, Any]:
            return dict(OLD_MEMORY)

    monkeypatch.setattr(arbiter, "PoolAsyncClient", _Old)
    with pytest.raises(SystemExit) as info:
        arbiter.run_until_stopped(world.runner.main())
    err = capsys.readouterr().err
    assert info.value.code == 3 and "REFUSED" in err and "admission" in err, err
    assert world.run_dirs() == [] and world.rows() == [] and world.calls == []
    assert SERVER_ROOT["ml_mode"]  # GET / itself was fine


# --- T6: the cell's check before its window --------------------------------------------------


def test_d4_a_t6_cell_refuses_a_server_with_no_memory_facts(tmp_path: Path) -> None:
    from tests.test_trainmetrics_t6 import Fake, _cell, _setup  # noqa: PLC0415
    files, census, originals = _setup(tmp_path, names=("Ta",))
    srv = Fake(originals)

    async def old() -> Dict[str, Any]:
        return dict(OLD_MEMORY)

    srv.memory_status = old  # type: ignore[method-assign]
    body = _cell(tmp_path, srv, files, census, workers=1)
    assert body["outcome"] == "refused" and "no `admission`" in body["error"]
    assert srv.sessions == {} and not (tmp_path / "c" / "events.jsonl").exists()


def test_d4_a_t6_cell_with_the_facts_records_its_check(tmp_path: Path) -> None:
    from tests.test_trainmetrics_t6 import Fake, _cell, _setup  # noqa: PLC0415
    files, census, originals = _setup(tmp_path, names=("Ta",))
    body = _cell(tmp_path, Fake(originals), files, census, workers=1)
    assert body["outcome"] == "ok" and body["admission_preflight"]["gate"] == "gated"


def test_d4_t6_with_no_memory_endpoint_tries_the_advance_once_ungated(monkeypatch: Any,
                                                                      tmp_path: Path) -> None:
    """A client with no memory endpoint: the failed advance is tried once at 600 s, its
    ``admit_wait`` event says ``ungated``."""
    from trainmetrics import t6_core  # noqa: PLC0415
    from tests.test_trainmetrics_t6 import Fake, _cell, _events, _setup  # noqa: PLC0415
    monkeypatch.setattr(t6_core, "ADMIT_POLL_S", 0.0)
    files, census, originals = _setup(tmp_path, names=("Ta",))
    block = files[0].blocks[0]

    class _NoEndpoint(Fake):
        memory_status = None  # type: ignore[assignment]

    log: List[Any] = []
    srv = _NoEndpoint(originals, flaky={block: 2})
    real_verify = srv.verify_chunk

    async def verify(sid: str, chunk: str, timeout: Any = None, **kw: Any) -> Any:
        if chunk == block:
            log.append(timeout)
        return await real_verify(sid, chunk, timeout, **kw)

    srv.verify_chunk = verify  # type: ignore[method-assign]
    body = _cell(tmp_path, srv, files, census, workers=1)
    assert body["admission_preflight"]["gate"] == "ungated"
    assert log.count(600.0) == 1
    (wait,) = [e for e in _events(tmp_path) if e["kind"] == "admit_wait"]
    assert wait["decision"] == "ungated" and wait["polls"] == 0
    assert body["summary"]["advances"]["admit_waits"]["by_decision"] == {"ungated": 1}


# --- memscale E3: the check before the first session -----------------------------------------


def test_d4_memscale_e3_refuses_a_server_with_no_memory_facts(monkeypatch: Any,
                                                              tmp_path: Path) -> None:
    from tests.test_round2_fixes_eval_b6 import _pressure, _Watched  # noqa: PLC0415
    drv = _Watched([OLD_MEMORY], before=dict(OLD_MEMORY))
    body = _pressure(monkeypatch, tmp_path, drv)
    assert body["outcome"] == "refused" and "no `admission`" in body["error"]
    assert drv.started == [] and drv.loaded == [] and drv.stopped  # nothing ran; tool stopped
    assert drv.before_reads == 1 and "recovery_gate" not in body


def test_d4_memscale_e3_with_the_facts_records_its_check(monkeypatch: Any,
                                                         tmp_path: Path) -> None:
    from tests.test_round2_fixes_eval_b6 import _facts, _pressure, _Watched  # noqa: PLC0415
    drv = _Watched([_facts(True)])
    body = _pressure(monkeypatch, tmp_path, drv)
    assert body["outcome"] == "ok" and body["admission_preflight"]["gate"] == "gated"
    assert drv.before_reads == 1 and body["recovery_gate"]["decision"] == "admitted"

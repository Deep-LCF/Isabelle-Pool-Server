"""D2 of the second fix round (``BUILDER_BRIEF_ROUND2_FIXES2.md`` Part D; re-audit EVAL3-2,
EVAL3-4): memscale E3's recovery gate reads round 5's corrected admission facts (B3:
``admission.sessions[<field>].admit`` is the create path's own rule run dry: the relief by
evicting idle unleased sessions, the pool size, the release ledger), and a heap with no row of
its own is not "no facts": the default field's row answers, else the build's, and the gate
records which (``recovery_gate.fact``).

The reviewer's scratch tests ``r3audit_EVAL/test_eval_r3.py::test_eval3_2`` and ``::test_eval3_4``,
inverted. The fakes give B3's shape; one seed reads the real route of this tree and stays
``xfail(strict=True)`` until B3 lands on the server. No Isabelle, no server process."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "evaluation" / "memory_scaling", ROOT / "evaluation" / "training_metrics"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from memscale import admission, experiments, workload  # noqa: E402
from tests.test_memscale_experiments import FakeIPS  # noqa: E402

ESTIMATED = ("HOL", "HOL-Analysis", "HOL-Library")  # the server's rows: estimates + default field
OTHER_HEAP = "HOL-Computational_Algebra"


def b3_facts(admit: Dict[str, bool], build: Optional[bool] = None, *,
             state: str = "warning") -> Dict[str, Any]:
    """``GET /api/v1/memory`` with B3's ``admission``: one row per field in ``admit``."""
    adm: Dict[str, Any] = {"enforced": True,
                           "sessions": {f: {"admit": a, "headroom_mb": 100.0 if a else -1362.4}
                                        for f, a in admit.items()}}
    if build is not None:
        adm["build"] = {"admit": build, "headroom_mb": 0.0}
    return {"state": state, "memory": {"used_mb": 11500.0, "limit_mb": 14336.0},
            "admission": adm, "suspension": {"active": False, "since": None, "cause": None,
                                             "sessions_marked": 0},
            "sessions": [], "leased": [], "evictable": []}


class _B3IPS(FakeIPS):
    """FakeIPS whose facts follow B3's rule: while every session is leased nothing is
    admitted; once ``release_half`` has released sessions (idle, unleased, in the pool), a
    create would evict one and be admitted. Reads and starts after the release are logged."""

    def __init__(self, fields: tuple = ESTIMATED, refuse_at: int = 3) -> None:
        super().__init__(refuse_at=refuse_at)
        self.fields, self.log = fields, []  # type: List[Any]

    async def memory_rows(self) -> Dict[str, Any]:
        self.log.append(("read", self.released))
        admit = self.released > 0
        return b3_facts({f: admit for f in self.fields}, build=admit)

    async def start_session(self, i: int) -> None:
        if self.released:
            self.log.append(("start", i))
        await super().start_session(i)


def _pressure(monkeypatch: Any, tmp_path: Path, drv: Any, heap: str = "HOL",
              **kw: Any) -> Dict[str, Any]:
    async def no_sleep(_s: float, *_a: Any) -> None:
        return None

    monkeypatch.setattr(experiments, "_dmesg_oom", lambda: [])
    monkeypatch.setattr(experiments.asyncio, "sleep", no_sleep)
    tmp_path.mkdir(parents=True, exist_ok=True)
    thy = tmp_path / "W.thy"
    thy.write_text("theory W\n  imports Main\nbegin\n\nlemma a: True by simp\n\nend\n")
    w = workload.load_workload(heap, str(thy), 'lemma memscale_p5_done: "True" by simp')
    return asyncio.run(experiments.pressure(drv, w, tmp_path / "p", max_sessions=10, **kw))


# --- EVAL3-2 inverted: after release_half, B3's facts admit and the session is asked once ------


def test_d2_after_release_half_b3_s_facts_admit_and_one_session_is_asked_for(
        monkeypatch: Any, tmp_path: Path) -> None:
    drv = _B3IPS()
    body = _pressure(monkeypatch, tmp_path, drv)
    # E3's check at the start (D4), then one read after the release, then one start
    assert drv.log == [("read", 0), ("read", 1), ("start", 4)], drv.log
    gate = body["recovery_gate"]
    assert gate["decision"] == "admitted" and gate["polls"] == 1
    assert gate["fact"] == "admission.sessions.HOL"
    assert body["recovery_s"] is not None and "recovery_error" not in body


# --- EVAL3-4 inverted: a heap with no row of its own --------------------------------------------


def test_d2_a_heap_with_no_row_is_judged_by_the_default_field_s_row(monkeypatch: Any,
                                                                    tmp_path: Path) -> None:
    """Before: ``no_admission_facts`` and one try at once, with no word from the server."""
    refuse = b3_facts({f: False for f in ESTIMATED}, build=False)
    assert admission.session_admits(refuse, OTHER_HEAP) is False
    word, fact = admission.session_fact(refuse, OTHER_HEAP)
    assert word is False and fact is not None
    assert fact.startswith("admission.sessions.HOL ") and OTHER_HEAP in fact
    drv = _B3IPS()

    async def refusing() -> Dict[str, Any]:
        drv.log.append(("read", drv.released))
        return refuse

    drv.memory_rows = refusing  # type: ignore[method-assign]
    body = _pressure(monkeypatch, tmp_path, drv, heap=OTHER_HEAP, admit_poll_s=1.0,
                     admit_max_s=0.0)
    gate = body["recovery_gate"]
    assert gate["decision"] == "bound_reached" and not any(x[0] == "start" for x in drv.log)
    assert gate["fact"] == fact and body["recovery_s"] is None
    drv2 = _B3IPS()  # the same heap once the default field's row admits: one try
    body2 = _pressure(monkeypatch, tmp_path / "b", drv2, heap=OTHER_HEAP)
    assert body2["recovery_gate"]["decision"] == "admitted" and drv2.log[-1] == ("start", 4)
    assert "the server has no row for HOL-Computational_Algebra" in body2["recovery_gate"]["fact"]


@pytest.mark.parametrize("facts,want,named", [
    (b3_facts({"HOL": True, OTHER_HEAP: False}, build=True), False,
     f"admission.sessions.{OTHER_HEAP}"),
    (b3_facts({"HOL": False}, build=True), False, "admission.sessions.HOL (the default field"),
    (b3_facts({"HOL-Library": False}, build=True), True, "admission.build (the server has no row"),
    (b3_facts({"HOL-Library": True}, build=False), False, "admission.build"),
    (b3_facts({"HOL-Library": True}), None, None),  # neither row nor build: no word
    ({"state": "ok", "memory": {}}, None, None),     # a server older than the facts
], ids=["its own row", "the default field's row", "the build's row", "the build refuses",
        "no row at all", "no admission"])
def test_d2_session_fact_names_the_row_it_read(facts: Dict[str, Any], want: Optional[bool],
                                               named: Optional[str]) -> None:
    word, fact = admission.session_fact(facts, OTHER_HEAP)
    assert word is want and admission.session_admits(facts, OTHER_HEAP) is want
    if named is None:
        assert fact is None
    else:
        assert fact is not None and fact.startswith(named), fact


def test_d2_the_gate_records_the_fact_of_its_last_read() -> None:
    reads = [b3_facts({"HOL": False}), b3_facts({"HOL": True})]

    async def read() -> Dict[str, Any]:
        return reads.pop(0)

    async def no_sleep(_s: float) -> None:
        return None

    gate = asyncio.run(admission.wait_until_admitted(
        read, lambda f: admission.session_admits(f, OTHER_HEAP), sleep=no_sleep,
        which=lambda f: admission.session_fact(f, OTHER_HEAP)[1]))
    assert gate.decision == "admitted" and gate.polls == 2
    assert gate.fact is not None and gate.fact.startswith("admission.sessions.HOL (")
    assert gate.as_dict()["fact"] == gate.fact


# --- seed: the real route and the real create agree (B3, server side) -------------------------


@pytest.mark.xfail(strict=True, reason="B3 (round 5, server): admission.sessions[field].admit "
                   "from the create path's own dry run; remove this mark when B3 lands")
def test_d2_seed_on_the_real_route_the_gate_admits_what_a_create_admits(monkeypatch: Any) -> None:
    """The reviewer's EVAL3-2 setting: 80 % used, one released 3000 MB session idle, HOL
    estimate 2048 MB. A real create evicts the released session and is admitted; the facts
    must say so, and memscale's gate must then try."""
    import uuid  # noqa: PLC0415

    from server.app.core.config import Memory  # noqa: PLC0415
    from server.app.services.session_manager import SessionManager  # noqa: PLC0415
    from tests.test_memory_api import _session  # noqa: PLC0415
    from tests.test_memory_batch3 import _FakeGateway, _monitor, _snap, mp  # noqa: PLC0415
    from tests.test_round2_fixes_memory import _memory_get  # noqa: PLC0415

    monkeypatch.setattr(Memory, "EVICTION_SETTLE_S", 0.0)
    monkeypatch.setitem(mp.SESSION_ESTIMATES_MB, "HOL", 2048)
    sm = SessionManager()
    sm.memory = _monitor()
    sm.memory_management_enabled = True
    sm.gateway = _FakeGateway()
    sm._ensure_gateway = lambda: None  # type: ignore[method-assign]  # pylint: disable=protected-access

    class _Thy:
        created_files: list = []

        def gen_file(self, name: str, deps: Any) -> Any:
            return type("R", (), {"data": f"{name}.thy", "err": None})()

    sm.thy_init = _Thy()
    released = _session()
    released.session_id = uuid.uuid4()
    released.rss_bytes = 3000 * 1024 * 1024
    sm._lru[released.session_id] = released  # pylint: disable=protected-access
    closed: List[bool] = []
    real_close = released.close

    def close() -> Any:
        closed.append(True)
        return real_close()

    released.close = close  # type: ignore[method-assign]
    sm.memory.read = lambda: _snap(8500 if closed else 11500, 14336)  # type: ignore[method-assign]
    facts = _memory_get(sm)
    word = admission.session_admits(facts, "HOL")

    async def create() -> Any:
        try:
            return await sm._create_session(["Main"], "HOL", lease_id="L1")  # pylint: disable=protected-access
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return exc

    got = asyncio.run(create())
    created = type(got).__name__ == "MemoryAwareSession"
    if created:
        got.close()
    assert created and closed  # the real create: admitted after evicting the released session
    assert word is True, facts["admission"]["sessions"]["HOL"]

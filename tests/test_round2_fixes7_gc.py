"""The seventh round, item 8 (MEM8-3): one prover GC at a time, and an unsettled GC never stops L1.

- Within a pass, a GC whose end was not seen (its settle bound reached, or a session with no
  theory begun, where no probe can see it) ends the pass: no second prover collects meanwhile
  (G1).
- The next pass waits for it first, once, as the GC's own operation (the GC's guard: a release or
  a close waits for it, ``held_off``, G3; a new lease's owed reset is never run, G4); when its end
  is still not seen after that bound, the pass goes on (G2). A mark older than the settle bound is
  dropped without a wait.
- Any fresh heap sample of the session (a holder's own probe too) clears the mark: the probe's
  overlay ran after the GC in the prover's protocol loop.

G1–G4 are the reviewer's scratch tests (``SP/rv8_tests/test_mem8_gc_scratch.py``) as they stood;
G3 and G4 there mark the session with ``True``, so the variants below mark it with the time the
bound was reached, as ``_settle`` does, and the re-settle really runs.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

import pytest

from server.app.errors import SessionBusyError
from server.app.services import memory_gc
from server.app.services.session_manager import SessionManager
from tests import test_isolation_round as tir
from tests.test_round2_fixes3_memory import _Tier

MB = 1024 * 1024


def _wire(monkeypatch: Any, sess: Any, gc_s: float, spans: List[Any], t0: List[float],
          probe_never: bool = False) -> None:
    """The prover's GC takes ``gc_s``; a probe answers only after it (as the PIDE overlay after
    the protocol command). ``probe_never``: the probe's host command still runs (a kept run),
    so no probe answers within its budget."""
    state = {"until": 0.0}

    class _Raw:
        def full_gc(self) -> None:
            now = time.time() - t0[0]
            state["until"] = now + gc_s
            spans.append((sess.session_id, now, now + gc_s))

    sess.backend.raw = _Raw()

    def probe(*_a: Any, **_k: Any) -> bool:
        left = state["until"] - (time.time() - t0[0])
        if probe_never or left > 0:
            time.sleep(0.05)
            sess.mem_probe_error = "error=Timeout waiting for isabelle_pool_server_mem_query result"
            return False
        sess.ml_heap = {"size_heap": 400 * MB}
        return True

    sess.maybe_probe_mem = probe  # type: ignore[method-assign]


def _peak(spans: List[Any]) -> int:
    edges = sorted([(a, 1) for _s, a, _b in spans] + [(b, -1) for _s, _a, b in spans])
    now = peak = 0
    for _t, step in edges:
        now += step
        peak = max(peak, now)
    return peak


def _manager() -> Any:
    sm = SessionManager()
    sm.memory_management_enabled = True
    sm.memory = _Tier("critical", [], "critical")
    return sm


def test_g1_one_gc_at_a_time_within_a_pass(monkeypatch):
    monkeypatch.setattr(memory_gc, "settle_bound_s", lambda: 0.2)
    sm = _manager()
    spans: List[Any] = []
    t0 = [time.time()]
    k, a = tir._session(sm), tir._session(sm)
    for s, gc_s in ((k, 1.0), (a, 0.05)):
        s.last_activity = time.time() - 5
        _wire(monkeypatch, s, gc_s, spans, t0)

    async def go() -> int:
        t0[0] = time.time()
        return await memory_gc.sweep(sm, 5.0)

    done = asyncio.run(go())
    print("G1 GCs:", done, "spans:", [(round(x, 2), round(y, 2)) for _s, x, y in spans],
          "peak:", _peak(spans))
    assert _peak(spans) == 1, "two provers collected at once within one pass"


def test_g2_one_unanswerable_probe_stops_l1_for_every_session(monkeypatch):
    monkeypatch.setattr(memory_gc, "settle_bound_s", lambda: 0.2)
    sm = _manager()
    spans: List[Any] = []
    t0 = [time.time()]
    kept = tir._session(sm)
    kept.last_activity = time.time() - 5
    _wire(monkeypatch, kept, 0.01, spans, t0, probe_never=True)

    async def sweep() -> int:
        return await memory_gc.sweep(sm, 5.0)

    first = asyncio.run(sweep())
    later: List[int] = []
    for _ in range(3):  # three later sweeps, each with a newly due session
        fresh = tir._session(sm)
        fresh.last_activity = time.time() - 5
        _wire(monkeypatch, fresh, 0.01, spans, t0)
        later.append(asyncio.run(sweep()))
    print("G2 first pass GCs:", first, "later passes GCs:", later,
          "kept unsettled:", vars(kept).get("gc_unsettled"))
    assert all(n > 0 for n in later), "L1 gave no GC to any session while one probe could not answer"


def test_g3_a_release_meeting_the_re_settle_gets_409(monkeypatch):
    monkeypatch.setattr(memory_gc, "settle_bound_s", lambda: 0.6)
    sm = _manager()
    spans: List[Any] = []
    t0 = [time.time()]
    kept = tir._session(sm)
    kept.acquire_lease("L1")
    kept.last_activity = time.time() - 5
    _wire(monkeypatch, kept, 0.01, spans, t0, probe_never=True)
    vars(kept)["gc_unsettled"] = True  # left so by an earlier pass
    vars(kept)["last_gc_at"] = time.time()

    async def go() -> str:
        task = asyncio.create_task(memory_gc.sweep(sm, 5.0))
        await asyncio.sleep(0.1)  # the pass now re-settles the kept session, as its operation
        try:
            async with memory_gc.held_off(kept):  # what POST …/release does
                sm.release_session(kept.session_id, "L1")
            out = "released"
        except SessionBusyError as exc:
            out = f"409 session_busy: {exc}"
        await task
        return out

    out = asyncio.run(go())
    print("G3:", out)
    assert out == "released", out


def test_g4_the_re_settle_runs_a_new_leases_owed_reset(monkeypatch):
    """The re-settle runs as the server's operation without the GC's guard (``mark``): on a
    session acquired since (a new lease owes a reset of its document), ``start_op`` runs that
    reset first, as the server's own operation; the GC itself never does (NET3-1, F3)."""
    from server.app.smallstep import clean_start
    from server.app.strict import strict_steps
    monkeypatch.setattr(memory_gc, "settle_bound_s", lambda: 0.2)
    resets: List[str] = []
    monkeypatch.setattr(strict_steps, "reset_document",
                        lambda s, why, **_k: (resets.append(why), clean_start.settled(s)))
    sm = _manager()
    spans: List[Any] = []
    t0 = [time.time()]
    kept = tir._session(sm)
    _wire(monkeypatch, kept, 0.01, spans, t0, probe_never=True)
    vars(kept)["gc_unsettled"] = True
    vars(kept)["last_gc_at"] = time.time()
    vars(kept)[clean_start._OWED] = True  # acquired by a new lease since
    asyncio.run(memory_gc.sweep(sm, 5.0))
    print("G4 resets run by the GC pass:", resets)
    assert resets == [], resets



def test_g3b_a_release_waits_for_a_re_settle_of_a_fresh_mark(monkeypatch):
    monkeypatch.setattr(memory_gc, "settle_bound_s", lambda: 0.6)
    sm = _manager()
    spans: List[Any] = []
    t0 = [time.time()]
    kept = tir._session(sm)
    kept.acquire_lease("L1")
    kept.last_activity = time.time() - 5
    probes: List[float] = []
    _wire(monkeypatch, kept, 0.01, spans, t0, probe_never=True)
    plain = kept.maybe_probe_mem
    kept.maybe_probe_mem = lambda *a, **k: (probes.append(time.time()), plain(*a, **k))[1]  # type: ignore[method-assign]
    vars(kept)["gc_unsettled"] = time.time()  # reached its bound just now
    vars(kept)["last_gc_at"] = time.time()

    async def go() -> str:
        task = asyncio.create_task(memory_gc.sweep(sm, 5.0))
        await asyncio.sleep(0.1)
        try:
            async with memory_gc.held_off(kept):
                sm.release_session(kept.session_id, "L1")
            out = "released"
        except SessionBusyError as exc:
            out = f"409 session_busy: {exc}"
        await task
        return out

    assert asyncio.run(go()) == "released"
    assert probes, "the next pass did not wait for the unsettled GC"


def test_g4b_the_re_settle_of_a_fresh_mark_runs_no_owed_reset(monkeypatch):
    from server.app.smallstep import clean_start
    from server.app.strict import strict_steps
    monkeypatch.setattr(memory_gc, "settle_bound_s", lambda: 0.2)
    resets: List[str] = []
    monkeypatch.setattr(strict_steps, "reset_document",
                        lambda s, why, **_k: (resets.append(why), clean_start.settled(s)))
    sm = _manager()
    kept = tir._session(sm)
    _wire(monkeypatch, kept, 0.01, [], [time.time()], probe_never=True)
    vars(kept)["gc_unsettled"] = time.time()
    vars(kept)["last_gc_at"] = time.time()
    vars(kept)[clean_start._OWED] = True
    asyncio.run(memory_gc.sweep(sm, 5.0))
    assert resets == []


def test_g5_a_fresh_heap_sample_clears_the_mark():
    sm = _manager()
    s = tir._session(sm)
    vars(s)["gc_unsettled"] = time.time()
    assert s.record_mem_stats({"pid": "", "size_heap": str(400 * MB)})
    assert "gc_unsettled" not in vars(s)


def test_g6_a_gc_whose_end_cannot_be_seen_ends_the_pass(monkeypatch):
    """A session with no theory begun: its probe answers no heap and no error, so the GC's end
    cannot be seen; no other prover's GC starts in that pass."""
    monkeypatch.setattr(memory_gc, "settle_bound_s", lambda: 0.2)
    sm = _manager()
    blind, other = tir._session(sm), tir._session(sm)
    gcs: List[Any] = []

    class _Raw:
        def __init__(self, s: Any) -> None:
            self.s = s

        def full_gc(self) -> None:
            gcs.append(self.s.session_id)

    for s in (blind, other):
        s.last_activity = time.time() - 5
        s.backend.raw = _Raw(s)
    blind.ml_heap = {"size_heap": 900 * MB}  # the largest heap: first in the order
    other.ml_heap = {"size_heap": 100 * MB}

    def no_theory(*_a: Any, **_k: Any) -> bool:
        blind.mem_probe_error = None
        return False

    blind.maybe_probe_mem = no_theory  # type: ignore[method-assign]
    other.maybe_probe_mem = lambda *a, **k: True  # type: ignore[method-assign]
    assert asyncio.run(memory_gc.sweep(sm, 5.0)) == 1 and gcs == [blind.session_id]
    assert vars(blind).get("gc_unsettled")
    assert asyncio.run(memory_gc.sweep(sm, 5.0)) == 1 and gcs == [blind.session_id, other.session_id]


# ---- decision 2 (owner, 2026-11-25: "a"; MEM9-1): a session whose document still runs gets no GC ---


def test_mem9_1_a_session_with_a_kept_run_gets_no_gc_and_holds_no_pass(monkeypatch):
    """The reviewer's S1b with the server's own fact set: a session whose document still runs
    (`background_since`, a kept run) and whose holder keeps calling. It gets no GC until its run
    ends, so it never ends a pass, and the sessions after it in heap order get theirs."""
    monkeypatch.setattr(memory_gc, "settle_bound_s", lambda: 0.2)
    sm = _manager()
    spans: List[Any] = []
    t0 = [time.time()]
    big, kept, small = tir._session(sm), tir._session(sm), tir._session(sm)
    for s, heap, probe_never in ((big, 1200, False), (kept, 900, True), (small, 100, False)):
        s.last_activity = time.time() - 5
        _wire(monkeypatch, s, 0.01, spans, t0, probe_never=probe_never)
        s.ml_heap = {"size_heap": heap * MB}
    kept.background_since = time.time() - 30  # a kept run: its probe cannot answer
    for _ in range(3):
        asyncio.run(memory_gc.sweep(sm, 5.0))
        kept.last_activity = big.last_activity = time.time()  # the holders call between passes
    ids = [sid for sid, _a, _b in spans]
    assert ids.count(kept.session_id) == 0
    assert ids.count(small.session_id) >= 1 and ids.count(big.session_id) == 3
    kept.background_since = None  # the run ended: due again
    kept.last_activity = time.time() - 5
    kept.maybe_probe_mem = lambda *a, **k: True  # type: ignore[method-assign]
    asyncio.run(memory_gc.sweep(sm, 5.0))
    assert [sid for sid, _a, _b in spans].count(kept.session_id) == 1

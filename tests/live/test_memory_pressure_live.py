"""The memory round's pressure test (design (B), sub-decision ⑤, owner 2026-11-25: "a").

Opt-in and light: it runs only with ``ISABELLE_LIVE_PRESSURE=1``, against the main server of the
local container recreated with a lowered memory limit (about 4–5 GB). Its driver is
``tests/live/pressure.sh``, beside this module: it recreates the container with
``tests/live/compose_pressure.yml``, runs this module, and restores the normal container on every
exit. At that limit the override also lowers ``ISABELLE_MEMORY_PRESSURE_THRESHOLD`` (70 %) and the
driver caps the gateway JVM's heap (1 GB) for the test only: at 85 % of 5 GB the room above the threshold is
less than one session's start, and the launcher's 4 GB JVM heap alone fills the container, so the
kernel, not the server, would decide (runs 1–3, 2026-11-25; ``docs/MEMORY.md`` §4, §13). One server,
HOL sessions only, no build, no solver; permissive (it grows memory with ML in the text). It checks
the design's claims on a real Isabelle2026 prover and a real cgroup:

- P1, P2: a create is refused on the reading alone (503 ``memory_pressure``, no prover started),
  and creates run one at a time, so of two creates at once near the threshold the second's reading
  includes the first's prover;
- P3: at critical the sweep closes idle sessions with no lease one at a time, the largest first, a
  reading after each, until the reading admits; the leased session is never closed;
- P4: a memory error at critical answers its own call only: the other session's next call runs;
- P5: the kernel ranking holds (``oom_score_adj``: leased idle 500, unleased 800; the gateway JVM
  and the server are not written);
- P6: how much heap a held idle session keeps with no GC request (sub-decision ②'s cost),
  recorded, not asserted.

Each claim writes its readings to ``ISABELLE_PRESSURE_OUT`` (default
``/app/logs/memory_pressure.json``). Readings are recorded, never asserted beyond the claim.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from .support import Api, LiveSession, poly_pids

pytestmark = [
    pytest.mark.permissive,
    pytest.mark.skipif(
        os.environ.get("ISABELLE_LIVE_PRESSURE") != "1",
        reason="the pressure test: ISABELLE_LIVE_PRESSURE=1 with the "
        "container at a lowered memory limit "
        "(tests/live/pressure.sh)",
    ),
]

OUT = Path(os.environ.get("ISABELLE_PRESSURE_OUT", "/app/logs/memory_pressure.json"))
THRESHOLD = float(os.environ.get("ISABELLE_MEMORY_PRESSURE_THRESHOLD", "85"))
MAX_PCT = 95.0  # never push the container past this: the kernel's OOM killer is not the test
WORD_BYTES = 4  # Poly/ML's x86_64_32 mode (Isabelle2026's default): one array slot is 4 bytes
GROW = "ML ‹val ips_garbage = length (List.tabulate (3000000, fn i => Int.toString i))›"
WAIT = (
    "let val t0 = Time.now () fun loop () = if Time.< (Time.- (Time.now (), t0), "
    "Time.fromMilliseconds 500) then loop () else () in loop () end"
)
FORGE = (
    'ML ‹(TextIO.output (TextIO.stdErr, "Run out of store - interrupting threads\\n"); '
    f'TextIO.flushOut TextIO.stdErr; {WAIT}; error "a step that fails after the line")›'
)

_results: Dict[str, Any] = {}


def _save(name: str, value: Any) -> None:
    _results[name] = value
    try:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(_results, indent=1, default=str))
    except OSError:
        pass
    print(f"\n{name}: {json.dumps(value, default=str)[:2000]}")


def _facts(api: Api) -> Dict[str, Any]:
    r = api.http.get("/api/v1/memory")
    assert r.status_code == 200, r.text[:300]
    return r.json()


def _pct(api: Api) -> float:
    return float(_facts(api)["memory"]["pressure_pct"])


def _used_mb(api: Api) -> float:
    return float(_facts(api)["memory"]["used_mb"])


def _limit_mb(api: Api) -> float:
    return float(_facts(api)["memory"]["limit_mb"])


def _open(api: Api, label: str, name: str) -> LiveSession:
    r = api.create(label=label)
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    s = LiveSession(api, body["session_id"], body.get("lease_id"))
    s.enter(name)
    return s


_k = [0]


CHUNK = 1 << 22  # slots per array (16 MB): Poly/ML refuses a longer one with exception Size


def _ballast(s: LiveSession, mb: float) -> None:
    """``mb`` more of live ML data in ``s``'s prover (int arrays bound in the theory)."""
    _k[0] += 1
    n = max(1, int(mb * 1024 * 1024 / WORD_BYTES))
    full, rest = divmod(n, CHUNK)
    parts = [f"List.tabulate ({full}, fn _ => Array.array ({CHUNK}, 0))"] if full else []
    if rest:
        parts.append(f"[Array.array ({rest}, 0)]")
    out = s.command(f"ML ‹val ips_ballast_{_k[0]} = {' @ '.join(parts)}›", timeout=120)
    assert out.get("success"), out


def _grow_to(api: Api, s: LiveSession, target_pct: float, step_mb: float = 100.0) -> float:
    """Ballast in ``s`` until the reading reaches ``target_pct`` (never past MAX_PCT)."""
    pct = _pct(api)
    while pct < target_pct:
        room_mb = (target_pct - pct) / 100.0 * _limit_mb(api)
        _ballast(s, min(step_mb, max(20.0, room_mb)))
        time.sleep(1.0)
        pct = _pct(api)
        assert pct < MAX_PCT, f"the reading overshot to {pct:.1f} %"
    return pct


def _release(s: LiveSession) -> None:
    r = s.post("release")
    assert r.status_code == 200, r.text[:300]


def _settle(api: Api, secs: float = 3.0) -> float:
    time.sleep(secs)
    return _pct(api)


def _pool(api: Api) -> List[Dict[str, Any]]:
    return list(_facts(api).get("sessions") or [])


def _close_all(api: Api, sessions: List[LiveSession]) -> None:
    for s in sessions:
        s.close_session()


# --- P6 first, while the server is quiet: the heap a held idle session keeps -------------------


def test_p6_a_held_idle_session_keeps_its_heap_without_a_gc_request(api: Api) -> None:
    with _open(api, "pressure-p6", "PressureHeap") as s:
        row = lambda: next(r for r in _pool(api) if r["session_id"] == s.sid)  # noqa: E731
        fresh = row()
        for i in range(3):
            assert s.command(GROW.replace("ips_garbage", f"ips_garbage_{i}"), timeout=120).get(
                "success"
            )
        lemmas = "\n".join(
            f'lemma p6_{i}: "rev (rev (xs :: nat list)) = xs" by simp' for i in range(5)
        )
        assert s.verify_chunk(lemmas, timeout=120).status_code == 200
        after = row()
        series: List[Tuple[float, Any, Any]] = []
        t0 = time.time()
        while time.time() - t0 < 180:  # held, idle: no call on the session
            r = row()
            series.append((round(time.time() - t0), r["heap_mb"], r["rss_mb"]))
            time.sleep(15)
        _save(
            "p6_held_idle_heap",
            {
                "fresh": {"heap_mb": fresh["heap_mb"], "rss_mb": fresh["rss_mb"]},
                "after_work": {"heap_mb": after["heap_mb"], "rss_mb": after["rss_mb"]},
                "idle_series_s_heap_rss": series,
            },
        )
        assert fresh["heap_mb"] is not None and after["heap_mb"] is not None  # heap from the start


# --- P5: the kernel ranking ------------------------------------------------------------------------


def _adj(pid: int) -> Optional[int]:
    try:
        return int(Path(f"/proc/{pid}/oom_score_adj").read_text().strip())
    except (OSError, ValueError):
        return None


def _cmd(pid: int) -> str:
    try:
        return (
            Path(f"/proc/{pid}/cmdline")
            .read_bytes()
            .replace(b"\0", b" ")
            .decode("utf-8", "replace")
        )
    except OSError:
        return ""


def _provers() -> List[int]:
    """The provers' polys (Isabelle's statistics monitors, also `poly`, left out)."""
    return sorted(p for p in poly_pids() if "ml_statistics" not in _cmd(p))


def test_p5_the_kernel_ranking_holds(api: Api) -> None:
    leased = _open(api, "pressure-p5-leased", "PressureRankA")
    unleased = _open(api, "pressure-p5-unleased", "PressureRankB")
    try:
        _release(unleased)
        time.sleep(2.0)  # the release ranks the session at once (800)
        provers = _provers()
        values = sorted(v for v in (_adj(p) for p in provers) if v is not None)
        jvm = [
            int(x)
            for x in os.listdir("/proc")
            if x.isdigit()
            and "repl_backend_gateway" in _cmd(int(x))
            and "java" in _cmd(int(x)).split(" ")[0]
        ]
        server = [
            int(x) for x in os.listdir("/proc") if x.isdigit() and "server.app.main" in _cmd(int(x))
        ]
        table = _facts(api)["safety_net"]["oom_score_adj"]
        _save(
            "p5_oom_ranking",
            {
                "prover_values": values,
                "jvm": [_adj(p) for p in jvm],
                "server": [_adj(p) for p in server],
                "table": table,
            },
        )
        assert table["supported"] is True
        assert values == [500, 800], values
        assert all(_adj(p) not in (300, 500, 800, 900, 1000) for p in jvm + server)
    finally:
        _close_all(api, [leased])
        _cleanup_unleased(api)


# --- P1: a create is refused on the reading and starts no prover --------------------------------


def test_p1_a_create_is_refused_on_the_reading_and_starts_no_prover(api: Api) -> None:
    holder = _open(api, "pressure-p1", "PressureP1")
    try:
        pct = _grow_to(api, holder, THRESHOLD + 1.5)
        before = poly_pids()
        sessions_before = len(_pool(api))
        r = api.create(label="pressure-p1-refused")
        body = r.json()
        time.sleep(1.0)
        _save(
            "p1_refused_create",
            {
                "pressure_pct": pct,
                "status": r.status_code,
                "error": body.get("error"),
                "state": body.get("state"),
                "retry": body.get("retry"),
                "memory_state": body.get("memory_state"),
                "new_polys": len(poly_pids() - before),
            },
        )
        assert r.status_code == 503 and body["error"] == "memory_pressure", body
        assert body["state"] == "unchanged" and body["retry"] == "unknown", body
        assert poly_pids() - before == set() and len(_pool(api)) == sessions_before
    finally:
        _close_all(api, [holder])


# --- P2: creates one at a time -----------------------------------------------------------------


def test_p2_creates_run_one_at_a_time_so_the_second_reads_the_first(api: Api) -> None:
    base = _settle(api)
    probe = _open(api, "pressure-p2-probe", "PressureP2Probe")
    grown = _settle(api)
    probe.close_session()
    delta_pct = grown - base  # one session's prover, as the reading sees it
    holder = _open(api, "pressure-p2", "PressureP2")
    opened: List[LiveSession] = [holder]
    try:
        target = THRESHOLD - delta_pct / 2.0
        pct = _grow_to(api, holder, target, step_mb=40.0)
        answers: List[Any] = [None, None]

        def go(i: int) -> None:
            t = time.time()
            r = api.create(label=f"pressure-p2-{i}")
            answers[i] = (r.status_code, r.json(), round(time.time() - t, 2))

        threads = [threading.Thread(target=go, args=(i,)) for i in range(2)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(600)
        for code, body, _t in answers:
            if code == 200:
                opened.append(LiveSession(api, body["session_id"], body.get("lease_id")))
        _save(
            "p2_two_creates",
            {
                "one_session_pct": round(delta_pct, 2),
                "start_pct": pct,
                "threshold": THRESHOLD,
                "answers": [(c, b.get("error"), t) for c, b, t in answers],
            },
        )
        codes = sorted(c for c, _b, _t in answers)
        assert codes == [200, 503], answers
    finally:
        _close_all(api, opened)


# --- P3: the sweep's relief at critical ------------------------------------------------------------


def test_p3_the_sweep_closes_idle_sessions_one_at_a_time_while_critical(api: Api) -> None:
    sizes = [50.0, 250.0]  # idle sessions of about 650 and 850 MB (a HOL prover is about 600)
    idle: List[LiveSession] = []
    leased: List[LiveSession] = []
    try:
        for i, mb in enumerate(sizes):
            s = _open(api, f"pressure-p3-idle-{i}", f"PressureIdle{i}")
            leased.append(s)
            _ballast(s, mb)
            _release(s)
            leased.remove(s)
            idle.append(s)
        holder = _open(api, "pressure-p3-holder", "PressureHolder")
        leased.append(holder)
    except BaseException:
        _close_all(api, leased)
        _cleanup_unleased(api)
        raise
    t_start = time.time()
    try:
        # critical, with room for the relief to end it after the largest one or two closes
        pct = _grow_to(api, holder, THRESHOLD + 3.0)
        deadline = time.time() + 120
        while time.time() < deadline and _pct(api) >= THRESHOLD:
            time.sleep(5)
        time.sleep(15)  # one more sweep: nothing more closes once the reading admits
        facts = _facts(api)
        acts = sorted(
            (
                a
                for a in facts["safety_net"]["actions"]
                if a["kind"] == "relief" and a["at"] >= t_start and a.get("purpose") == "sweep"
            ),
            key=lambda a: a["at"],
        )
        left = {r["session_id"] for r in facts.get("sessions") or []}
        _save(
            "p3_sweep_relief",
            {
                "start_pct": pct,
                "threshold": THRESHOLD,
                "closes": acts,
                "idle_left": [s.sid for s in idle if s.sid in left],
                "holder_left": holder.sid in left,
                "end_pct": facts["memory"]["pressure_pct"],
            },
        )
        assert acts, "the sweep closed nothing at critical"
        assert holder.sid in left  # a leased session is never closed
        for a in acts[:-1]:
            assert a["pressure_pct_after"] >= THRESHOLD - 0.5, acts  # each close while critical
        assert acts[-1]["pressure_pct_after"] < THRESHOLD, acts  # stopped once admitted
        sizes_closed = [a["size_mb"] for a in acts]
        assert sizes_closed == sorted(sizes_closed, reverse=True), acts  # the largest first
        assert len(acts) < len(sizes) or not left & {s.sid for s in idle}
    finally:
        _close_all(api, [holder])
        _cleanup_unleased(api)  # the idle sessions the relief left


def _cleanup_unleased(api: Api) -> None:
    """Close the idle sessions with no lease this module left: acquire each (an acquire reuses a
    pooled session of the same imports) and close it under that lease."""
    for _ in range(12):
        if not [r for r in _pool(api) if not r.get("leased")]:
            return
        got = api.http.post(Api.S + "/acquire", json={"theories": ["Main"], "field": "HOL"})
        if got.status_code != 200:
            return
        b = got.json()
        api.http.delete(
            f"{Api.S}/{b['session_id']}", headers={"X-Lease-Id": b["lease_id"]}, timeout=180
        )


# --- P4: a memory error at critical answers its own call only ------------------------------------


def test_p4_a_memory_error_at_critical_answers_its_own_call_only(api: Api) -> None:
    failing = _open(api, "pressure-p4-failing", "PressureFail")
    other = _open(api, "pressure-p4-other", "PressureOther")
    try:
        pct = _grow_to(api, other, THRESHOLD + 1.5)
        r = failing.post("commands", {"command": FORGE, "timeout": 60}, timeout=180)
        body = r.json()
        nxt = other.command('lemma p4: "x = x" by simp', timeout=60)
        again = failing.command('lemma p4b: "y = y" by simp', timeout=60)
        _save(
            "p4_memory_error_at_critical",
            {
                "pressure_pct": pct,
                "status": r.status_code,
                "error": body.get("error"),
                "state": body.get("state"),
                "memory_scope": body.get("memory_scope"),
                "suspension_key": "suspension" in body,
                "other_next_call": nxt.get("success"),
                "same_session_next_call": again.get("success"),
            },
        )
        assert r.status_code == 503 and body["error"] == "memory_pressure", body
        assert body["memory_scope"] == "container" and "suspension" not in body, body
        assert nxt.get("success") is True and again.get("success") is True
    finally:
        _close_all(api, [failing, other])


def test_p9_nothing_is_left(api: Api) -> None:
    _cleanup_unleased(api)
    time.sleep(5.0)
    left = _pool(api)
    _save("p9_left", {"sessions": len(left), "provers": len(_provers()), "pressure_pct": _pct(api)})
    assert not left and not _provers()

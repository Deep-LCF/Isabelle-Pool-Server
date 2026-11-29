"""Live seeds against the main server (Part 1 findings, the D10 / D4a evaluations).

Each pending-fix seed asserts the behaviour after its fix and is marked
``xfail(strict=True)`` until the fixing commit removes the mark. Sources:
- A-6, A-7, A-4: ``claude-work/2026-11-14-research-scala-backend-audit/live_checks_part1.py``
  and ``live_check_a4_retry.py``;
- REPL-18: the creation input of the 2026-11-15 plan, S3;
- REPL-27: ``claude-work/2026-11-14-research-decision-evaluations/d10_live.py`` phase B;
- REPL-5: ``claude-work/2026-11-14-research-decision-evaluations/d4a_live.py`` parts A and C.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

import pytest

from .support import Api, auto_lines, poly_pids, wait_for_new_polys_to_exit

# ------------------------------------------------------------------ regression seeds


def test_plain_step(api: Api) -> None:
    with api.session(label="live-plain-step") as s:
        s.enter("Live_Plain")
        r = s.command('lemma live_t: "True" by simp')
        assert r.get("success") is True, r


def test_m3_every_query_operation_answers(api: Api) -> None:
    """M3: goals, in_proof, local and global facts, state, sledgehammer, sledgehammer_at,
    the fill probe and the memory probe all answer (D10: run again after S11)."""
    with api.session(label="live-m3") as s:
        s.enter("Live_M3")
        r = s.command('lemma m3: "rev (rev xs) = xs"')
        assert r.get("success") is True, r
        for tail, params in (
            ("subgoals", None),
            ("goals", {"line": 2}),
            ("facts/local", None),
            ("state", None),
        ):
            g = s.get(tail, params)
            assert g.status_code == 200, (tail, g.text[:300])
        g = s.get("facts/global", {"limit": 20})
        assert g.status_code == 200 and g.json().get("facts"), g.text[:300]
        sh = s.sledgehammer(timeout_s=3)
        assert sh.status_code == 200, sh.text[:300]
        assert sh.json().get("outcome") in {"proved", "none", "timeout"}, sh.text[:300]
        at = s.post("sledgehammer_at", {"line": 1, "subgoal": 1, "timeout_s": 3}, timeout=200)
        assert at.status_code == 200, at.text[:300]
        # in_proof: close m3, then verify_chunk of an open statement reports proof_open
        assert s.command("sorry").get("success") is True
        vc = s.verify_chunk('lemma m3b: "(x::nat) + 0 = x"')
        assert vc.status_code == 200 and vc.json().get("proof_open") is True, vc.text[:300]
    with api.session(label="live-m3-fill") as s:
        text = 'theory Live_Fill imports Main begin\nlemma f: "(x::nat) + 0 = x"\n  sorry\nend\n'
        r = s.post(
            "fill_sorries",
            {
                "text": text,
                "mode": "document",
                "timeout_s": 10,
                "max_total_s": 60,
                "try0_s": 5,
                "nitpick_s": 5,
                "isar": False,
                "split": False,
            },
        )
        assert r.status_code == 202, r.text[:300]
        status: Dict[str, Any] = {}
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            status = s.get("fill_sorries").json()
            if status.get("status") in {"done", "cancelled", "failed"}:
                break
            time.sleep(3)
        assert status.get("status") == "done", status
        mem = api.http.get("/api/v1/memory")
        assert mem.status_code == 200
        rows = [row for row in mem.json().get("sessions") or [] if row.get("session_id") == s.sid]
        assert rows, mem.text[:300]


# ------------------------------------------------------------------ pending-fix seeds


def test_a6_warning_does_not_fail_steps(api: Api) -> None:
    """REPL-25, fixed in S12 (D9): a regression test now; the warning is reported as one."""
    with api.session(label="live-a6") as s:
        s.enter("Live_Warn")
        warn = s.command(
            'lemma w1: "(a::nat) * b = 0 \\<Longrightarrow> a = 0 \\<or> b = 0" '
            "by (simp add: mult_eq_0_iff)"
        )
        nxt = s.command('lemma t1: "True" by simp')
        assert warn.get("success") is True, warn
        assert nxt.get("success") is True, nxt
        assert any(m["sev"] == "warning" for m in warn.get("messages", [])), warn
        assert not any(m["sev"] == "warning" for m in nxt.get("messages", [])), nxt  # own only


def test_a7_name_mismatch_carries_an_error(api: Api) -> None:
    """REPL-26, fixed in S8a: a regression test now."""
    with api.session(label="live-a7") as s:
        r = s.document(
            'theory Wrong_Name imports Main begin\nlemma "True" by simp\n', thy_name="Other_Name"
        )
        body = r.json()
        assert body.get("success") is False, body
        error = body.get("error") or (body.get("report") or {}).get("error") or ""
        assert "Wrong_Name" in error or "Other_Name" in error, body


def test_a4_reset_path_keeps_the_session(api: Api) -> None:
    """REPL-22 (Scala half), fixed in S3b: a regression test now."""
    with api.session(label="live-a4") as s:
        good = s.document('theory Pid_Probe imports Main begin\nlemma t: "True" by simp\n')
        assert good.status_code == 200 and good.json().get("success") is True, good.text[:300]
        s.document(
            'theory Pid_Probe imports Nonexistent_Theory_XYZ begin\nlemma t: "True" by simp\n'
        )
        time.sleep(10)
        vc = s.verify_chunk('lemma t2: "True" by simp')  # named: both modes
        assert vc.status_code == 200, vc.text[:300]
        assert s.info().status_code == 200


def test_repl18_failed_creation_leaves_no_prover(api: Api) -> None:
    """REPL-18 (throw path), fixed by the fork pick f9b8bd4 (S3): a regression test now."""
    before = poly_pids()
    r = api.create(theories=["Main", "Nonexistent_Theory_XYZ"], label="live-repl18")
    assert r.status_code >= 400, r.text[:300]
    left = wait_for_new_polys_to_exit(before, 90.0)
    assert not left, f"poly processes left 90 s after the failed creation: {sorted(left)}"


def test_d10_phase_b_no_auto_output_off_the_host(api: Api) -> None:
    """D10 phase B: a sledgehammer hosted on `prefer 1` after three lemma statements; the
    next step must carry no auto-tool output from the three non-host lemmas. REPL-27, fixed
    in S11 (empty perspective): a regression test now, whatever the load."""
    with api.session(label="live-d10") as s:
        s.enter("D10_Probe")
        s.command('lemma l1: "rev xs = xs"')
        time.sleep(4)
        s.command("oops")
        s.command('lemma l2: "(x::nat) = x"')
        time.sleep(4)
        s.command("sorry")
        time.sleep(4)
        s.command('lemma l3: "(y::nat) * 1 = y"')
        s.get("subgoals")
        time.sleep(4)
        control = s.command("prefer 1")
        assert not auto_lines(control), control  # no query yet: no auto output
        sh = s.sledgehammer(timeout_s=3)
        assert sh.status_code == 200, sh.text[:300]
        time.sleep(2)
        after = s.command("prefer 1")
        assert not auto_lines(after), auto_lines(after)


def _hdr(name: str) -> str:
    return f"theory {name} imports Main begin\n"


D4A_CASES: Dict[str, Tuple[str, str]] = {
    "plain": (
        _hdr("R1_Plain") + 'definition f :: "nat => nat"\n  where\n  "f x = x + 1"\n'
        'lemma t: "True" by simp\nend',
        _hdr("R1_Plain") + 'definition f :: "nat => nat"\n  where\n  "f x = x + y"\n'
        'lemma t: "True" by simp\nend',
    ),
    "merge": (
        _hdr("R1_Merge") + 'definition f :: "nat => nat"\n  where "f x = x + 1"\n'
        'value "f 0"\nlemma t: "True" by simp\nend',
        _hdr("R1_Merge") + 'definition f :: "nat => nat"\n  where "f x = x + 1"\n'
        ' "f 0"\nlemma t: "True" by simp\nend',
    ),
    "split": (
        _hdr("R1_Split") + 'definition f :: "nat => nat"\n  where\n  "f x = x + 1"\n'
        'lemma t: "True" by simp\nend',
        _hdr("R1_Split") + 'definition f :: "nat => nat"\n  where\n'
        'definition f :: "nat => nat" where\n  "f x = x + 1"\n'
        'lemma t: "True" by simp\nend',
    ),
    "above_fail": (
        _hdr("R1_Above") + 'lemma bad: "False" by simp\nlemma t1: "True" by simp\n'
        'lemma t2: "True" by simp\nlemma t3: "True" by simp\nend',
        _hdr("R1_Above") + 'lemma bad: "False" by simp\nlemma t1: "True" by simp\n'
        'lemma t2: "True" by simp\nlemma t3: "(1::nat) = 1" by simp\nend',
    ),
    "above_sorry": (
        _hdr("R1_Sorry") + 'lemma s: "(x::nat) + 0 = x" sorry\nlemma t1: "True" by simp\n'
        'lemma t2: "True" by simp\nlemma t3: "True" by simp\nend',
        _hdr("R1_Sorry") + 'lemma s: "(x::nat) + 0 = x" sorry\nlemma t1: "True" by simp\n'
        'lemma t2: "True" by simp\nlemma t3: "(1::nat) = 1" by simp\nend',
    ),
}


def _report_view(body: Dict[str, Any]) -> Dict[str, Any]:
    rep = body.get("report") or {}
    failing: List[Tuple[Optional[int], Optional[str]]] = [
        (c.get("node_line"), c.get("status"))
        for c in rep.get("commands") or []
        if c.get("status") != "ok"
    ]
    return {"success": rep.get("success"), "used_sorry": rep.get("used_sorry"), "failing": failing}


def test_d4a_edited_sync_equals_identical_resync(api: Api) -> None:
    """D4a part A: the report of an edited sync equals that of re-syncing the same text
    (whole node) in every case. REPL-5, fixed in S14: a regression test now."""
    diffs = {}
    with api.session(label="live-d4a") as s:
        for name, (base, edited) in D4A_CASES.items():
            assert s.document(base).status_code == 200
            e = s.document(edited)
            w = s.document(edited)
            assert e.status_code == 200 and w.status_code == 200, (name, e.text[:200], w.text[:200])
            ev, wv = _report_view(e.json()), _report_view(w.json())
            if ev != wv:
                diffs[name] = {"edited": ev, "identical_resync": wv}
    assert not diffs, diffs


def test_d4a_part_c_deleting_the_last_lemma_reports_success(api: Api) -> None:
    """D4a part C, a regression seed: the predicted false failure did not reproduce, here
    or in the evaluation's own run (``d4a_live.json`` part C: success true); S14 must keep it."""
    base = _hdr("R1_Delete") + 'lemma a: "True" by simp\n\nlemma b: "True" by simp'
    edited = _hdr("R1_Delete") + 'lemma a: "True" by simp\n'
    with api.session(label="live-d4a-c") as s:
        assert s.document(base).status_code == 200
        r = s.document(edited)
        assert r.status_code == 200, r.text[:300]
        assert (r.json().get("report") or {}).get("success") is True, r.json()


def test_d4a_a_fill_job_finds_a_sorry_above_an_edit(api: Api) -> None:
    """REPL-5 (S14): after an incremental sync, a fill job on the same text sees the
    `sorry` above the edit (with a tail-only report it was missed)."""
    base, edited = D4A_CASES["above_sorry"]
    with api.session(label="live-d4a-fill") as s:
        assert s.document(base).status_code == 200
        assert s.document(edited).status_code == 200
        r = s.post(
            "fill_sorries",
            {
                "text": edited,
                "mode": "document",
                "timeout_s": 5,
                "max_total_s": 30,
                "try0_s": 2,
                "nitpick_s": 2,
                "isar": False,
                "split": False,
            },
        )
        assert r.status_code == 202, r.text[:300]
        assert r.json().get("n") == 1, r.json()
        s.api.http.delete(f"/api/v1/sessions/{s.sid}/fill_sorries", headers={"X-Lease-Id": s.lease})

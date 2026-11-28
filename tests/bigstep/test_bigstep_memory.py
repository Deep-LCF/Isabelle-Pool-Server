"""A big-step build and memory (``bigstep/build_verify.py``, ``docs/MEMORY.md`` §7): a kernel kill is
no verdict on the text (503), a build at its own prover's cap is a failed build (200), and the waits
before a build count in its time."""

from __future__ import annotations

import asyncio
from typing import Any, Dict

import pytest

from server.app.core.config import Server

from tests.memory.test_memory_api import LEASE, SID, api, poly_line  # noqa: F401  (fixture)
from tests.memory.test_memory_error_own_call import KILL_THEORY, _bigstep
from tests.memory.test_memory_error_scope import HONEST_FAIL, _big_mgr, _two_clients, _untouched
from tests.memory.test_memory_errors import _Job, _Manager, _other, _step, _undo_session
from tests.test_isolation_round2_bigstep import _BigStepManager, fake_build  # noqa: F401  (fixture)


# Second fix round (BUILDER_BRIEF_ROUND2_FIXES2.md, 2026-11-23), Part B and C1: memory. The
# reviewer's scratch tests (``r3audit_MEM/snap/tests/test_mem3_scratch.py``) assert the behaviour
# found on ``22733a5``; here each is copied with its assertion inverted.
#
# B1 (MEM3-1): a build's memory failure is decided from process facts only (the build process's
# exit status, with the container's OOM-kill count: ``build_memory``), never from log text that a
# client's theory can shape.

KILL_LOG = (b'Build_x FAILED (see also "isabelle build_log -H Error Build_x")\n'
            b'*** Failed to apply initial proof method (line 2 of "Foo.thy"):\n'
            b"*** goal (1 subgoal):\n"
            b"***  1. ''KILL SIGNAL'' = ''x''\n"
            b'*** At command "by" (line 2 of "Foo.thy")\n')


LITERAL_THEORY = ("theory Foo imports Main begin\n"
                  "lemma l: \"True\" using \\<open>exception Size raised\\<close> by simp\nend\n")


LITERAL_LOG = (b'Build_x FAILED (see also "isabelle build_log -H Error Build_x")\n'
               b'*** Failed to retrieve literal fact (line 2 of "/tmp/x/Foo.thy"):\n'
               b"*** exception Size raised\n"
               b'*** At command "using" (line 2 of "/tmp/x/Foo.thy")\n')


# ---- B1 (MEM3-1): process facts only -----------------------------------------------------------


@pytest.mark.parametrize("strict", [False, True], ids=["permissive", "strict"])
@pytest.mark.parametrize("log", [KILL_LOG, LITERAL_LOG], ids=["kill_signal_goal", "literal_fact"])
def test_b1_log_text_a_client_shapes_is_a_plain_failed_build(fake_build, tmp_path, monkeypatch,
                                                              strict, log):
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", not strict)
    mgr, other = _big_mgr(tmp_path, "critical")
    fake_build["rc"], fake_build["out"], fake_build["err"] = 1, log, b""
    r = _bigstep(mgr, KILL_THEORY if log is KILL_LOG else LITERAL_THEORY)
    body = r.json()
    assert r.status_code in (200, 422) and body.get("error") != "memory_pressure", body
    _untouched(mgr, other)  # not even at critical


def test_b1_a_build_process_killed_by_signal_9_is_still_a_memory_error(fake_build, tmp_path):
    mgr, other = _big_mgr(tmp_path, "ok")
    mgr.verifier.oom_kills = iter([0, 1]).__next__  # the OOM-kill count rose during the build
    fake_build["rc"], fake_build["err"] = 137, b"some output\n"
    body = _bigstep(mgr, KILL_THEORY).json()
    assert body.get("error") == "memory_pressure" and body["memory_scope"] == "container", body


def test_b1_no_log_text_reader_is_left_on_the_big_step_path():
    import inspect  # noqa: PLC0415

    from server.app.memory import build_memory  # noqa: PLC0415
    from server.app.bigstep import build_verify  # noqa: PLC0415
    for mod in (build_memory, build_verify):
        src = inspect.getsource(mod)
        assert "log_memory_line" not in src and "KILL SIGNAL" not in src, mod.__name__


# Round 2 fixes, Part A (reviewer's brief BUILDER_BRIEF_ROUND2_FIXES.md, 2026-11-21): decision 1
# revised. The reviewer's scratch tests (``r2audit_MEM/snap/tests/test_mem2_scratch.py`` S1–S3,
# S9, S9c; ``r2audit_FILL``; ``r2audit_BIG``) assert the behaviour found on ``d727f23``; here each is
# copied with its assertion inverted.
#
# A1 (H1): a pattern counts only at the head of an error message, never inside a printed goal;
# ``Interrupt`` only as the whole message. (The server-wide part of a memory error, the suspension,
# was removed by the memory round, sub-decision ①; its tests went with it.)

def test_a1_s3_a_bigstep_whose_proof_fails_on_such_a_goal_is_unsolved(api, fake_build, tmp_path):
    s, other, _ = _two_clients()

    class _Big(_BigStepManager, _Manager):
        def __init__(self) -> None:
            _Manager.__init__(self, s, other)
            _BigStepManager.__init__(self, tmp_path)

    mgr = _Big()
    mgr.jobs = {str(other.session_id): _Job()}
    fake_build["rc"] = 1
    fake_build["err"] = ("*** " + HONEST_FAIL.replace("\n", "\n*** ") +
                         "\n*** At command \"by\" (line 3 of \"Foo.thy\")\n").encode()
    from tests.test_isolation_round2_bigstep import _post  # noqa: PLC0415
    r = _post(api(mgr))
    body = r.json()
    assert r.status_code == 200 and body["retry"] == "change_input", body
    _untouched(mgr, other)


def test_a7_a_build_that_exits_137_is_no_verdict_and_suspends_nothing_at_ok(api, fake_build,
                                                                             tmp_path):
    from tests.test_isolation_round2_bigstep import _post  # noqa: PLC0415
    mgr, other = _big_mgr(tmp_path, "ok")
    mgr.verifier.oom_kills = iter([0, 1]).__next__  # the OOM-kill count rose during the build
    fake_build["rc"] = 137
    fake_build["err"] = b"Foo FAILED\n"
    r = _post(api(mgr))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == "unchanged" and body["retry"] == "unknown", body
    assert "signal 9" in body["detail"] or "KILL" in body["detail"], body
    assert "suspension" not in body
    _untouched(mgr, other)


def test_a7_a_memory_line_in_the_log_alone_is_no_memory_error(api, fake_build, tmp_path):
    """The log is client-shaped text: a memory line in it decides nothing (second fix round
    B1, MEM3-1); the build is a plain failure unless a process fact says memory."""
    from tests.test_isolation_round2_bigstep import _post  # noqa: PLC0415
    mgr, other = _big_mgr(tmp_path, "ok")
    fake_build["rc"] = 1
    fake_build["err"] = ("*** Run out of store - interrupting threads\n" +
                         "*** some later output line\n" * 400).encode()
    r = _post(api(mgr))
    assert r.status_code == 200 and r.json().get("error_kind") is None, r.json()
    _untouched(mgr, other)


def test_b1_a_build_killed_by_signal_9_is_container(api, fake_build, tmp_path):
    from tests.test_isolation_round2_bigstep import _post  # noqa: PLC0415
    mgr, _other_s = _big_mgr(tmp_path, "ok")
    mgr.verifier.oom_kills = iter([0, 1]).__next__  # the OOM-kill count rose during the build
    fake_build["rc"] = 137
    fake_build["err"] = b"Foo FAILED\n"
    assert _post(api(mgr)).json()["memory_scope"] == "container"


def test_b1_heap_busy_says_unknown(monkeypatch):
    import time as _t  # noqa: PLC0415

    from server.app.core.config import Heap  # noqa: PLC0415
    from tests.test_round2_decisions import _heap_client, _heap_post  # noqa: PLC0415
    monkeypatch.setattr(type(Heap), "ADMISSION_WAIT_S", 0.2, raising=False)
    client, _started, app = _heap_client(lambda kind: _t.sleep(1.0))
    try:
        body = _heap_post(client).json()
    finally:
        app.dependency_overrides.clear()
    assert body["error"] == "heap_busy" and body["memory_scope"] == "unknown", body


# ---- B5 (3-i): bigstep_busy for the memory check says unknown, as heap_busy does ---------------


def test_b5_bigstep_busy_for_the_memory_check_says_unknown(fake_build, tmp_path):
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from server.app.api.v1.deps import get_session_manager  # noqa: PLC0415
    from server.app.main import app  # noqa: PLC0415
    from tests.test_isolation_round2_bigstep import (OK_MEMORY, _manager, _slow_check,  # noqa: PLC0415
                                                     _text)
    sm = _manager([OK_MEMORY], 1, tmp_path)
    _slow_check(sm, {1}, seconds=1.0)
    app.dependency_overrides[get_session_manager] = lambda: sm
    try:
        big = TestClient(app, raise_server_exceptions=False).post(
            "/api/v1/sessions/bigstep", json={"theory_name": "A", "theory": _text("A"), "timeout": 0.3})
    finally:
        app.dependency_overrides.pop(get_session_manager, None)
    bb = big.json()
    assert big.status_code == 409 and bb["error"] == "bigstep_busy", bb
    assert bb["retry"] == "unknown" and "retry_after_s" not in bb, bb
    assert big.headers.get("retry-after") is None
    assert bb["memory_scope"] == "unknown" and bb["check"] == "/api/v1/memory", bb
    assert "memory admission check" in bb["detail"] and "retry later" not in bb["detail"], bb


def test_b5_the_slot_and_lock_reasons_keep_after_seconds():
    from server.app.errors import Retry  # noqa: PLC0415
    from server.app.bigstep.build_verify import _busy  # noqa: PLC0415
    for why in ("slot", "lock", "start"):
        exc = _busy(why, 1.0)
        assert exc.retry is Retry.AFTER_SECONDS and exc.retry_after_s == 5, why


# Third fix round, Part B (memory and the safety net; the reviewer's MEM and NET re-audit of the
# second fix round, 2026-11-23). Unit-level fakes only: no server, no Isabelle.
#
# B1's tests (the release ledger's read) went with the ledger (the replacement round, M1), and the
# GC pass's (B2, B4 N3/N4) with the GC pass (the memory round, sub-decision ②); the sweep's tier read
# stays.

def test_b4_b1d_an_exit_by_signal_minus_9_is_no_verdict(fake_build, tmp_path):  # noqa: F811
    from server.app.memory import build_memory  # noqa: PLC0415
    from tests.memory.test_memory_error_own_call import KILL_THEORY, _bigstep  # noqa: PLC0415
    from tests.memory.test_memory_error_scope import _big_mgr  # noqa: PLC0415
    assert build_memory.build_kill(-9, 0, 1) is not None
    mgr, _other = _big_mgr(tmp_path, "ok")
    mgr.verifier.oom_kills = iter([0, 1]).__next__  # the OOM-kill count rose during the build
    fake_build["rc"], fake_build["err"] = -9, b""
    body = _bigstep(mgr, KILL_THEORY).json()
    assert body.get("error") == "memory_pressure" and body["memory_scope"] == "container", body


def test_b4_b1e_a_plain_exit_1_is_a_failed_build_with_no_database_read(fake_build, tmp_path):  # noqa: F811
    """The build tool's exit code alone says "killed": a plain exit 1 is a failed build, and
    no build log database is read."""
    import inspect  # noqa: PLC0415

    from server.app.bigstep import build_verify  # noqa: PLC0415
    from server.app.memory import build_memory  # noqa: PLC0415
    from tests.memory.test_memory_error_own_call import KILL_THEORY, _bigstep  # noqa: PLC0415
    from tests.memory.test_memory_error_scope import _big_mgr  # noqa: PLC0415
    mgr, _other = _big_mgr(tmp_path, "ok")
    fake_build["rc"], fake_build["err"] = 1, b"Build_x FAILED\n"  # a plain exit 1
    r = _bigstep(mgr, KILL_THEORY)
    body = r.json()
    assert r.status_code == 200 and body["retry"] == "change_input", body
    for mod in (build_memory, build_verify):
        assert "sqlite3" not in inspect.getsource(mod), mod.__name__


# Fourth fix round, Part B (memory; the reviewer's MEM re-audit of the third fix round,
# 2026-11-23). Unit-level fakes only: no server, no Isabelle. Each test starts from the reviewer's
# scratch test for its finding (``r5audit_MEM/snap2/tests/test_mem5_scratch.py``), inverted.

def test_b6_mem4_3_a_build_at_its_own_provers_cap_is_a_failed_build(fake_build, tmp_path):  # noqa: F811
    """MEM4-3: Poly/ML at its own cap prints "Run out of store", then "Failed to recover", and
    exits 1; no process fact says memory, so the build is a verdict: 200, success false,
    retry change_input (the same text fails again at the same cap)."""
    from tests.memory.test_memory_error_own_call import KILL_THEORY, _bigstep  # noqa: PLC0415
    from tests.memory.test_memory_error_scope import _big_mgr  # noqa: PLC0415
    mgr, _other = _big_mgr(tmp_path, "ok")
    fake_build["rc"] = 1
    fake_build["err"] = b"Run out of store - interrupting threads\nFailed to recover - exiting\n"
    r = _bigstep(mgr, KILL_THEORY)
    body = r.json()
    assert r.status_code == 200 and body["success"] is False and body["retry"] == "change_input", body


# The full-operation audit's merge gate (REVIEW_FULL_OPERATION.md §3), host side: one section
# per finding, each failing before its fix. Live counterparts: tests/live/test_full_operation_live.py.
# The evaluation side (F6, and G5's tests of F6 and F7) is in the evaluation repository.

# ----- F9: a timed-out build is killed with its prover, which runs in a session of its own --------

@pytest.mark.skipif(__import__("sys").platform == "win32", reason="POSIX process groups")
def test_f9_a_killed_build_takes_its_detached_process_with_it() -> None:
    import sys  # pylint: disable=import-outside-toplevel
    from server.app.bigstep import build_verify  # pylint: disable=import-outside-toplevel
    from server.app.core import process_tree  # pylint: disable=import-outside-toplevel

    async def go() -> Any:
        env, mark = build_verify.build_env()
        # a stand-in build: a shell (the group leader) whose child leaves the group with setsid,
        # as Isabelle's bash_process does for the build's Poly/ML process (a Python child, whose
        # environment psutil reads on macOS too, where a system binary's is not readable)
        proc = await asyncio.create_subprocess_exec(
            "bash", "-c", '"$PY" -c "import os, time; os.setsid(); time.sleep(300)" & sleep 300',
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=dict(env, PY=sys.executable), start_new_session=True)
        detached: list = []
        for _ in range(50):
            detached = [p for p in process_tree.marked(build_verify.BUILD_MARK_KEY, mark)
                        if process_tree.pgid_of(p) not in (None, proc.pid)]
            if detached:
                break
            await asyncio.sleep(0.1)
        assert detached, "the stand-in never detached"
        await build_verify.kill_build_tree(proc, mark=mark, reap_timeout=10.0)
        return detached, [p for p in detached if process_tree.running(p)]

    detached, alive = asyncio.run(go())
    assert not alive, f"the detached process {alive} outlived the build's kill"

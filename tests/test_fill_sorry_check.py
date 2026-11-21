"""FILL2-10 (round 2 fixes E4; owner, 2026-11-21: "a lemma should never be proven by some lemma
that contains sorry"): the fill job checks every proof it finds against Isabelle's record of the
theorem's dependencies before a row says ``proved``.

Part 1, the plumbing: ``Session.fill_check_at_command`` asks the backend (Scala
``Document_Utils.fill_check_at_command_json``, the ML query ``isabelle_pool_server_fill_check``)
and parses its answer. The ML check itself was run offline against a HOL theory (the M2 case, a
``[simp]`` sorry lemma used by ``simp``/``auto``, unnamed lemmas, Isar and apply proofs, local
facts by name and as ``this``, split leaves): claude-work evidence, not a host test, since the
host suite runs no Isabelle.
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import uuid
from pathlib import Path

from server.app.services import backend_waits, sledgehammer_budget
from server.app.services.session_memory import MemoryAwareSession

ROOT = Path(__file__).resolve().parents[1]
REPL_ML = ROOT / "server/repl/src/ml/REPL.ML"
DOC_UTILS = ROOT / "server/repl/src/main/scala/repl/document_utils.scala"


class _Raw:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def fill_check_at_command(self, index, text, check_s):
        self.calls.append((index, text, check_s))
        return self.reply

    def mem_stats(self):
        return {}

    def exit(self):
        return None


class _Backend:
    def __init__(self, reply):
        self.raw = _Raw(reply)

    def submit(self, fn):
        fut = concurrent.futures.Future()
        try:
            fut.set_result(fn())
        except Exception as e:  # noqa: BLE001
            fut.set_exception(e)
        return fut

    def close(self):
        return None


def _session(reply):
    return MemoryAwareSession(
        session_id=uuid.uuid4(), session_theories=[], loaded_theories=["x"], dependency_key="k",
        wrapper_theory=None, session_field="HOL", backend=_Backend(reply), task_group="default")


def test_fill_check_at_command_passes_the_text_and_parses_the_walk():
    reply = {"checked": True, "sorry": ["Scratch.m2_false"], "sorry_local": [], "sorry_unnamed": False}
    s = _session(json.dumps(reply))
    out = s.fill_check_at_command(7, "using m2_false by auto", 30)
    assert out == reply
    assert s.backend.raw.calls == [(7, "using m2_false by auto", 30)]


def test_fill_check_at_command_bad_reply_is_no_check():
    out = _session("not json").fill_check_at_command(1, "by simp", 10)
    assert out["checked"] is False and out["error"]


def test_fill_check_budgets_agree_with_scala():
    """Python waits past the JVM's own budget (REPL-11): Scala adds the same 30 s margin."""
    scala = DOC_UTILS.read_text(encoding="utf-8")
    m = re.search(r"def fill_check_budget_ms\(check_s: Int\): Long = \(check_s\.toLong \+ (\d+)L\)", scala)
    assert m and float(m.group(1)) == sledgehammer_budget.FILL_CHECK_MARGIN_S
    assert backend_waits.fill_check_wait_s(30) > sledgehammer_budget.fill_check_budget_s(30)
    assert sledgehammer_budget.fill_check_s(1) == sledgehammer_budget.FILL_CHECK_MIN_S
    assert sledgehammer_budget.fill_check_s(1000, cap_s=300) == 300


def test_the_query_is_registered_where_scala_calls_it():
    ml = REPL_ML.read_text(encoding="utf-8")
    scala = DOC_UTILS.read_text(encoding="utf-8")
    assert 'name = "isabelle_pool_server_fill_check"' in ml
    assert '"isabelle_pool_server_fill_check_query"' in scala
    # the answer keys Scala reads are the ones ML writes
    for key in ("check=ok", "sorry=", "sorry_local=", "sorry_unnamed=1", "error="):
        assert key in ml

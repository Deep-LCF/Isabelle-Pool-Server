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

import asyncio  # noqa: E402
import concurrent.futures
import json
import re
import time  # noqa: E402
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional  # noqa: E402

from server.app.core import budgets
from server.app.fill import fill_stages  # noqa: E402
from server.app.gateway import backend_waits
from server.app.sessions.session_class import MemoryAwareSession
from server.app.smallstep import session_ops  # noqa: E402
from tests.fill import test_fill_isolation as tir  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


SORRY_ML = ROOT / "server/repl/src/ml/IPS_Sorry_Check.ML"


SLEDGEHAMMER_ML = ROOT / "server/repl/src/ml/IPS_Sledgehammer.ML"


DOC_UTILS = ROOT / "server/repl/src/main/scala/repl/document/document_utils.scala"


class _Raw:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def fill_check_at_command(self, index, text, check_s):
        self.calls.append((index, text, check_s))
        return self.reply

    def ml_heap(self):
        return ""

    def ml_pid(self):
        return ""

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
        session_id=uuid.uuid4(),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=_Backend(reply),
        task_group="default",
    )


def test_fill_check_at_command_passes_the_text_and_parses_the_walk():
    reply = {
        "checked": True,
        "skip_proof": True,
        "oracles": ["skip_proof"],
        "rests_on": ["m2_false"],
        "error": None,
    }  # CONTRACT §1's five keys
    s = _session(json.dumps(reply))
    out = s.fill_queries.fill_check_at_command(7, "using m2_false by auto", 30)
    assert out == reply
    assert s.backend.raw.calls == [(7, "using m2_false by auto", 30)]


def test_fill_check_at_command_bad_reply_is_no_check():
    out = _session("not json").fill_queries.fill_check_at_command(1, "by simp", 10)
    assert out["checked"] is False and out["error"]


def test_fill_check_budgets_agree_with_scala():
    """Python waits past the JVM's own budget (REPL-11): Scala adds the same 30 s margin."""
    scala = DOC_UTILS.read_text(encoding="utf-8")
    m = re.search(
        r"def fill_check_budget_ms\(check_s: Int\): Long = \(check_s\.toLong \+ (\d+)L\)", scala
    )
    assert m and float(m.group(1)) == budgets.FILL_CHECK_MARGIN_S
    assert backend_waits.fill_check_wait_s(30) > budgets.fill_check_budget_s(30)
    assert budgets.fill_check_s(1) == budgets.FILL_CHECK_MIN_S
    assert budgets.fill_check_s(1000, cap_s=300) == 300


def test_the_query_is_registered_where_scala_calls_it():
    ml = SORRY_ML.read_text(encoding="utf-8")
    scala = DOC_UTILS.read_text(encoding="utf-8")
    assert 'name = "isabelle_pool_server_fill_check"' in ml
    assert '"isabelle_pool_server_fill_check_query"' in scala
    # the answer keys Scala reads are the ones ML writes (design A, CONTRACT §1; the full check:
    # tests/test_sorry_check_record.py)
    for key in ('"checked=1"', '"skip_proof=" ^', '"oracle="', '"rests_on="', '"error=" ^'):
        assert key in ml, key


RESTS = "rests_on_sorry"  # RESTS


def _answer(rests: List[str] = ()) -> Dict[str, Any]:  # type: ignore[assignment]
    """The check's answer (CONTRACT §1): ``rests`` the sorried theorems the found proof's own
    theorem rests on (none: clean)."""
    return {
        "checked": True,
        "skip_proof": bool(rests),
        "oracles": ["skip_proof"] if rests else [],
        "rests_on": list(rests),
        "error": None,
    }


class _CheckSess(tir._FSess):  # pylint: disable=protected-access
    """The isolation round's fill fake, whose check answers from a table keyed by (host, text):
    what Isabelle's walk would say of that proof there. It records each check and whether the
    session's operation was held while it ran."""

    fill_queries = property(lambda self: self)  # the session and its fill queries, in one fake

    def __init__(
        self,
        checks: Dict[Any, Dict[str, Any]],
        final: Optional[Dict[Any, Dict[str, Any]]] = None,
        **kw: Any,
    ) -> None:
        super().__init__(**kw)
        self.checks_table, self.checks = checks, []  # type: ignore[var-annotated]
        self.final_table = (
            final or {}
        )  # the final check's answers in patched_text (A2), after a load

    def fill_check_at_command(self, index: int, text: str, check_s: int) -> Any:
        self.checks.append((index, text, session_ops.op_lock(self).locked()))
        if self.pass2 and (index, text) in self.final_table:
            return self.final_table[(index, text)]
        return self.checks_table.get((index, text)) or {
            "checked": False,
            "error": f"no answer for {text!r}",
        }


def _hammer(table: Dict[int, str]) -> Callable[..., Any]:
    def hammer(_s: Any, index: int, _g: int, _isar: bool) -> Any:
        method = table.get(index)
        return {
            "found": True,
            "subgoals": 1,
            "results": [f"Try this: {method} (2 ms)"] if method else ["No proof found"],
        }

    return hammer


def _two(a: str, b: str) -> Any:
    text = f"{a}\n{b}\n"
    cmds = [
        tir._cmd(0, "lemma", 1),  # pylint: disable=protected-access
        tir._cmd(1, "sorry", 1, a.index("sorry") + 1),  # pylint: disable=protected-access
        tir._cmd(2, "lemma", 2),  # pylint: disable=protected-access
        tir._cmd(3, "sorry", 2, b.index("sorry") + 1),  # pylint: disable=protected-access
    ]
    return text, cmds


def _run_job(sess: _CheckSess, text: str, cmds: List[Dict[str, Any]], **kw: Any) -> Any:
    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, text, cmds, **kw)  # pylint: disable=protected-access
        while job.status not in ("done", "cancelled", "error"):
            await asyncio.sleep(0.02)
        return job

    return asyncio.run(go())


def test_m2_a_proof_from_a_still_sorry_target_is_not_proved_and_names_it():
    """EVAL_D8b §12 M2 run 1: sledgehammer proved a later target `using m2_false by auto`,
    m2_false an earlier target that is false and still sorry; the row said `proved`."""
    text, cmds = _two(
        'lemma m2_false: "(1::nat) = 2" sorry', 'lemma t: "(1::nat) = 2 | False" sorry'
    )
    sess = _CheckSess(
        {(2, "using m2_false by auto"): _answer(rests=["m2_false"])},
        hammer=_hammer({2: "using m2_false by auto"}),
    )
    job = _run_job(sess, text, cmds)
    body = job.to_dict()
    row = body["results"][1]
    assert row["outcome"] == RESTS and row["method"] is None
    assert "m2_false" in row["reason"] and row["rests_on"] == ["m2_false"]
    assert "using m2_false" not in body["patched_text"] and body["filled"] == 0
    assert sess.checks == [(2, "using m2_false by auto", True)]  # in the step's own operation


def test_a_simp_sorry_lemma_that_try0_s_auto_picks_up_is_caught():
    text, cmds = _two('lemma bad [simp]: "f x = 0" sorry', 'lemma t: "f 3 = 0" sorry')
    sess = _CheckSess(
        {(2, "by auto"): _answer(rests=["bad"])},
        probes={0: tir.ATOM, 2: dict(tir.ATOM, try0="by auto")},
        hammer=_hammer({}),
    )
    job = _run_job(sess, text, cmds, try0_s=1)
    body = job.to_dict()
    row = body["results"][1]
    assert row["outcome"] != "proved" and row["method"] is None
    assert "bad" in row["reason"] and row["rests_on"] == ["bad"]
    assert "by auto" not in body["patched_text"]
    assert [c[:2] for c in sess.checks] == [(2, "by auto")] and all(c[2] for c in sess.checks)
    assert any(call[1] == 2 for call in sess.calls)  # the hammer still had its turn


def test_a_proof_whose_check_could_not_run_is_not_proved():
    text, cmds = _two('lemma a: "A" sorry', 'lemma b: "B" sorry')
    sess = _CheckSess({}, hammer=_hammer({0: "by blast"}))  # no answer: the check failed
    job = _run_job(sess, text, cmds)
    row = job.to_dict()["results"][0]
    assert (
        row["outcome"] == "error"
        and row["method"] is None
        and "could not be checked" in row["reason"]
    )


def test_a_multi_subgoal_replacement_is_checked_once_as_patched():
    text = 'lemma a: "A & B"\n  apply (rule conjI)\n  sorry\n'
    cmds = [tir._cmd(0, "lemma", 1), tir._cmd(1, "apply", 2), tir._cmd(2, "sorry", 3, 3)]  # pylint: disable=protected-access

    def hammer(_s: Any, index: int, g: int, _isar: bool) -> Any:
        return {
            "found": True,
            "subgoals": 2,
            "results": [f"Try this: by {'simp' if g == 1 else 'auto'} (1 ms)"],
        }

    composed = "apply simp\napply auto\ndone"
    sess = _CheckSess({(1, composed): _answer()}, hammer=hammer)
    job = _run_job(sess, text, cmds)
    row = job.to_dict()["results"][0]
    assert row["outcome"] == "proved" and row["method"] == composed
    assert sess.checks == [(1, composed, True)]


def test_a_late_proof_after_a_cancel_is_judged_by_its_own_check():
    """J1 keeps the proof of the step a cancel waited for; its check ran in that step's operation,
    so a late proof that rests on a sorry is not counted either."""

    def slow(_s: Any, index: int, _g: int, _isar: bool) -> Any:
        time.sleep(0.3)
        return {"found": True, "subgoals": 1, "results": ["Try this: using b by simp (1 ms)"]}

    text, cmds = _two('lemma a: "A" sorry', 'lemma b: "B" sorry')
    sess = _CheckSess({(0, "using b by simp"): _answer(rests=["b"])}, hammer=slow)

    async def go() -> Any:
        mgr = tir._FMgr()  # pylint: disable=protected-access
        job = tir._start(mgr, sess, text, cmds)  # pylint: disable=protected-access
        await asyncio.sleep(0.1)
        await mgr.fill.cancel_job(sess.session_id, sess)
        await asyncio.sleep(0.05)
        return job

    job = asyncio.run(go())
    row = job.to_dict()["results"][0]
    assert row["outcome"] != "proved" and row["method"] is None and "b" in row["rests_on"]
    assert "using b by simp" not in job.patched_text()[0]


def test_a_later_stage_s_own_reason_does_not_hide_the_refused_lemma():
    text, cmds = _two('lemma bad [simp]: "f x = 0" sorry', 'lemma t: "f 3 = 0" sorry')

    def broken(_s: Any, index: int, _g: int, _isar: bool) -> Any:
        return {"found": False, "subgoals": 1, "error": "the provers failed (stand-in)"}

    sess = _CheckSess(
        {(2, "by auto"): _answer(rests=["bad"])},
        probes={0: tir.ATOM, 2: dict(tir.ATOM, try0="by auto")},
        hammer=broken,
    )
    row = _run_job(sess, text, cmds, try0_s=1).to_dict()["results"][1]
    # try0's proof rests on bad: not proved; the later stage's own reason is there, and the
    # refused theorem stays named
    assert row["outcome"] == "error" and "the provers failed" in row["reason"]
    assert "bad" in row["reason"] and row["rests_on"] == ["bad"] and row["confirmed"] is None


# ---- part 3: sledgehammer leaves out every fact that rests on sorry (design A: no `keep`) --------


def test_the_fill_hammer_has_del_and_the_interactive_one_does_not():
    """``del:`` is the fill job's (part 2 of E4); the interactive answers are checked instead,
    so a caller still sees a suggestion that rests on sorry, listed apart (ii = (a))."""
    ml = SLEDGEHAMMER_ML.read_text(encoding="utf-8")
    fill = ml[
        ml.index("fun sledgehammer_fill") : ml.index("\nend;", ml.index("fun sledgehammer_fill"))
    ]
    tip = ml[ml.index("fun sledgehammer_results") : ml.index("fun sledgehammer_fill")]
    assert (
        "(IPS_Sorry_Check.sorry_fact_override bwd_state)" in fill
    )  # every sorried fact (keep is gone, 6 A6)
    assert "Sledgehammer_Fact.no_fact_override" in tip


# ---- review fixes: the split pass's own document; the cancel's wait ------------------------------


def test_a_cancel_waits_for_the_check_in_the_step_s_operation(monkeypatch):
    """The step's operation holds the session for the hammer and then the check (audit F11's
    bound); the first load's term is set aside here, since its reset allowance is larger."""
    from types import SimpleNamespace  # pylint: disable=import-outside-toplevel

    from server.app.core.budgets import fill_check_s, http_wait_at_s  # pylint: disable=import-outside-toplevel
    from server.app.gateway.backend_waits import fill_check_wait_s  # pylint: disable=import-outside-toplevel

    for name in ("reset_wait_s", "report_call_wait_s", "read_wait_s"):
        monkeypatch.setattr(fill_stages, name, lambda *a, **k: 0.0)
    job = SimpleNamespace(timeout_s=30, try0_s=5, nitpick_s=10, load_timeout=1.0)
    assert fill_stages.job_wait_s(job) >= http_wait_at_s(30) + fill_check_wait_s(fill_check_s(30))

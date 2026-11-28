"""The fill job's final load (``fill/fill_final.py``): ``patched_text`` loaded once when the job ends;
its rows confirmed or dropped."""

from __future__ import annotations

import asyncio
from typing import Any

from server.app.fill import fill_final

from tests.sorry_check.test_fill_lemmas import FINAL, TWO, TWO_CMDS  # noqa: E402
from tests.test_round2_fixes6_a3 import (  # noqa: E402
    NONE,
    Sess,
    clean,
    cmd as rcmd,
    hammer,
    run_job,
    sorried,
)


# The seventh round, item 10 (END8-5): the reviewer's V2 and V9 (``SP/r8audit_END/test_r8_end.py``),
# which kill two mutants every earlier test let live: C1-m4 (the reaper's pre-cancel re-check
# without the activity time) and C3-m5 (``job.final_loads`` never counted).

def test_v9_a_final_load_that_raises_counts_its_load() -> None:
    """``job.final_loads`` feeds the discard record's ``loads`` (FILLEND7-3, via ``provisional``) and
    the generic error path's ``loads``. The builder's FILLEND7-3 test sets ``final_loads`` by hand,
    so a mutant that never counts (C3-m5) passes every test. Here a real final load raises."""
    from tests import test_isolation_round as tir  # pylint: disable=import-outside-toplevel
    from tests import test_round2_fixes6_a3 as a3  # pylint: disable=import-outside-toplevel
    from tests import test_round2_fixes6_c3 as c3  # pylint: disable=import-outside-toplevel

    class Boom(a3.Sess):
        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            raise RuntimeError("boom: the gateway failed mid-load")

    job, _t, _leaves = c3._split_job()  # pylint: disable=protected-access
    asyncio.run(fill_final.run(tir._FMgr().fill, job, Boom({}, [])))  # pylint: disable=protected-access
    print("\nV9 final_check:", job.final_check, "| final_loads:", job.final_loads)
    assert job.final_check["loads"] == 1  # type: ignore[index]


# The seventh round (round 2): the replacement round's re-audit findings, fixed test first
# (`claude-work/2026-11-24-review-round2-fixes6/REAUDIT.md`; owner, 2026-11-24: "approve and you
# build these"; plan `claude-work/2026-11-24-impl-round2-fixes7/PLAN.md`).

# ---- item 10, END8-4: a close's own answer says the closed session's document holds no patched_text --


def test_a_closes_answer_says_its_document_holds_no_patched_text() -> None:
    from server.app.api.v1.routes import sessions  # pylint: disable=import-outside-toplevel
    told = {"fill_job": {"status": "done", "final_check": {"status": "confirmed", "document_holds_patched_text": True,
                                                           "note": "the session's document holds patched_text"}},
            "note": sessions.FILL_CANCELLED_NOTE}
    out = sessions.closed_answer(told)
    fc = out["fill_job"]["final_check"]
    assert fc["document_holds_patched_text"] is False and "closed" in fc["note"]
    assert sessions.closed_answer({}) == {}


def test_f9_a_kept_proof_the_report_does_not_cover_is_kept_not_confirmed() -> None:
    final = {"success": True, "commands": [rcmd(0, "lemma", 1), rcmd(2, "lemma", 2), rcmd(3, "sorry", 2, 14)]}
    sess = Sess({(0, "by simp"): clean()}, [final], hammer=hammer({0: "by simp"}))
    body = run_job(sess, TWO, TWO_CMDS).to_dict()
    fc = body["final_check"]
    assert fc["status"] == "not_confirmed" and "holds no command" in fc["reason"], fc
    (a, _b) = body["results"]
    assert a["outcome"] == "proved" and a["confirmed"] is None and "by simp" in body["patched_text"]

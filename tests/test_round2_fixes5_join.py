"""Fifth fix round: the joins of the three helpers' parts, read on the server's own bodies.

- A2 (SORRY helper: ``may_rest_on`` on every row) with the final check (FILL helper): the final
  check re-reads ``may_rest_on`` as it re-reads ``lemma_rests_on``, so a confirmed row names what
  the check of ``patched_text`` names."""
from __future__ import annotations

from tests import test_isolation_round as tir
from tests.test_fill_sorry_fix2 import _ans, _chain, _run_job

HK = {"name": "hk", "key": "hk", "via": "the obtain of hk"}


def test_join_the_final_check_rereads_may_rest_on() -> None:
    sess = _chain({(2, "using a by simp"): dict(_ans(), may_rest_on=[HK]), (5, "using b by simp"): _ans()})
    body = _run_job(sess, tir.THREE, tir.THREE_CMDS, try0_s=1).to_dict()
    a, b, c = body["results"]
    assert [r["confirmed"] for r in (a, b, c)] == [True, True, True]
    assert b["outcome"] == "proved" and b["may_rest_on"] == ["hk"]  # the final check's notes
    assert "hk" in b["reason"]  # named as unknown, never refused (owner Q8-3 (i))
    assert a["may_rest_on"] == [] and c["may_rest_on"] == []

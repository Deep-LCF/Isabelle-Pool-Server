"""A1 of the third fix round, the LSP MCP's side (``BUILDER_BRIEF_ROUND2_FIXES3.md`` §2 A1; owner
2026-11-23, Q2 = (a): "a row that waits for the final check is not proved until the check
confirms it"). The advice waits for ``confirmed``.

The server's contract (built by the Part A helper; here with fakes):
- while a job is not over, a row whose proof rests on the job's own proofs (``depends_on``), or
  that waits as a candidate, has outcome ``awaiting_check``: it is not in ``filled``, and its proof
  is not in the status's ``patched_text``;
- when the job ends, it is ``proved`` with ``confirmed: true`` if the server's final check
  confirmed it, else ``rests_on_sorry`` with ``confirmed: false`` and a reason (a drop, or an end
  that ran no check: a memory stop, a release, a close, a discard, the job's own exception);
- the body carries ``final_check: {status (running|confirmed|dropped|not_confirmed|not_run|
  not_needed), loads, reason, document_holds_patched_text, note}``.

The LSP never counts or advises an ``awaiting_check`` row as proved: it says those lines wait for
the server's final check, and to poll until the job is over; ``isabelle_fill_sorries`` polls until
then. Fakes only: no server."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

import pytest
from test_isolation_round2_mcp import DocFake
from test_isolation_round_mcp import _clear, _thy

pytest.importorskip("mcp")

TEXT = "theory T imports Main begin\nlemma a: True sorry\nlemma c: True using a sorry\nend\n"


def _final(status: Optional[str], reason: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if status is None:
        return None
    return {"status": status, "loads": 0 if status in ("running", "not_run") else 1,
            "reason": reason, "document_holds_patched_text": status == "confirmed", "note": None}


def _body(status: str, c_row: Dict[str, Any], final: Optional[Dict[str, Any]],
          filled: int = 1) -> Dict[str, Any]:
    return {"status": status, "stopping": False, "n": 2, "done": 2, "filled": filled,
            "pass": 2 if final else 1, "error": None, "final_check": final,
            "patched_text": "theory T imports Main begin\nlemma a: True by simp\n"
                            "lemma c: True using a sorry\nend\n",
            "eta_s": {"typical": 3, "worst": 9},
            "results": [
                {"index": 2, "line": 2, "outcome": "proved", "method": "by simp",
                 "rests_on": [], "depends_on": [], "confirmed": None},
                {"index": 4, "line": 3, **c_row}]}


AWAITING = {"outcome": "awaiting_check", "method": "by (rule a)", "rests_on": ["T.a"],
            "depends_on": [2], "confirmed": None,
            "reason": "its proof rests on this job's own proof of line 2: it waits for the final check"}
CONFIRMED = {"outcome": "proved", "method": "by (rule a)", "rests_on": [], "depends_on": [2],
             "confirmed": True, "reason": "proved in patched_text"}
NOT_RUN = {"outcome": "rests_on_sorry", "method": None, "rests_on": ["T.a"], "depends_on": [2],
           "confirmed": False,
           "reason": "its proof rests on this job's own proofs, which the final check could not "
                     "confirm (it did not run: the session's lease ended with the job); it is not used"}


def _text(out: Dict[str, Any]) -> str:
    return " ".join(out["advice"])


def test_a1_an_awaiting_row_is_neither_proved_nor_by_hand_and_waits_for_the_check():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    out = fill_tools.shape(_body("running", AWAITING, None), continuing=True)
    text = _text(out)
    print("A1 awaiting:", out["advice"])
    assert "[3]" in text and "final check" in text and "isabelle_fill_status" in text
    assert "not proved yet" in text
    assert "Write patched_text" not in text and "prove by hand" not in text
    assert "still contain(s) sorry" not in text and "T.a" not in text  # no lemma advice
    assert "were proved with this job's own proofs" not in text


def test_a1_the_advice_says_when_the_final_check_runs_now():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    out = fill_tools.shape(_body("running", AWAITING, _final("running")), continuing=True)
    assert "final check of patched_text runs now" in _text(out), out["advice"]


def test_a1_a_confirmed_row_is_proved_and_gets_the_whole_text_advice():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    out = fill_tools.shape(_body("done", CONFIRMED, _final("confirmed"), filled=2), continuing=False)
    text = _text(out)
    assert "Write patched_text to the file" in text
    assert "were proved with this job's own proofs" in text
    assert "wait" not in text and "prove by hand" not in text


def test_a1_a_row_left_unconfirmed_by_an_end_without_the_check_is_not_proved():
    """A release (or a close, a discard, the job's own exception) ran no final check: the row is
    ``rests_on_sorry`` with ``confirmed: false``; the final-check line speaks for it (no lemma
    advice: the lemma it rests on is the job's own proof), never "prove by hand"."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    body = _body("cancelled", NOT_RUN, _final("not_run", "the session's lease ended with the job"))
    out = fill_tools.shape(body, continuing=False)
    text = _text(out)
    print("A1 not_run:", out["advice"])
    assert "final check" in text and "[3]" in text and "lease ended" in text
    assert "prove by hand" not in text and "T.a" not in text


def test_a1_a_job_over_whose_row_still_awaits_is_told_unconfirmed():
    """Defensive: a job that is over but whose row still says ``awaiting_check`` (a server that
    broke the contract) is not proved and is told so, never "prove by hand"."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    out = fill_tools.shape(_body("done", AWAITING, _final("confirmed")), continuing=False)
    text = _text(out)
    assert "[3]" in text and "final check" in text and "prove by hand" not in text


def test_a1_a_running_proved_row_on_the_job_s_own_proofs_waits_for_confirmed():
    """The advice waits for ``confirmed``: a row ``proved`` on ``depends_on`` without
    ``confirmed: true`` while the job runs (a server before A1) waits like ``awaiting_check``."""
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    early = {**CONFIRMED, "confirmed": None}
    out = fill_tools.shape(_body("running", early, None, filled=2), continuing=True)
    text = _text(out)
    assert "[3]" in text and "not proved yet" in text
    assert "were proved with this job's own proofs" not in text


# ------------------------------------------------------------- the tool polls until it is over
class _Job(DocFake):
    """A fill job that answers ``statuses`` in turn (the last one again)."""

    def __init__(self, statuses: List[Dict[str, Any]]):
        super().__init__()
        self.statuses = statuses
        self.polls = 0

    async def fill_sorries(self, sid, text, **kw):
        self.fill_state[sid] = "running"
        return self.statuses[0]

    async def fill_status(self, sid, lease_id=None):
        self.polls += 1
        return self.statuses[min(self.polls, len(self.statuses) - 1)]


@pytest.fixture(name="lsp_with")
def _lsp_with(monkeypatch):
    from mcp_servers.lsp import server as lsp_server  # pylint: disable=import-outside-toplevel
    from mcp_servers.lsp.config import Config  # pylint: disable=import-outside-toplevel
    pool, saved = lsp_server.pool, lsp_server.pool._client  # pylint: disable=protected-access
    monkeypatch.setattr(Config, "FILL_POLL_S", 0.01)

    def use(fake):
        pool._client = fake  # pylint: disable=protected-access
        _clear(pool)
        return pool

    yield use
    _clear(pool)
    pool._client = saved  # pylint: disable=protected-access


def test_a1_fill_sorries_polls_until_the_job_is_over_then_reports_the_check(tmp_path, lsp_with):
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    fake = _Job([_body("running", AWAITING, None), _body("running", AWAITING, _final("running")),
                 _body("done", CONFIRMED, _final("confirmed"), filled=2)])
    lsp_with(fake)
    f = _thy(tmp_path, "T", "lemma a: True sorry\nlemma c: True using a sorry\n")
    out = json.loads(asyncio.run(fill_tools.isabelle_fill_sorries(file_path=f, patience_s=30)))
    print("A1 polled:", fake.polls, out["advice"])
    assert out["continuing"] is False and out["status"] == "done" and fake.polls == 2
    assert out["results"][1]["outcome"] == "proved" and out["results"][1]["confirmed"] is True
    assert "wait" not in _text(out)


def test_a1_fill_sorries_past_its_patience_says_the_awaiting_lines_wait(tmp_path, lsp_with):
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    lsp_with(_Job([_body("running", AWAITING, None)]))
    f = _thy(tmp_path, "T", "lemma a: True sorry\nlemma c: True using a sorry\n")
    out = json.loads(asyncio.run(fill_tools.isabelle_fill_sorries(file_path=f, patience_s=0)))
    assert out["continuing"] is True and out["filled"] == 1
    assert "Line(s) [3] have a proof" in _text(out) and "not proved yet" in _text(out)
    assert "still contain(s) sorry" not in _text(out)


def test_a1_the_docs_name_awaiting_check_and_the_final_check_words():
    from mcp_servers.lsp import fill_tools  # pylint: disable=import-outside-toplevel
    doc = " ".join((fill_tools.isabelle_fill_sorries.__doc__ or "").split())
    for word in ("awaiting_check", "confirmed: true", "confirmed: false",
                 "running|confirmed|dropped|not_confirmed|not_run|not_needed"):
        assert word in doc, word
    status_doc = " ".join((fill_tools.isabelle_fill_status.__doc__ or "").split())
    assert "awaiting_check" in status_doc
    with open(fill_tools.__file__.replace("fill_tools.py", "README.md"), encoding="utf-8") as fh:
        readme = fh.read()
    assert "awaiting_check" in readme

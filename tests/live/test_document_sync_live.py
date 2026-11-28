"""A document load restarts the prover only when it must, live.

- A fresh session's first load starts no prover: the session's own prover is already in the
  state a reset gives (``Session._load_resets``).
- A lemma inserted right after ``begin`` is a body edit: the second load is incremental
  (``Edit_Utils.text_diff_edits`` diffs after the common prefix; the header ends at ``begin``).
- An edit that leaves no whitespace after ``begin`` (a token glued onto it) and an edit inside
  ``begin`` are header changes (``Repl_Session.replace_document``): the second load takes the
  reset path, and its answer is the answer of the same text loaded on a fresh session.

One session at a time, each closed with its lease."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from .support import Api, LiveSession, poly_pids

A = 'lemma a: "True" by simp'
B = 'lemma b: "(1::nat) + 1 = 2" by simp'
ANSWER = ("success", "error", "state", "retry", "used_sorry")


def _header(name: str) -> str:
    return f"theory {name} imports Main begin"


def _types(s: LiveSession) -> List[str]:
    return [e.get("type") for e in s.get("history", {"limit": 10}).json().get("history", [])]


def _answer(r: Any) -> Dict[str, Any]:
    body = r.json()
    return {"status": r.status_code, **{k: body.get(k) for k in ANSWER}}


def test_a_fresh_sessions_first_load_starts_no_prover(api: Api) -> None:
    with api.session(label="live-r6-first") as s:
        before = poly_pids()
        r = s.document(f"{_header('R6L_First')}\n{A}\nend")
        assert r.status_code == 200 and r.json().get("success") is True, r.text
        assert poly_pids() - before == set(), "the first load started a prover"
        assert _types(s) == ["document_load"]


BODY_EDITS = {
    "blank_line_after_begin": ("\n\n{A}\nend", "\n{B}\n\n{A}\nend"),
    "same_line_as_begin": ("\n{A}\nend", " {B}\n{A}\nend"),
    "block_with_its_own_begin": ("\n{A}\nend", "\ncontext begin\n{B}\nend\n{A}\nend"),
}


@pytest.mark.parametrize("case", sorted(BODY_EDITS))
def test_a_lemma_inserted_right_after_begin_is_a_body_edit(api: Api, case: str) -> None:
    old, new = (t.format(A=A, B=B) for t in BODY_EDITS[case])
    header = _header("R6L_Body")
    with api.session(label=f"live-r6-{case}") as s:
        assert s.document(header + old).json().get("success") is True
        before = poly_pids()
        r = s.document(header + new)
        assert r.status_code == 200 and r.json().get("success") is True, r.text
        assert _types(s)[-1] == "document_sync", _types(s)
        assert poly_pids() - before == set(), "the body edit started a prover"


HEADER_EDITS = {
    "token_glued_onto_begin": "x\n{A}\nend",
    "newline_after_begin_removed": "{A}\nend",
    "comment_glued_onto_begin": "(* note *)\n{A}\nend",
    "edit_inside_begin": None,
}


def _new_text(case: str, name: str) -> str:
    if case == "edit_inside_begin":
        return f"theory {name} imports Main beg in\n{A}\nend"
    return _header(name) + str(HEADER_EDITS[case]).format(A=A)


def _fresh_answer(api: Api, text: str, thy_name: str) -> Dict[str, Any]:
    with api.session(label="live-r6-reference") as ref:
        return _answer(ref.document(text, thy_name=thy_name))


@pytest.mark.parametrize("case", sorted(HEADER_EDITS))
def test_an_edit_at_or_inside_begin_is_a_header_change(api: Api, case: str) -> None:
    """``thy_name`` is given, so the load reads no header and reaches the backend's header
    check (a full-file load refuses an unreadable header first, 422 ``header_unreadable``)."""
    name = "R6L_Header"
    new = _new_text(case, name)
    second: Optional[Dict[str, Any]] = None
    with api.session(label=f"live-r6-{case}") as s:
        assert s.document(f"{_header(name)}\n{A}\nend").json().get("success") is True
        second = _answer(s.document(new, thy_name=name))
        assert _types(s)[-1] == "document_load", (_types(s), second)
    assert second == _fresh_answer(api, new, name), second

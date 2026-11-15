"""SRV-13 (decision D6): load_document derives the theory name before any backend call, so
a text with no header, no thy_name and no imports fails without resetting the session."""

from __future__ import annotations

import pytest
from test_document_sync import _DOC_V1, _make_session

from server.app.errors import SessionError


def test_a_nameless_text_fails_without_a_reset_and_keeps_the_document() -> None:
    session = _make_session()
    session.load_document(_DOC_V1)
    resets = session.backend.raw.reset_calls
    with pytest.raises(SessionError, match="could not determine theory name"):
        session.load_document('lemma x: "True" by simp')
    assert session.backend.raw.reset_calls == resets  # reset never ran
    assert session._loaded_text == _DOC_V1  # pylint: disable=protected-access
    assert session.entered_thy  # the previous theory is still entered


def test_the_name_comes_from_thy_name_or_the_header() -> None:
    derive = _make_session()._document_theory_name  # pylint: disable=protected-access
    assert derive("theory A imports Main begin\nend\n", None, None) == "A"
    assert derive("lemma x: True by simp", "B", None) == "B"
    assert derive("lemma x: True by simp", None, ["Main"]) is None  # body mode needs thy_name
    assert derive("lemma x: True by simp", None, None) is None


def test_a_null_timeout_means_the_default_budget_srv22() -> None:
    """SRV-22: report=True with timeout=None used to reset the session and then fail on
    max(0.0, None); now it runs like the default budget, on either path."""
    from test_document_sync import _DOC_V2  # pylint: disable=import-outside-toplevel

    session = _make_session()
    first = session.load_document(_DOC_V1, report=True, timeout=None)  # reset path
    assert first.success is True
    session.load_document(_DOC_V2, report=True, timeout=None)  # sync path
    assert len(session.backend.raw.sync_calls) == 1
    assert session.backend.raw.sync_calls[0][1] > 0  # the default budget, in ms

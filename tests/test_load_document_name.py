"""SRV-13 (decision D6): load_document derives the theory name before the reset, so a text
with no header, no thy_name and no imports fails without resetting the session. The name is
Isabelle's read of the header (the gateway's stateless call, sheet 2.8): a header Isabelle cannot
read answers 422 ``header_unreadable`` with Isabelle's error, nothing ran."""

from __future__ import annotations

import pytest
from tests.test_document_sync import _DOC_V1, _make_session

from server.app.errors import HeaderUnreadable


def test_a_nameless_text_fails_without_a_reset_and_keeps_the_document() -> None:
    session = _make_session()
    session.load_document(_DOC_V1)
    resets = session.backend.raw.reset_calls
    with pytest.raises(HeaderUnreadable, match="Isabelle could not read the theory header") as e:
        session.load_document('lemma x: "True" by simp')
    assert (e.value.status, e.value.state.value, e.value.retry.value) == (
        422, "unchanged", "change_input")
    assert session.backend.raw.reset_calls == resets  # reset never ran
    assert session._loaded_text == _DOC_V1  # pylint: disable=protected-access
    assert session.entered_thy  # the previous theory is still entered


def test_the_name_comes_from_thy_name_or_the_header() -> None:
    session = _make_session()
    derive = session._document_theory_name  # pylint: disable=protected-access
    assert derive("theory A imports Main begin\nend\n", None, None) == "A"
    reads = session.backend.raw.header_reads
    assert derive("lemma x: True by simp", "B", None) == "B"
    assert derive("lemma x: True by simp", None, ["Main"]) is None  # body mode needs thy_name
    assert session.backend.raw.header_reads == reads  # neither reads the header
    with pytest.raises(HeaderUnreadable):
        derive("lemma x: True by simp", None, None)


def test_a_null_timeout_means_the_default_budget_srv22() -> None:
    """SRV-22: report=True with timeout=None used to reset the session and then fail on
    max(0.0, None); now it runs like the default budget, on either path."""
    from tests.test_document_sync import _DOC_V2  # pylint: disable=import-outside-toplevel

    session = _make_session()
    first = session.load_document(_DOC_V1, report=True, timeout=None)  # reset path
    assert first.success is True
    session.load_document(_DOC_V2, report=True, timeout=None)  # sync path
    assert len(session.backend.raw.sync_calls) == 1
    assert session.backend.raw.sync_calls[0][1] > 0  # the default budget, in ms

"""Third fix round, Part B (memory and the safety net; the reviewer's MEM and NET re-audit of the
second fix round, 2026-11-23). Unit-level fakes only: no server, no Isabelle.

B1 (MEM4-1): the release ledger's read is pure. The admission facts' dry run passes hypothetical
readings (the counted sessions' RSS already subtracted); reading the ledger against them used to
rewrite the real ledger, so a ``GET /api/v1/memory`` erased an ended session's credit and a later
build was refused. Every fact of one answer now comes from one ledger value, taken from the real
reading; only a real admission prunes.
"""
from __future__ import annotations

from typing import Any

from tests.test_round2_fixes2_memory import MB, _IdleSession, _create_manager


def _with_ended_and_idle(monkeypatch: Any, idle: bool = True) -> Any:
    """73 % used (10500 of 14336 MB); session X ended with 3000 MB not yet freed; session Y idle,
    unleased, in the pool (the dry run counts it)."""
    reading = {"mb": 10500.0}
    sm = _create_manager(monkeypatch, reading)
    sm.memory.last_snapshot = sm.memory.read()  # the reading at the close
    sm.note_release(_IdleSession(3000, lambda: None))
    if idle:
        y = _IdleSession(3000, lambda: None)
        sm._lru[y.session_id] = y  # pylint: disable=protected-access
    return sm


# ---- B1 (MEM4-1) ------------------------------------------------------------------------------


def test_b1_mem4_1_a_memory_read_keeps_the_ledger_credit_a_build_needs(monkeypatch):
    """The reviewer's test_mem4_1, inverted: a read changes no later decision."""
    sm = _with_ended_and_idle(monkeypatch)
    snap = sm.memory.read()
    before_pending = sm.pending_release_bytes(snap) / MB
    build_before = sm.admits_build(snap)  # 10500 - 3000 + 4096 = 11596 < 12185.6: admitted
    facts = sm.memory_facts(sm.memory.read())  # GET /api/v1/memory, a read
    assert sm.pending_release_bytes(snap) / MB == before_pending == 3000
    assert build_before is True and sm.admits_build(snap) is True
    assert facts["admission"]["build"]["admit"] is True  # one ledger value for the whole answer


def test_b1_mem4_1c_the_mcp_words_agree_with_the_ledger(monkeypatch):
    """The reviewer's test_mem4_1c, inverted: no "would not admit a theory build" beside room."""
    from mcp_servers.common.memory_facts import admission_lines  # noqa: PLC0415
    sm = _with_ended_and_idle(monkeypatch)
    facts = sm.memory_facts(sm.memory.read())
    words = admission_lines({"admission": facts["admission"]})[0]
    assert "would admit a theory build" in words and "would not admit a theory build" not in words, words


def test_b1_b3f_a_ledger_credit_changes_a_sessions_admit_fact(monkeypatch):
    """Mutant B3f (the dry run's admit ignores the ledger): with no idle session to count, HOL
    (2048 MB) is admitted only by the ended session's 3000 MB credit."""
    sm = _with_ended_and_idle(monkeypatch, idle=False)
    facts = sm.memory_facts(sm.memory.read())  # 10500 + 2048 > 12185.6; 7500 + 2048 is not
    assert facts["admission"]["sessions"]["HOL"]["admit"] is True, facts["admission"]


def test_b1_a_real_admission_still_prunes_what_the_reading_shows_freed(monkeypatch):
    """Only the real path prunes: once a real reading shows the 3000 MB freed, the entry goes."""
    reading = {"mb": 10500.0}
    sm = _create_manager(monkeypatch, reading)
    sm.memory.last_snapshot = sm.memory.read()
    sm.note_release(_IdleSession(3000, lambda: None))
    _lock, ledger = sm._ledger()  # pylint: disable=protected-access
    sm.memory_facts(sm.memory.read())  # a read with the credit still pending: kept
    assert len(ledger) == 1
    reading["mb"] = 7500.0  # the real reading shows the close
    sm.require_memory_for_build("bigstep")  # a build's admission: the real path
    assert ledger == [], ledger

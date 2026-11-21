"""A used session that goes to a new lease starts clean (owner, 2026-11-20: A3 (a); verify J-N1).

A released session returns to the pool with its document, ``history``, ``last_report``,
checkpoints and fill job, and a default acquire (``reuse_dirty: true``) handed all of them to
the next client. ``docs/DESIGN_CHOICES.md`` §1.5 records that sharing a dirty session between
clients was abandoned after the proof-leak incident; only the MCPs had kept the rule.

Now, when ``acquire`` gives a used session to a new lease:

- under the manager's lock, the previous holder's records go at once (``clear_records``): the
  history, the last report, the checkpoints, the verified theories, the entered theory, the
  base text of an incremental load, the reason of a fresh start, and the fill job;
- a memory suspension's mark goes, whether the session was used or not (owner, round 2
  fixes 1-ii (a): ``new_lease``);
- the document is reset (a new prover, as every whole-document load does) before the new
  holder's first operation, inside that operation's lock (``first``), unless that operation is a
  whole-document load (``resets``), whose own reset settles the debt (``settled``).

``reuse_dirty`` stays: it chooses only whether a used session may be reused, never whether its
state is shared.
"""

from __future__ import annotations

from typing import Any, Callable

from server.app.services.threaded_backend import T

_OWED = "clean_start_owed"  # instance-dict flag: a reset is owed before the next operation
SUSPENSION_MARK = "memory_suspension"  # the instance-dict key memory_suspension marks with


def used(session: Any) -> bool:
    """The session served a lease before: a command in its history, or any call (audit F13)."""
    return bool(getattr(session, "command_history", None) or vars(session).get("used"))


def clear_records(manager: Any, session: Any) -> None:
    """At acquire, under the manager's lock: the previous holder's records go, and a reset of
    the document is owed (``first``)."""
    forget = getattr(manager, "forget_job", None)
    if forget is not None:
        forget(session.session_id)
    session.command_history.clear()
    session.checkpoints.clear()
    session.verified_theories.clear()
    session.last_chunk_report = None
    session.entered_thy = ""
    session._loaded_text = None  # pylint: disable=protected-access  # the next load resets
    session.fresh_reason = None
    vars(session)[_OWED] = True


def new_lease(manager: Any, session: Any) -> None:
    """At acquire, under the manager's lock, for the session's new lease: a memory suspension's
    mark goes (owner, round 2 fixes 1-ii (a)): the next holder starts unmarked, as a new
    session does; a used session's records go too (``clear_records``)."""
    vars(session).pop(SUSPENSION_MARK, None)
    if used(session):  # the previous holder's state never reaches this one (A3)
        clear_records(manager, session)


def owed(session: Any) -> bool:
    return bool(vars(session).get(_OWED))


def settled(session: Any) -> None:
    """A reset of the document ran: nothing is owed (the load's reset, the strict and the
    kept-run resets call this after their bookkeeping)."""
    vars(session).pop(_OWED, None)


def first(session: Any, fn: Callable[[], T], resets: bool) -> Callable[[], T]:
    """``fn``, preceded by the owed reset unless ``fn`` is a whole-document load (``resets``).
    A reset whose wait expired before it ran leaves the debt (its 504 says nothing changed); a
    reset that failed poisons the session, which is then discarded (``strict_steps``)."""
    if resets or not owed(session):
        return fn

    def run() -> T:
        if owed(session):
            from server.app.services import strict_steps  # pylint: disable=import-outside-toplevel
            strict_steps.reset_document(session, "the new lease's reset", unrun_safe=True)
        return fn()

    return run

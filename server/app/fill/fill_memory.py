"""A fill operation's memory error (fourth fix round B1: FILL5-3, MCP5-4; part of NET3-7, for the
fill job's loads and its dying provers).

Every operation of a fill job that loads or runs on its prover (a sledgehammer step, the try0 and
nitpick probe, the split pass's reload, the final load and the read of its record: fifth fix round
C4, FILLEND6-4) and the fill POST's load read a memory error as the execution routes do
(``routes/execution.py``, ``_died_of_memory``; round 2 fixes F2):

- a prover that died after Poly/ML's own out-of-store line, or was killed by signal 9 (Isabelle's
  return code 137), died of memory: the hooks read its records from the operation's start on, in
  the operation's thread, *before* they discard the session (``prover_records``;
  ``Watch.discard_dead``), so the discard's 404 ``fill_job`` record already names it
  (``stopped_by: memory_error`` and the job's ``error``); a hook that answered ``prover_died``
  without that discard is read after it (``Watch.after``); a prover that died of something else
  is told with Isabelle's return code (``text``);
- a failed load whose prover printed Poly/ML's line since it began (``memory_error.load_undone``,
  with the load's ``since``) resets the document, as before; a reload reads it before its strict
  check (FILLEND6-3);
- a sledgehammer step or the try0 and nitpick probe whose prover lives but printed Poly/ML's
  line since the operation began (``Watch.op(..., living=True)``, read in the operation's
  thread): that row's memory error (``cut_by: memory_error``); the job goes on. A record that
  could not be read is said so in the row (``Watch.unread``).

Known limit: a parallel job's helpers' loads (``fill_stages.acquire_siblings``) read no memory
error.

A memory error is the operation's own (the memory round, sub-decision ①): it stops nothing else.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

from server.app.memory import prover_records
from server.app.automation.sledgehammer_results import SH_ERROR
from server.app.fill.fill_ends import CheckCause, StoppedBy, mark_stopped
from server.app.errors import ERROR_KIND_PROVER_DIED


def job_died_of_memory(job: Any, session_id: Any, line: str, killed: bool = False) -> None:
    """A fill job's prover (``session_id``: the job's own or a helper's) died of memory: the job
    stops with ``stopped_by: memory_error``, its ``error`` names the line, and when the prover was
    the job's own, its final check's cause is ``memory_error``, whoever stopped the job first."""
    mark_stopped(job, StoppedBy.MEMORY_ERROR)
    head = str(line).splitlines()[0][:300] if str(line) else ""
    job.error = job.error or (f"the job's prover died: {head}" if killed
                              else f"the job's prover ran out of memory and died ({head})")
    if str(session_id) == str(job.session_id):  # its own
        job.own_memory_error = head or "out of store"


class Watch:
    """One fill operation's memory error. Handed to ``run_with_memory_hooks`` as its manager: every
    other use of the manager is the manager's own (``__getattr__``)."""

    def __init__(self, manager: Any, job: Any, session: Any, what: str) -> None:
        self._manager, self._job, self._session, self.what = manager, job, session, what
        self.since: Optional[float] = None
        self.line: Optional[str] = None
        self.died = False
        self.killed = False  # it died by signal 9 (no out-of-store line)
        self.death: Optional[prover_records.ProverDeath] = None
        self.living: Optional[str] = None  # Poly/ML's line while the prover lives (op(living))
        self.unread = False  # Poly/ML's record could not be read
        self._read = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._manager, name)

    # --- in the operation's thread -------------------------------------------------------------
    def begin(self) -> None:
        """The operation starts: Poly/ML's lines count from here."""
        self.since = time.time()

    def op(self, hooked: Callable[[], Any], living: bool = False) -> Callable[[], Any]:
        """The operation's function: ``hooked`` (a call under ``run_with_memory_hooks`` with this
        watch as its manager) between ``begin`` and ``after``; with ``living``, Poly/ML's line
        of a prover that lives is read too (``living``, ``unread``)."""
        def run() -> Any:
            self.begin()
            out = hooked()
            self.after(out)
            if living and not self.died:
                self.read_living()
            return out
        return run

    def read_living(self) -> None:
        """Poly/ML's out-of-store line since the operation began, its prover alive."""
        got = prover_records.read_store(self._session, self.since)
        self.living, self.unread = got.line, not got.readable

    def discard_dead(self, session_id: Any, reason: str = ERROR_KIND_PROVER_DIED, **kw: Any) -> Any:
        """The hooks found the prover dead: read its out-of-store line first, then discard."""
        if reason == ERROR_KIND_PROVER_DIED:
            self._died_line()
        return self._manager.discard_dead(session_id, reason, **kw)

    def after(self, out: Any) -> None:
        """The hooks answered: a dead prover's line, if the discard did not read it."""
        if isinstance(out, tuple) and len(out) == 2 and out[1] == ERROR_KIND_PROVER_DIED:
            self._died_line()

    def noted(self, line: Any, died: bool = False, killed: bool = False) -> None:
        """A memory error of this operation: its line, and whether the prover died of it (by
        signal 9: ``killed``)."""
        if self.line is None:
            self.line = str(line)
        self.died = self.died or died
        self.killed = self.killed or killed
        if died and self._job is not None:  # it stops the job: the record says so (C1)
            job_died_of_memory(self._job, getattr(self._session, "session_id", ""), str(line),
                               killed)

    def _died_line(self) -> None:
        if self._read:
            return
        self._read = True
        death = prover_records.death_of(self._session) or prover_records.remember(
            self._session, prover_records.read_death(self._session, self.since))
        self.death = death
        line = death.memory_cause()
        if line is not None:
            self.noted(line, died=True, killed=death.killed)


def living_step(step: Any, watch: Watch) -> None:
    """A step whose prover printed Poly/ML's line and lives: the row's memory error (its
    ``outcome`` error, ``cut_by: memory_error``); a record that could not be read is said so."""
    if watch.living is not None:
        step.outcome = SH_ERROR
        step.reason = (f"the step ran out of memory (Poly/ML: {watch.living.splitlines()[0][:300]}); "
                       "only this step was affected")
        step.cut_by = CheckCause.MEMORY_ERROR
    elif watch.unread:
        step.reason = (f"{step.reason}; " if step.reason else "") + prover_records.UNREAD_STORE


def text(watch: Optional[Watch], override: str, what: str = "the load") -> str:
    """Why a fill load (``what``: or the read of its record after it) lost its session: its
    memory error when the prover died of one, else how the prover ended."""
    if watch is not None and watch.line is not None and watch.died:
        head = watch.line.splitlines()[0][:300]
        if watch.killed:
            return f"{what} lost its prover: {head}; the session was discarded"
        return f"{what} ran out of memory and its prover died ({head}); the session was discarded"
    how = watch.death.how() if watch is not None and watch.death is not None else None
    return f"{what} lost the session ({override}; {how})" if how else f"{what} lost the session ({override})"

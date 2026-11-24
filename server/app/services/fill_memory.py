"""A fill operation's memory error (fourth fix round B1: FILL5-3, MCP5-4; part of NET3-7, for the
fill job's loads and its dying provers).

Every operation of a fill job that loads or runs on its prover (a sledgehammer step, the try0 and
nitpick probe, the split pass's reload, the final load and the read of its record: fifth fix round
C4, FILLEND6-4) and the fill POST's load read a memory error as the execution routes do
(``routes/execution.py``, ``_died_of_memory``; round 2 fixes F2):

- a prover that died after Poly/ML's own out-of-store line ran out of memory: the line is read
  from the operation's start on, in the operation's thread, *before* the hooks discard the
  session (``Watch.discard_dead``), so the discard's 404 ``fill_job`` record already names it
  (``stopped_by: memory_error`` and the job's ``error``); a hook that answered ``prover_died``
  without that discard is read after it (``Watch.after``);
- a load whose own error says so (``memory_suspension.load_undone``, with the load's ``since``)
  resets the document, as before; a reload reads it before its strict check (FILLEND6-3).

Known limits (FILLEND6-6; the general case of NET3-7 is recorded in PENDING): the fill POST whose
load raises on a dead prover answers the plain 404 (no memory word); a step or probe whose prover
lives reads only its own answer's text, not Poly/ML's line; a parallel job's helpers' loads
(``fill_stages.acquire_siblings``) read no memory error.

Once the operation's thread has ended, a memory error runs the server-wide part
(``memory_suspension.on_memory_error``: at the critical tier only, with memory management on),
from a done-callback of the operation's future, so it runs whether or not the job's task is still
there to see it (a discard cancels that task). The job's own code awaits it (``settled``) where
it goes on.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Optional, Set

from server.app.services import memory_suspension
from server.app.services.fill_ends import StoppedBy, mark_stopped
from server.app.services.success_checker import ERROR_KIND_PROVER_DIED

_TASKS: Set["asyncio.Task[Any]"] = set()  # the server-wide parts in flight (kept referenced)


class Watch:
    """One fill operation's memory error. Handed to ``run_with_memory_hooks`` as its manager: every
    other use of the manager is the manager's own (``__getattr__``)."""

    def __init__(self, manager: Any, job: Any, session: Any, what: str) -> None:
        self._manager, self._job, self._session, self.what = manager, job, session, what
        self.since: Optional[float] = None
        self.line: Optional[str] = None
        self.died = False
        self._read = False
        self.task: Optional["asyncio.Task[Any]"] = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._manager, name)

    # --- in the operation's thread -------------------------------------------------------------
    def begin(self) -> None:
        """The operation starts: Poly/ML's lines count from here."""
        self.since = time.time()

    def op(self, hooked: Callable[[], Any]) -> Callable[[], Any]:
        """The operation's function: ``hooked`` (a call under ``run_with_memory_hooks`` with this
        watch as its manager) between ``begin`` and ``after``."""
        def run() -> Any:
            self.begin()
            out = hooked()
            self.after(out)
            return out
        return run

    def discard_dead(self, session_id: Any, reason: str = ERROR_KIND_PROVER_DIED, **kw: Any) -> Any:
        """The hooks found the prover dead: read its out-of-store line first, then discard."""
        if reason == ERROR_KIND_PROVER_DIED:
            self._died_line()
        return self._manager.discard_dead(session_id, reason, **kw)

    def after(self, out: Any) -> None:
        """The hooks answered: a dead prover's line, if the discard did not read it."""
        if isinstance(out, tuple) and len(out) == 2 and out[1] == ERROR_KIND_PROVER_DIED:
            self._died_line()

    def noted(self, line: Any, died: bool = False) -> None:
        """A memory error of this operation: its line, and whether the prover died of it."""
        if self.line is None:
            self.line = str(line)
        self.died = self.died or died
        job = self._job
        if died and job is not None:  # it stops the job: the record says so (C1)
            mark_stopped(job, StoppedBy.MEMORY_ERROR)
            head = str(line).splitlines()[0][:300] if str(line) else ""
            job.error = job.error or f"the job's prover ran out of memory and died ({head})"
            if str(getattr(self._session, "session_id", "")) == str(job.session_id):  # its own
                job.own_memory_error = head or "out of store"  # final_check.cause: memory_error, whoever stopped
                #                              the job first (fifth fix round C2, owner Q5)

    def _died_line(self) -> None:
        if self._read:
            return
        self._read = True
        line = memory_suspension.store_line(self._session, self.since)
        if line is not None:
            self.noted(line, died=True)

    # --- on the event loop ---------------------------------------------------------------------
    def attach(self, fut: "asyncio.Future[Any]") -> None:
        """Run the server-wide part once the operation's thread has ended (a done-callback)."""
        fut.add_done_callback(self._done)

    def _done(self, _fut: Any) -> None:
        if self.line is None or self.task is not None:
            return
        cause = f"{self.what} ran out of memory ({memory_suspension.matched(self.line)})"
        self.task = asyncio.get_running_loop().create_task(
            memory_suspension.on_memory_error(self._manager, cause))
        _TASKS.add(self.task)
        self.task.add_done_callback(_TASKS.discard)

    async def settled(self) -> None:
        """Wait for the server-wide part, if a memory error started one."""
        if self.task is not None:
            await asyncio.shield(self.task)


def text(watch: Optional[Watch], override: str, what: str = "the load") -> str:
    """Why a fill load (``what``: or the final check's checks after it) lost its session: its
    memory error when the prover died of one."""
    if watch is not None and watch.line is not None and watch.died:
        return (f"{what} ran out of memory and its prover died ({watch.line.splitlines()[0][:300]}); "
                "the session was discarded")
    return f"{what} lost the session ({override})"

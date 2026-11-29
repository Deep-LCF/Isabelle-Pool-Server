"""A fill operation's memory error.

Every operation of a fill job (a sledgehammer step, the try0 and nitpick probe, the split pass's
reload, the final load and the read of its record, a helper's load) runs its backend call under
the memory hooks (``memory.memory_hooks``): a prover found dead there is judged once, its session
discarded, and the judged answer raised (``errors.PROVER_ENDED``). The discard marks the job's
end from the verdict where it reads the job's record (``sessions.reap.ended_job``, then
``job_died_of_memory``: ``stopped_by: memory_error`` for a memory death or a gateway that ran
out of memory), so the 404 ``fill_job`` record of the job's own session names it. A helper's
death in a step stops the job, marked by the step that met it (``met_end``); a helper that dies
in its own load is dropped, and the job goes on.

What stays here is the living memory error: a step or the probe whose prover lives but printed
Poly/ML's out-of-store line since the operation began (``Watch.op(..., living=True)``, read in
the operation's thread): that row's memory error (``cut_by: memory_error``); the job goes on. A
record that could not be read is said so in the row (``Watch.unread``).

A memory error is the operation's own: it stops nothing else.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional, Union

from server.app.automation.sledgehammer_results import SH_ERROR
from server.app.errors import ProverDiedOfMemory, ProverEnded
from server.app.fill.fill_ends import CheckCause, StoppedBy, mark_stopped
from server.app.memory import prover_records
from server.app.memory.prover_judge import Verdict


def job_died_of_memory(job: Any, session_id: Any, verdict: Verdict) -> None:
    """A fill job's prover (``session_id``: the job's own or a helper's) died of memory, or its
    gateway ran out of memory (``verdict``, the judge's): the job stops with ``stopped_by:
    memory_error``; a prover's death names its line in ``error`` and, when the prover was the
    job's own, makes its final check's cause ``memory_error``, whoever stopped the job first."""
    mark_stopped(job, StoppedBy.MEMORY_ERROR)
    if verdict.memory_scope == "gateway":
        job.memory_scope = "gateway"
        return
    head = str(verdict.cause).splitlines()[0][:300] if verdict.cause else ""
    job.error = job.error or (
        f"the job's prover died: {head}"
        if verdict.killed
        else f"the job's prover ran out of memory and died ({head})"
    )
    job.memory_scope = job.memory_scope or verdict.memory_scope
    if str(session_id) == str(job.session_id):  # its own
        job.own_memory_error = head or "out of store"


class Watch:
    """One fill operation's living memory error (module docstring)."""

    def __init__(self, session: Any) -> None:
        self._session = session
        self.since: Optional[float] = None
        self.living: Optional[str] = None  # Poly/ML's line while the prover lives (op(living))
        self.unread = False  # Poly/ML's record could not be read

    def op(self, call: Callable[[], Any], living: bool = False) -> Callable[[], Any]:
        """The operation's function: ``call``, with Poly/ML's lines counted from its start; with
        ``living``, the line of a prover that lives is read after it (``living``, ``unread``)."""

        def run() -> Any:
            self.since = time.time()
            out = call()
            if living:
                self.read_living()
            return out

        return run

    def read_living(self) -> None:
        """Poly/ML's out-of-store line since the operation began, its prover alive."""
        got = prover_records.read_store(self._session, self.since)
        self.living, self.unread = got.line, not got.readable


def living_step(step: Any, watch: Watch) -> None:
    """A step whose prover printed Poly/ML's line and lives: the row's memory error (its
    ``outcome`` error, ``cut_by: memory_error``); a record that could not be read is said so."""
    if watch.living is not None:
        step.outcome = SH_ERROR
        step.reason = (
            f"the step ran out of memory (Poly/ML: {watch.living.splitlines()[0][:300]}); "
            "only this step was affected"
        )
        step.cut_by = CheckCause.MEMORY_ERROR
    elif watch.unread:
        step.reason = (f"{step.reason}; " if step.reason else "") + prover_records.UNREAD_STORE


def ended_text(exc: Union[ProverEnded, ProverDiedOfMemory], what: str = "the load") -> str:
    """Why a fill operation (``what``) lost its session to its prover's end: the judge's words."""
    return f"{what} lost the session: {exc.verdict.why if exc.verdict is not None else exc}"


def met_end(job: Any, session: Any, exc: Union[ProverEnded, ProverDiedOfMemory]) -> bool:
    """A fill operation met its prover's end (the hooks' judged answer, ``exc``): a memory end
    stops the job ``memory_error`` (``job_died_of_memory``, for the job's own session and a
    helper alike). True for a memory end."""
    memory = exc.verdict is not None and exc.verdict.stopped_by == StoppedBy.MEMORY_ERROR.value
    if memory:
        job_died_of_memory(job, session.session_id, exc.verdict)
    return memory

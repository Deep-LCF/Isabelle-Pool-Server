"""The session class the manager creates: a small-step session (``smallstep.session``) with its
memory facts (``memory.session_memory``) and the fill job's backend calls
(``fill.fill_queries.FillQueries``, a component)."""

from __future__ import annotations

from typing import Any, Optional

from server.app.core import process_tree
from server.app.core.logging import get_logger
from server.app.core.procfs import proc_matches
from server.app.fill.fill_queries import FillQueries
from server.app.memory import oom_ranking
from server.app.memory.session_memory import ProverMemory
from server.app.smallstep.session import _Isabelle_Session

logger = get_logger(__name__)


class MemoryAwareSession(_Isabelle_Session):
    """The session class the manager creates: a plain session + memory facts + the fill job's
    backend calls (``fill_queries``)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.prover = ProverMemory(self)  # its prover's pid, heap, RSS and end state
        self.fill_queries = FillQueries(self)
        self.close_failure: Optional[str] = None  # the backend's close could not stop its prover

    def _reset_bookkeeping(self) -> None:
        """After a backend reset the session has a new prover: its memory facts start again."""
        super()._reset_bookkeeping()
        self.prover.forget()

    def in_use_changed(self) -> None:
        """An operation started or ended: the prover's OOM class follows (leased with an
        operation 300, leased and idle 500; ``oom_ranking``)."""
        oom_ranking.rank_session(self)

    def close(self) -> None:
        """Close the backend (the JVM stops the prover); then, when the ML pid
        is known and THAT process still runs (the JVM-side stop failed or timed
        out), end its process tree from here: the whole ``bash -> poly`` group
        that ``bash_process`` started, SIGTERM then SIGKILL."""
        pid, starttime = self.prover.ml_pid, self.prover.ml_starttime
        try:
            super().close()
        finally:
            # the JVM's stop failed or timed out: the relief closes no second session
            self.close_failure = getattr(self.backend, "close_failure", None)
            # running(): a zombie (ended, not yet collected by its parent) is
            # still listed in the process table but is not a prover left running.
            # Only with a known start time: a bare pid may have been reused by an
            # unrelated process since the prover ended.
            if (
                pid is not None
                and starttime is not None
                and proc_matches(pid, starttime)
                and process_tree.running(pid)
            ):
                ended = process_tree.kill_trees([process_tree.tree_root(pid)])
                logger.error(
                    "prover pid=%s still ran after the backend closed; ended %d process(es)",
                    pid,
                    len(ended),
                )

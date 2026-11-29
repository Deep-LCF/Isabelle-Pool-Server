"""The fill job's backend calls on a session (the sledgehammer step, the probe, the check of a
found proof, Isabelle's record of the theory's facts): a component of the session class the pool
creates (``sessions/session_class.MemoryAwareSession.fill_queries``)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Dict, Optional

from server.app.core import budgets
from server.app.core.config import Timeouts
from server.app.core.logging import get_logger
from server.app.gateway import backend_waits

if TYPE_CHECKING:
    from server.app.smallstep.session import _Isabelle_Session

logger = get_logger(__name__)


class FillQueries:
    """The backend calls of the server-side ``fill_sorries`` job on one session: sledgehammer
    hosted on the command with a chunk-report INDEX — the command before a ``sorry`` — with
    ``max_proofs`` and an optional prover list, the probe, the check of a found proof and the
    theory's fact records. Each call is the session's ``backend_call`` (the same busy/activity
    accounting and worker timeout as ``sledgehammer_at``)."""

    def __init__(self, session: "_Isabelle_Session") -> None:
        self.session = session

    def sledgehammer_at_command(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        index: int,
        subgoal: int = 1,
        timeout_s: int = 30,
        max_proofs: int = 1,
        provers: str = "",
        http_timeout: Optional[float] = None,
        isar: bool = False,
    ) -> Dict[str, Any]:
        """``{found, subgoals, results}`` or ``{found: False, subgoals, error}``
        from the backend (JSON parsed); ``subgoals`` is the number of goals the
        ``sorry`` at that position would close (-1 when the op never ran).
        ``isar``: ask for a structured Isar proof (``isar_proofs = true``). Every fact that
        rests on sorry is left out of sledgehammer's facts (``del:``)."""
        logger.info(
            "running sledgehammer_at_command index=%s subgoal=%s timeout_s=%s max_proofs=%s "
            "isar=%s",
            index,
            subgoal,
            timeout_s,
            max_proofs,
            isar,
        )
        raw = self.session.backend.raw
        call = raw.sledgehammer_at_command_isar if isar else raw.sledgehammer_at_command
        result = self.session.backend_call(
            lambda: call(
                int(index),
                int(subgoal),
                int(timeout_s),
                int(max_proofs),
                str(provers or ""),
            ),
            timeout=http_timeout or budgets.http_wait_at_s(timeout_s),
        )
        try:
            parsed = json.loads(result) if result else None
        except (ValueError, TypeError):
            parsed = None
        if not isinstance(parsed, dict):
            return {
                "found": False,
                "subgoals": -1,
                "error": "unparseable backend reply",
            }
        parsed.setdefault("subgoals", -1)
        return parsed

    def fill_probe_at_command(
        self,
        index: int,
        subgoal: int = 1,
        try0_s: int = 5,
        nitpick_s: int = 0,
        http_timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """The fill job's probe before the hammer: ``{ok, subgoals,
        goal, shape, split, try0, nitpick}`` -- try0's closing command if one of
        the cheap methods proves the goal, the goal's top connective and how
        many leaves `intro conjI impI allI ballI iffI` would make of it, and
        nitpick's verdict when try0 failed and ``nitpick_s`` > 0."""
        logger.info(
            "running fill_probe_at_command index=%s subgoal=%s try0_s=%s nitpick_s=%s",
            index,
            subgoal,
            try0_s,
            nitpick_s,
        )
        result = self.session.backend_call(
            lambda: self.session.backend.raw.fill_probe_at_command(
                int(index), int(subgoal), int(try0_s), int(nitpick_s)
            ),
            timeout=http_timeout or budgets.fill_probe_wait_s(try0_s, nitpick_s),
        )
        try:
            parsed = json.loads(result) if result else None
        except (ValueError, TypeError):
            parsed = None
        if not isinstance(parsed, dict):
            return {"ok": False, "subgoals": -1, "error": "unparseable backend reply"}
        parsed.setdefault("subgoals", -1)
        return parsed

    def fill_check_at_command(
        self, index: int, text: str, check_s: int = 10, http_timeout: Optional[float] = None
    ) -> Dict[str, Any]:
        """The fill job's check of a proof it found: ``text`` replayed at the state of the command
        with report index ``index`` (the target's host), on a goal of its own, and Isabelle's
        oracles of the theorem it closes read. ``{checked, skip_proof, oracles, rests_on, error}``
        (Scala ``Document_Utils.fill_check_at_command_json``; an unparseable reply is ``checked``
        false with ``error``). Runs in the caller's operation, after the step that found the
        proof."""
        logger.info("running fill_check_at_command index=%s check_s=%s", index, check_s)
        result = self.session.backend_call(
            lambda: self.session.backend.raw.fill_check_at_command(
                int(index), str(text), int(check_s)
            ),
            timeout=http_timeout or backend_waits.fill_check_wait_s(check_s),
        )
        try:
            parsed = json.loads(result) if result else None
        except (ValueError, TypeError):
            parsed = None
        if not isinstance(parsed, dict):
            return {
                "checked": False,
                "skip_proof": False,
                "oracles": [],
                "rests_on": [],
                "error": "unparseable backend reply",
            }
        return parsed

    def fact_records(self, budget_s: float, http_timeout: Optional[float] = None) -> Dict[str, Any]:
        """Isabelle's record of every fact the theory stores (the fill job's final check), read
        on the document's last command before the theory's ``end``: ``{ok: True,
        facts: [{fact, name, line, command, kind, oracles, rests_on, error}], statements: [{line,
        command, kind}]}`` or ``{ok: False, error}`` (Scala ``Document_Utils.fact_records_json``).
        Runs in the caller's operation; the JVM bounds the query by ``budget_s``."""
        logger.info("running fact_records budget_s=%s", budget_s)
        result = self.session.backend_call(
            lambda: self.session.backend.raw.fact_records(int(budget_s * 1000)),
            timeout=http_timeout or budget_s + Timeouts.BACKEND_GRACE_S,
        )
        try:
            parsed = json.loads(result) if result else None
        except (ValueError, TypeError):
            parsed = None
        if not isinstance(parsed, dict):
            return {"ok": False, "error": "unparseable backend reply"}
        return parsed

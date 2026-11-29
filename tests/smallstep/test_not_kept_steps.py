"""Round 3 W-round review IR-60 (REVIEW_IMPL_ROUND3_ROUND3.md): W5 (IR-45) read the door
"step" for every failed permissive step. A step the backend did not keep (a timeout rolled it
back, or nothing was inserted after `end`) then read the PREVIOUS step's commands, since after
a rollback `last_insertion_offset` is the previous step's start, and answered that step's
`used_sorry`. The backend now says whether the step's text is in the node (`in_node`), and
the walk reads the step's text only then. Through the real route over a stubbed backend.
"""

from __future__ import annotations

from typing import Any, List

import pytest

from server.app.core.config import Server
from server.app.smallstep.internal_models import SmallStepExecuteResult
from tests.memory.test_memory_api import LEASE, SID, _Manager, _session, api  # noqa: F401

PREVIOUS_SORRY = "sorry\t1"  # what the door "step" reads after a rollback: the previous step


@pytest.fixture(autouse=True)
def permissive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", True)


def _stub(s: Any) -> List[str]:
    doors: List[str] = []

    def strict_after(strict: bool, door: str, token: str, budget_ms: int) -> str:
        doors.append(door)
        return PREVIOUS_SORRY if door == "step" else ""

    s.backend.raw.strict_before = lambda text, strict, token, budget_ms: "fact\tT.old"
    s.backend.raw.strict_after = strict_after
    return doors


def _failed(in_node: bool) -> SmallStepExecuteResult:
    return SmallStepExecuteResult(
        success=False,
        output="",
        subgoals=[],
        execution_time=0.1,
        in_node=in_node,
        error="Command timed out after 2000 ms (still running) — rolled back, the document "
        "is unchanged; retry with a larger timeout",
    )


def test_a_step_the_backend_did_not_keep_has_no_flags(api: Any) -> None:  # noqa: F811
    s = _session()
    s.canned_step = _failed(in_node=False)
    doors = _stub(s)
    body = (
        api(_Manager(s))
        .post(
            f"/api/v1/sessions/{SID}/commands",
            headers=LEASE,
            json={"command": 'lemma b: "True" by (sleep 8)'},
        )
        .json()
    )
    assert doors == [""], doors  # the step's text is not in the node: nothing of it to read
    assert body["success"] is False and body["used_sorry"] is False, body


def test_a_failed_step_the_backend_kept_reads_its_own_text(api: Any) -> None:  # noqa: F811
    s = _session()
    s.canned_step = _failed(in_node=True)
    doors = _stub(s)
    body = (
        api(_Manager(s))
        .post(
            f"/api/v1/sessions/{SID}/commands",
            headers=LEASE,
            json={"command": 'lemma b: "True" sorry'},
        )
        .json()
    )
    assert doors == ["step"] and body["used_sorry"] is True, body  # IR-45 still holds

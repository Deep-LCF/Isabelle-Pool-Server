"""REPL-25 (decision D9, D9-empty, I-4 (d)): a step's verdict comes from the severity of its
own commands' messages and their PIDE status, not from text heuristics."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from server.app.api.v1.schemas.execution_models import CommandRequest
from server.app.smallstep.success_checker import (
    get_error_message,
    get_warning_message,
    is_syntax_successful,
    result_messages,
)


def _result(messages, statuses=("ok",)):
    return SimpleNamespace(messages_json=lambda: json.dumps(list(messages)),
                           statuses_json=lambda: json.dumps(list(statuses)))


def test_a_warning_only_step_succeeds() -> None:
    r = _result([{"sev": "warning", "text": "Ignoring duplicate rewrite rule: ..."}])
    assert is_syntax_successful(r) and get_error_message(r) == ""
    assert get_warning_message(r).startswith("Ignoring duplicate")


def test_a_warning_then_an_error_fails() -> None:
    r = _result([{"sev": "warning", "text": "w"}, {"sev": "error", "text": "Failed to finish proof"}],
                statuses=("failed",))
    assert not is_syntax_successful(r) and get_error_message(r) == "Failed to finish proof"


def test_a_failed_command_without_an_error_message_fails() -> None:
    r = _result([], statuses=("ok", "failed"))
    assert not is_syntax_successful(r)
    assert "PIDE status failed" in get_error_message(r)


def test_a_warning_text_that_looks_like_an_error_is_still_a_warning() -> None:
    """The old text heuristic is off the verdict path: severity alone decides."""
    r = _result([{"sev": "warning", "text": "*** Introduced fixed type variable(s): 'a"}])
    assert is_syntax_successful(r)


def test_no_result_has_no_messages_and_is_no_success() -> None:
    assert result_messages(None) == [] and not is_syntax_successful(None)


def test_a_blank_command_is_a_422() -> None:
    for blank in ("", "   ", "\n\t"):
        with pytest.raises(ValidationError, match="blank"):
            CommandRequest(command=blank)

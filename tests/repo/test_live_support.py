"""The live layer's own harness (``tests/live/support.py``): a session's close is waited out, a
close that fails fails the test, and the test's own error stays the one reported."""

from __future__ import annotations

from typing import Any, Dict

import pytest

from tests.memory.test_memory_api import api  # noqa: F401  pylint: disable=unused-import

# The full-operation audit's merge gate (REVIEW_FULL_OPERATION.md §3), host side: one section
# per finding, each failing before its fix. Live counterparts:
# tests/live/test_full_operation_live.py. The evaluation side (F6, and G5's tests of F6 and F7) is
# in the evaluation repository.

# ----- F10: the live layer's closing fails its test (TEST_PLAN A1) ------------------------------


def _closing(statuses: list, monkeypatch: Any) -> Any:
    """A LiveSession whose DELETE answers ``statuses`` in turn (the last one repeats)."""
    import httpx  # pylint: disable=import-outside-toplevel

    from tests.live import support  # pylint: disable=import-outside-toplevel

    calls: list = []

    def answer(request: Any) -> Any:
        calls.append(request.method)
        status = statuses[min(len(calls), len(statuses)) - 1]
        headers = {"Retry-After": "1"} if status == 409 else {}
        return httpx.Response(status, headers=headers, json={"error": "e", "state": "unchanged"})

    monkeypatch.setattr(support.time, "sleep", lambda s: None)
    api = support.Api("http://live.test")
    api.http = httpx.Client(base_url="http://live.test", transport=httpx.MockTransport(answer))
    return support.LiveSession(api, "sid-1", "lease-1"), calls, support


def test_f10_a_busy_close_is_waited_out(monkeypatch) -> None:
    s, calls, _ = _closing([409, 200], monkeypatch)
    with s:
        pass
    assert calls == ["DELETE", "DELETE"]


@pytest.mark.parametrize("statuses", [[500], [403], [409]])
def test_f10_a_close_that_fails_fails_the_test(monkeypatch, statuses: list) -> None:
    s, _calls, support = _closing(statuses, monkeypatch)
    monkeypatch.setattr(
        support, "CLOSE_RETRY_S", 0.5
    )  # a 409 for ever: shorter than its Retry-After
    with pytest.raises(AssertionError, match="close of session sid-1 answered"):
        with s:
            pass


def test_f10_a_session_already_gone_closes_quietly(monkeypatch) -> None:
    s, calls, _ = _closing([404], monkeypatch)
    with s:
        pass
    assert calls == ["DELETE"]


def test_f10_the_test_s_own_error_stays_the_reported_one(monkeypatch, capsys) -> None:
    s, _calls, _ = _closing([500], monkeypatch)
    with pytest.raises(KeyError):
        with s:
            raise KeyError("the test's own failure")
    assert "close of session sid-1 answered 500" in capsys.readouterr().out

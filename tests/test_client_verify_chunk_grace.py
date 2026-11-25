"""CLI-2 / REPL-11: the client's verify_chunk wait covers the server's worst case past the
request budget. The client imports nothing from the server; this test does, to add up."""

from client.execution import VERIFY_CHUNK_GRACE_S
from server.app.core.config import Repl, Timeouts

HOOKS_S = 5 + 15  # the death check's session_phase, the memory probe (plan S7 item 9)


def test_the_client_grace_covers_the_servers_worst_case() -> None:
    worst = 2 * Repl.SUBGOALS_TIMEOUT_S + Timeouts.BACKEND_GRACE_S + HOOKS_S
    assert VERIFY_CHUNK_GRACE_S >= worst + 10, (VERIFY_CHUNK_GRACE_S, worst)



def test_the_client_waits_are_the_servers_own(monkeypatch) -> None:  # caller-reporting G46
    from client import execution as ce
    from server.app.services import sledgehammer_budget as sb
    from server.app.services.backend_waits import report_call_wait_s
    assert ce.SERVER_CALL_MARGIN_S >= report_call_wait_s(0.0)  # one call's margin past the budget
    assert ce.server_wait_s(60) >= 2 * report_call_wait_s(60) + HOOKS_S
    assert (ce.SLEDGEHAMMER_GRACE_MIN_S, ce.SLEDGEHAMMER_MARGIN_S) == (sb.GRACE_MIN_S, sb.PY_MARGIN_AT_S)
    for t in (30, 120, 300):
        assert ce.sledgehammer_wait_s(t) >= 2 * sb.http_wait_at_s(t) + HOOKS_S

"""CLI-2 / REPL-11: the client's verify_chunk wait covers the server's worst case past the
request budget. The client imports nothing from the server; this test does, to add up."""

from client.execution import VERIFY_CHUNK_GRACE_S
from server.app.core.config import Repl, Timeouts

HOOKS_S = 5 + 15  # the death check's session_phase, the memory probe (plan S7 item 9)


def test_the_client_grace_covers_the_servers_worst_case() -> None:
    worst = 2 * Repl.SUBGOALS_TIMEOUT_S + Timeouts.BACKEND_GRACE_S + HOOKS_S
    assert VERIFY_CHUNK_GRACE_S >= worst + 10, (VERIFY_CHUNK_GRACE_S, worst)

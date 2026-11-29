"""REPL-34 (round 3, U2; IR-4, IR-16), live: no variable of the server's environment expands
in a submitted theory, on small-step or on lease-free big-step, and IPS's settings still
reach the gateway JVM through its stdin message.

Before the fix: `@{file "$IPS_GATEWAY_TOKEN/x"}` returned the gateway's marker variable (it
sits beside the token) in "No such file" (claude-work/2026-11-15-review-round2-implementation/),
and big-step returned `$ISABELLE_POOL_SIZE` expanded
(claude-work/2026-11-16-check-reply-impl-round2/verify_bigstep_env_live.json)."""

from __future__ import annotations

import os
import uuid
from typing import Callable

from .support import Api, poly_pids


def _probe(var: str) -> str:
    return f'text \\<open>@{{file "${var}/ips_env_probe"}}\\<close>'


def test_no_server_variable_expands_on_small_step_or_big_step(
    second_server: Callable[..., Api],
) -> None:
    tag = uuid.uuid4().hex[:12]
    values = {
        "ISABELLE_IPS_ENV_PROBE": f"ipsI{tag}",  # an IPS setting: stdin only
        "IPS_ENV_PROBE_SECRET": f"ipsS{tag}",  # any other variable: withheld
        "ISABELLE_ADMIN_TOKEN": f"ipsA{tag}",
    }
    srv = second_server(**values)
    with srv.session(label="live-env") as s:
        s.enter("Env_Probe")
        for var, value in values.items():
            r = s.verify_chunk(_probe(var))
            assert r.status_code == 200, r.text[:300]
            assert value not in r.text, (var, r.text[:500])
    for n, (var, value) in enumerate(values.items()):
        name = f"Env_Big{n}"
        big = srv.http.post(
            "/api/v1/sessions/bigstep",
            timeout=600,
            json={
                "theory_name": name,
                "field": "HOL",
                "theory": f"theory {name} imports Main begin\n{_probe(var)}\nend\n",
            },
        )
        assert big.status_code == 200, big.text[:300]
        assert value not in big.text, (var, big.text[-800:])


def test_the_scala_settings_still_take_effect(second_server: Callable[..., Api]) -> None:
    """ISABELLE_SESSION_THREADS reaches the session through `Repl_Settings`: at 8 a HOL
    session runs about 21 ML threads (M2, 2026-11-15; the default 4 gives about 13)."""
    srv = second_server(ISABELLE_SESSION_THREADS="8")
    before = poly_pids()
    with srv.session(label="live-env-threads") as s:
        s.enter("Env_Threads")
        assert s.command('lemma "True" by simp').get("success") is True
        new = poly_pids() - before
        assert new, "no new prover"
        threads = max(len(os.listdir(f"/proc/{pid}/task")) for pid in new)
        assert threads >= 18, threads

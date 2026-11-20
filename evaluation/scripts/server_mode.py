"""The evaluation scripts run against a strict server (owner MD2, 2026-11-16; SRV-32).

Permissive is the server default (MD0): it lets a theory run ML, so a verdict can be forged.
Strict (``ISABELLE_ALLOW_ML_COMMANDS=false``) refuses ML, cheats and oracles, best effort with
known holes (docs/ISSUES.md SRV-36, SRV-37; frozen, owner 2026-11-19). Each
``eval_*_server_client*`` script reads the mode from ``GET /`` before its first theory and
stops unless the server is strict or ``--allow-permissive`` is given; the mode goes into the
results file either way.
"""

from __future__ import annotations

import argparse
from typing import Any, Optional

from client.async_client import PoolAsyncClient

ALLOW_FLAG = "--allow-permissive"


def add_argument(ap: argparse.ArgumentParser) -> None:
    ap.add_argument(ALLOW_FLAG, action="store_true",
                    help="run even when the server is not in the strict mode (its verdicts can "
                         "then be forged by ML in a theory)")


def refusal(ml_mode: Any, allow_permissive: bool) -> str:
    """Why the run must stop, or "" when it may go on."""
    if ml_mode == "strict" or allow_permissive:
        return ""
    if ml_mode is None:
        return ("the server does not report its mode (it predates ml_mode); start it with "
                f"ISABELLE_ALLOW_ML_COMMANDS=false and update it, or pass {ALLOW_FLAG}")
    return (f"the server runs the {ml_mode} mode, in which a theory can forge its verdict; "
            f"restart it with ISABELLE_ALLOW_ML_COMMANDS=false, or pass {ALLOW_FLAG}")


async def check(client: Any, allow_permissive: bool) -> Any:
    """Read the server's mode; raise SystemExit with the reason when the run must stop."""
    ml_mode = (await client.health()).get("ml_mode")
    reason = refusal(ml_mode, allow_permissive)
    if reason:
        raise SystemExit(f"not running: {reason}")
    return ml_mode


async def check_server(base_url: str, uds: Optional[str], allow_permissive: bool) -> Any:
    """``check`` on a client of its own, before a script starts its clock."""
    async with PoolAsyncClient(base_url=base_url, timeout=30.0, uds=uds) as client:
        return await check(client, allow_permissive)

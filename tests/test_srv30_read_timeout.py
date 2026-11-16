"""SRV-30 (round 3, U10; IR-11): the derived Py4J read timeout covers every configured wait.
Before, `jvm_budgets_s` missed ISABELLE_TIMEOUT_COMMAND (Pydantic does not apply `le=` to a
default), the checkpoint waits and the proof-state wait, and the invariant test checked the
same dict it derived from."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from server.app.core.config import Timeouts
from server.app.services import backend_waits as bw

ROOT = Path(__file__).resolve().parents[1]


def test_every_wait_has_a_budget_entry() -> None:
    budgets = bw.jvm_budgets_s()
    assert set(bw.BUDGET_OF) == set(bw.WAITS), sorted(set(bw.WAITS) ^ set(bw.BUDGET_OF))
    assert set(bw.BUDGET_OF.values()) <= set(budgets), sorted(set(bw.BUDGET_OF.values()) - set(budgets))


def test_the_missing_waits_are_covered() -> None:
    budgets, read = bw.jvm_budgets_s(), bw.derived_read_timeout_s()
    for name in ("command_default", "proof_state", "checkpoint_save", "checkpoint_restore",
                 "subgoals", "uncovered_imports"):
        assert budgets[name] is not None and budgets[name] + Timeouts.BACKEND_GRACE_S < read, name


def test_a_command_default_above_the_cap_is_clamped_and_covered() -> None:
    code = ("from server.app.core.config import Timeouts\n"
            "from server.app.services import backend_waits as bw\n"
            "assert Timeouts.COMMAND_DEFAULT_CONFIGURED == 7200.0\n"
            "assert Timeouts.COMMAND_DEFAULT == Timeouts.REQUEST_CAP_S == 3600.0\n"
            "assert bw.jvm_budgets_s()['command_default'] + Timeouts.BACKEND_GRACE_S"
            " < bw.derived_read_timeout_s()\n"
            "bw.effective_read_timeout_s()\n")
    env = {**os.environ, "ISABELLE_TIMEOUT_COMMAND": "7200", "ISABELLE_REQUEST_TIMEOUT_CAP": "3600",
           "PYTHONPATH": str(ROOT)}
    proc = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(ROOT),
                          capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert "ISABELLE_TIMEOUT_COMMAND=7200 is above" in proc.stderr + proc.stdout

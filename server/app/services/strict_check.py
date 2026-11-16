"""Big-step's strict-mode check theory (S3f, SRV-25; FIX_PLAN_V4 U14).

In the strict mode (``ISABELLE_ALLOW_ML_COMMANDS=false``) big-step adds a server-written
theory to the build's session. It imports the submitted theory, loads the server's own ML
checks (``server/repl/src/ml/IPS_Strict.ML``) and fails the build with a plain message when
the theory uses a cheat token, states an unnamed goal, or stores a fact that rests on any
oracle (owner, S3f-D1 to D4, 2026-11-16). Its name carries a per-build nonce (EVAL_S3F f5),
so a submitted theory cannot plant one in its place. In the permissive mode big-step is a
plain ``isabelle build`` and no check runs (S3f-D6): submitted ML could defeat any check.
"""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Optional

#: The checks' ML, one source with the small-step check (U16). Its text is embedded in the
#: check theory: an `ML_file` outside the build's directory is not a session source.
IPS_STRICT_ML = Path(__file__).resolve().parents[2] / "repl" / "src" / "ml" / "IPS_Strict.ML"

#: The marker the check's error starts with; big-step lifts that block into ``error``.
MARKER = "IPS strict check (S3f)"


def check_theory_text(check_name: str, user_theory: str) -> str:
    """The check theory for ``user_theory`` (a validated short identifier, SRV-27)."""
    return (
        f"theory {check_name}\n"
        f"  imports {user_theory}\n"
        "begin\n"
        "ML \\<open>\n" + IPS_STRICT_ML.read_text(encoding="utf-8") + "\n\\<close>\n"
        "ML \\<open>\n"
        f"  IPS_Strict.check_file \\<^theory> \\<^theory>\\<open>{user_theory}\\<close>\n"
        f"    (Path.append (Resources.master_directory \\<^theory>\\<open>{user_theory}\\<close>)\n"
        f'      (Path.basic "{user_theory}.thy"))\n'
        "\\<close>\n"
        "end\n"
    )


def write_check_theory(directory: Path, user_theory: str) -> str:
    """Write the check theory next to the submitted one; return its theory name."""
    check_name = f"IPS_Check_{secrets.token_hex(6)}"
    (directory / f"{check_name}.thy").write_text(check_theory_text(check_name, user_theory),
                                                 encoding="utf-8")
    return check_name


def check_error(log: str) -> Optional[str]:
    """The check's message from a build log, from its marker on; None when absent."""
    i = log.find(MARKER)
    return log[i:].strip() if i >= 0 else None

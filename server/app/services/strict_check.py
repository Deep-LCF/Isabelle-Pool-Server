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


def check_theory_text(check_name: str, session: str, user_theory: str) -> str:
    """The check theory for ``user_theory`` (a validated short identifier, SRV-27) in the
    build session ``session``. It imports the theory by its session-qualified name, so a
    library theory of the same base name (``List``) is not ambiguous (IR-35), and it fails
    unless the theory it checks is that one (IR-20: a global name resolves to the library)."""
    long_name = f"{session}.{user_theory}"
    return (
        f"theory {check_name}\n"
        f'  imports "{long_name}"\n'
        "begin\n"
        "ML \\<open>\n" + IPS_STRICT_ML.read_text(encoding="utf-8") + "\n\\<close>\n"
        "ML \\<open>\n"
        f"  val ips_user = \\<^theory>\\<open>{user_theory}\\<close>;  (* looked up by base name *)\n"
        f'  val _ = Context.theory_long_name ips_user = "{long_name}" orelse\n'
        f'    error ("{MARKER}: the build checked " ^ Context.theory_long_name ips_user ^\n'
        '      ", not the submitted theory");\n'
        "  val _ = IPS_Strict.check_file \\<^theory> ips_user\n"
        "    (Path.append (Resources.master_directory ips_user)\n"
        f'      (Path.basic "{user_theory}.thy"));\n'
        "\\<close>\n"
        "end\n"
    )


def write_check_theory(directory: Path, session: str, user_theory: str) -> str:
    """Write the check theory next to the submitted one; return its theory name."""
    check_name = f"IPS_Check_{secrets.token_hex(6)}"
    (directory / f"{check_name}.thy").write_text(
        check_theory_text(check_name, session, user_theory), encoding="utf-8")
    return check_name


def check_error(log: str, check_name: str = "", user_theory: str = "") -> Optional[str]:
    """The check's message from a build log, from its marker on; None when absent.

    Isabelle forbids two theories with one base name in an ancestry (``Pure/context.ML``,
    ``eq_thy_consistent``: "Duplicate theory name"), so no theory can import a submitted
    theory named like one of its own ancestors (``List`` beside ``HOL.List``), the check
    theory included. That failure is reported as what it means (IR-35): the strict mode
    cannot check such a theory; the permissive build, which imports nothing after it, can."""
    i = log.find(MARKER)
    if i >= 0:
        return log[i:].strip()
    if check_name and "Duplicate theory name" in log and f"{check_name}.thy" in log:
        return (f"{MARKER}: theory_name {user_theory!r} is also the name of a theory it "
                "imports, and Isabelle allows only one theory of a name in a theory's "
                "ancestry, so the strict check cannot import it; choose another theory_name")
    return None

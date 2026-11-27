"""What an ``isabelle`` process started by the server sees of the server's environment.

Isabelle expands ``$VAR`` in paths and prints the expansion in its errors, so a theory whose
prover saw the server's environment could read any variable of the server's account through
the API with no ML at all: the gateway's Py4J token, and through lease-free big-step and the
heap pool ``ISABELLE_ADMIN_TOKEN`` or any key in the account's environment.

Every ``isabelle`` child therefore gets only what Isabelle's launcher reads from the operating
system, copied when set: ``HOME`` (it becomes ``USER_HOME``, ``lib/scripts/getsettings``),
``PATH``, and ``USER`` / ``LOGNAME`` (``ISABELLE_TMP_PREFIX``, ``etc/settings``). Isabelle
rebuilds every other setting from its own files. These are operating-system names, so no
secret has to be named and the set does not follow Isabelle's releases. IPS's own settings
reach the gateway JVM as a message on stdin (``ips_settings``; Scala ``Repl_Settings``).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Mapping, Optional

from server.app.core.config import Isabelle

#: The only variables an ``isabelle`` child inherits from the server's environment.
OS_BASICS = ("HOME", "PATH", "USER", "LOGNAME")
#: IPS's settings are the server's ``ISABELLE_*`` variables (the project's naming
#: convention); they travel to the gateway JVM in its stdin message, never in an environment.
IPS_PREFIX = "ISABELLE_"


#: The Isabelle distribution when ISABELLE_HOME is unset (the container's path).
DEFAULT_HOME = "/opt/isabelle"


def isabelle_executable() -> str:
    """The `isabelle` launcher of every process the server starts (the gateway, big-step, the
    heap pool): ``$ISABELLE_HOME/bin/isabelle``, never a PATH lookup, since a child's PATH is
    only the server's."""
    home = Isabelle.HOME if Isabelle.HOME is not None else DEFAULT_HOME
    return str(Path(home) / "bin" / "isabelle")


def child_env(extra: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """The environment of an ``isabelle`` process the server starts: the OS basics that are
    set, plus ``extra`` (the gateway's marker)."""
    env = {name: os.environ[name] for name in OS_BASICS if name in os.environ}
    if extra:
        env.update(extra)
    return env


def ips_settings() -> Dict[str, str]:
    """The server's ``ISABELLE_*`` variables, for the gateway's stdin message."""
    return {name: value for name, value in os.environ.items() if name.startswith(IPS_PREFIX)}


def withheld_names() -> List[str]:
    """Names of the server's environment that no ``isabelle`` child inherits (names only,
    never values: the gateway logs them once at start)."""
    return sorted(name for name in os.environ if name not in OS_BASICS)

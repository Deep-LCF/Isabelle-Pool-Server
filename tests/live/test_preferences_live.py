"""Heavy, live: sessions ignore the account's Isabelle preferences file.

The file sets `skip_proofs = "true"`; honoured, it would let `lemma f: "False" by simp` pass.
`skip_proofs` is tagged `for content`, so only code that ignores the file may meet it: code
that read it would judge the HOL image out of date and rebuild it with proofs skipped. The
test therefore also asserts that no image changed.

The test's own gateway runs with a throwaway `HOME`, so the preferences file, the component
registration (a copy of the account's `etc/components`, with its `etc/settings`) and the
default theory with its ML files all live in a temporary folder: no Isabelle of the account (a
running server, a user's jEdit) ever sees the file. Its user heaps are throwaway too, so an
image rebuilt by mistake lands there; it shares the distribution's heaps
(`ISABELLE_HEAPS_SYSTEM`). The heaps are found through `isabelle getenv`, on any host.

Heavy (its own gateway): skipped unless `ISABELLE_LIVE_HEAVY=1`, and run only on the owner's
request. Before-evidence is the source: Isabelle2026 `Session_Build.Args.preferences` defaults
to `Options.read_prefs()` (Pure/Tools/server_commands.scala), and IPS passes `preferences = ""`
(Scala `prover/prover_sessions.scala`).
"""

from __future__ import annotations

import glob
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from server.app.core import isabelle_env
from tests.ml_harness import ml_template

SETTINGS = ("ISABELLE_HOME_USER", "ISABELLE_HEAPS", "ISABELLE_HEAPS_SYSTEM")


def isabelle_settings(home: Optional[Path] = None) -> Dict[str, str]:
    """Isabelle's own values of ``SETTINGS`` (``isabelle getenv``), for ``home`` as ``HOME``
    (default: this account's)."""
    env = dict(os.environ, **({"HOME": str(home)} if home is not None else {}))
    out = subprocess.run([isabelle_env.isabelle_executable(), "getenv", *SETTINGS], env=env,
                         capture_output=True, text=True, check=True, timeout=120).stdout
    values = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    return {name: values.get(name, "") for name in SETTINGS}


def hol_images(settings: Dict[str, str]) -> Dict[str, float]:
    """Every HOL image under the heap directories of ``settings``, with its time."""
    paths: List[str] = []
    for name in ("ISABELLE_HEAPS", "ISABELLE_HEAPS_SYSTEM"):
        if settings.get(name):
            paths += glob.glob(os.path.join(settings[name], "*", "HOL"))
    return {p: os.path.getmtime(p) for p in sorted(set(paths))}


@dataclass(frozen=True)
class Throwaway:
    home: Path              # the gateway's HOME
    user: Path              # its ISABELLE_HOME_USER
    settings: Dict[str, str]
    default_theory: Path    # the default theory, its ML files beside it (no .thy suffix)


def throwaway_home(tmp: Path, real: Dict[str, str]) -> Throwaway:
    """A throwaway HOME whose Isabelle user home registers the account's components (a copy of
    its ``etc/components`` and ``etc/settings``) and holds the default theory with its ML files,
    staged as the sorry-check harness stages it. Starts nothing."""
    home = tmp / "home"
    home.mkdir(parents=True, exist_ok=True)
    settings = isabelle_settings(home)
    user = Path(settings["ISABELLE_HOME_USER"])
    assert user != Path(real["ISABELLE_HOME_USER"]) and home in user.parents, settings
    (user / "etc").mkdir(parents=True, exist_ok=True)
    for name in ("components", "settings"):
        src = Path(real["ISABELLE_HOME_USER"]) / "etc" / name
        if src.exists():
            (user / "etc" / name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    thy = ml_template.stage(tmp / "repl")
    return Throwaway(home, user, isabelle_settings(home), tmp / "repl" / "thys" / thy)


def test_sessions_ignore_the_preferences_file(own_gateway: Callable[..., Any],
                                              tmp_path: Path) -> None:
    real = isabelle_settings()
    images = hol_images(real)
    assert images, f"no HOL image under {real}"
    box = throwaway_home(tmp_path, real)
    assert hol_images({"ISABELLE_HEAPS_SYSTEM": box.settings["ISABELLE_HEAPS_SYSTEM"]}), (
        "the throwaway home sees no HOL image: it shares only ISABELLE_HEAPS_SYSTEM", box.settings)
    prefs = box.user / "etc" / "preferences"
    prefs.write_text('skip_proofs = "true"\n', encoding="utf-8")
    gw = own_gateway(HOME=str(box.home))
    jl = gw.gateway.jvm.java.util.ArrayList()
    jl.add(str(box.default_theory))
    t0 = time.monotonic()
    be = gw.get_repl_backend_tagged("live-prefs", False, False, 1, jl, "HOL",
                                    gw.gateway.jvm.java.util.ArrayList())
    started_s = time.monotonic() - t0
    be.enter_thy("Prefs_Probe")
    be.step("theory Prefs_Probe imports Main begin", 60000, False)
    res = be.step('lemma f: "False" by simp', 60000, False)
    out = str(res.total_output())
    be.exit()
    print(f"\nsession start {started_s:.1f} s; step output: {out[:200]!r}")
    assert started_s < 120, f"session start took {started_s:.0f} s: an image was rebuilt?"
    assert hol_images(real) == images, "a HOL image of the account changed"
    assert not hol_images({"ISABELLE_HEAPS": box.settings["ISABELLE_HEAPS"]}), "a HOL image was built"
    assert "Failed" in out, out[:600]  # the proof ran: skip_proofs was not applied

"""REPL-33 (S3c), live: sessions ignore $ISABELLE_HOME_USER/etc/preferences.

The file sets `skip_proofs = "true"`; honoured, it would let `lemma f: "False" by simp` pass.
`skip_proofs` is tagged `for content`, so only code that ignores the file may meet it: code
that read it would judge the HOL image out of date and rebuild it with proofs skipped. The
test therefore also asserts that no image changed. Run it only after the fix is built and
the main server restarted on it, with nothing else starting a session or a build meanwhile
(the heap pool and big-step read the same file until S3d). The file is removed in `finally`.

No before-run: on the old code this input rebuilds HOL. An option without the content tag
(`auto_methods`) showed no visible effect even on the old code, so it cannot tell the two
apart. Before-evidence is the source: Isabelle2026 `Session_Build.Args.preferences` defaults
to `Options.read_prefs()` (Pure/Tools/server_commands.scala:11,40,65).
"""

from __future__ import annotations

import glob
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict

from server.app.gateway.thy_init import DEFAULT_THEORY, Success, ThyInit

PREFS = Path(os.environ.get("ISABELLE_HOME_USER", "/root/.isabelle/Isabelle2026")) / "etc" / "preferences"


def _hol_images() -> Dict[str, float]:
    paths = glob.glob("/root/.isabelle/Isabelle2026/heaps/*/HOL") + glob.glob("/opt/isabelle/heaps/*/HOL")
    return {p: os.path.getmtime(p) for p in paths}


def test_sessions_ignore_the_preferences_file(own_gateway: Callable[..., Any]) -> None:
    assert not PREFS.exists(), f"{PREFS} exists already; refusing to overwrite it"
    images = _hol_images()
    assert images, "no HOL image found"
    PREFS.parent.mkdir(parents=True, exist_ok=True)
    PREFS.write_text('skip_proofs = "true"\n', encoding="utf-8")
    try:
        gw = own_gateway()
        jl = gw.gateway.jvm.java.util.ArrayList()
        # the default theory, written as the server writes it for a session with no imports
        assert isinstance(ThyInit().gen_default(), Success)
        jl.add(f"$ISABELLE_REPL_HOME/thys/{DEFAULT_THEORY}")
        t0 = time.monotonic()
        be = gw.get_repl_backend_tagged("live-prefs", False, False, 1, jl, "HOL",
                                        gw.gateway.jvm.java.util.ArrayList())
        started_s = time.monotonic() - t0
        be.enter_thy("Prefs_Probe")
        be.step("theory Prefs_Probe imports Main begin", 60000, False)
        res = be.step('lemma f: "False" by simp', 60000, False)
        out = str(res.total_output())
        be.exit()
    finally:
        PREFS.unlink(missing_ok=True)
    print(f"\nsession start {started_s:.1f} s; step output: {out[:200]!r}")
    assert started_s < 120, f"session start took {started_s:.0f} s: an image was rebuilt?"
    assert _hol_images() == images, "a HOL image changed"
    assert "Failed" in out, out[:600]  # the proof ran: skip_proofs was not applied

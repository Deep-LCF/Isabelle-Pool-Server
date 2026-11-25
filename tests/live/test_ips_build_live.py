"""REPL-33 (S3d), live: every server-run build ignores $ISABELLE_HOME_USER/etc/preferences.

`quick_and_dirty` is tagged `for content`, so only `ips_build` (or a dry run, `-n`) may meet a
preferences file that sets it: Isabelle's own `build` would judge the HOL image out of date
and rebuild it. Run after the fix is built and the main server restarted on it, while
nothing else builds; the file is removed in a `finally`, and every case checks that no HOL
image changed.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Iterator

import pytest

from .support import Api

ISABELLE = os.path.join(os.environ.get("ISABELLE_HOME", "/opt/isabelle"), "bin", "isabelle")
PREFS = Path(os.environ.get("ISABELLE_HOME_USER", "/root/.isabelle/Isabelle2026")) / "etc" / "preferences"


def _hol_images() -> Dict[str, float]:
    paths = glob.glob("/root/.isabelle/Isabelle2026/heaps/*/HOL") + glob.glob("/opt/isabelle/heaps/*/HOL")
    return {p: os.path.getmtime(p) for p in paths}


def _run(*args: str, timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run([ISABELLE, *args], capture_output=True, text=True, timeout=timeout,
                          check=False, cwd="/tmp")


@pytest.fixture
def quick_and_dirty_prefs() -> Iterator[None]:
    assert not PREFS.exists(), f"{PREFS} exists already; refusing to overwrite it"
    images = _hol_images()
    assert images, "no HOL image found"
    PREFS.parent.mkdir(parents=True, exist_ok=True)
    PREFS.write_text('quick_and_dirty = "true"\n', encoding="utf-8")
    try:
        yield
    finally:
        PREFS.unlink(missing_ok=True)
    assert _hol_images() == images, "a HOL image changed"


def test_ips_build_resolves_and_matches_builds_options() -> None:
    """From a plain shell, outside the gateway; also the drift check for upgrades."""
    mine, theirs = _run("ips_build", "-?"), _run("build", "-?")
    assert "Usage: isabelle ips_build" in mine.stdout + mine.stderr
    opts = lambda r: [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("    -")]  # noqa: E731
    assert opts(mine) == opts(theirs) and opts(mine)


@pytest.mark.heavy  # runs an isabelle build
def test_bigstep_refuses_sorry_although_the_preferences_allow_it(
        api: Api, quick_and_dirty_prefs: None) -> None:
    text = 'theory Qd_Prefs imports Main begin\nlemma f: "False"\n  sorry\nend\n'
    r = api.http.post("/api/v1/sessions/bigstep",
                      json={"theory_name": "Qd_Prefs", "theory": text, "field": "HOL"}, timeout=600)
    body = r.json()
    assert body.get("success") is False, body
    assert "Cheating requires" in (body.get("error") or "") + (body.get("output") or ""), body


@pytest.mark.heavy  # runs an isabelle build
def test_an_image_built_with_the_file_present_is_current_for_ips_build(
        quick_and_dirty_prefs: None, tmp_path: Path) -> None:
    (tmp_path / "ROOT").write_text('session Live_S3d_Img = HOL +\n  theories Live_S3d\n')
    (tmp_path / "Live_S3d.thy").write_text('theory Live_S3d imports Main begin\nlemma "True" by simp\nend\n')
    try:
        built = _run("ips_build", "-b", "-d", str(tmp_path), "Live_S3d_Img", timeout=900)
        assert built.returncode == 0, built.stdout[-800:] + built.stderr[-800:]
        again = _run("ips_build", "-n", "-d", str(tmp_path), "Live_S3d_Img")
        assert again.returncode == 0 and "Running" not in again.stdout, again.stdout[-800:]
        # contrast, a dry run: Isabelle's own tool reads the file and calls it out of date
        theirs = _run("build", "-n", "-d", str(tmp_path), "Live_S3d_Img")
        print("\nisabelle build -n with the file:", (theirs.stdout + theirs.stderr)[-400:])
    finally:
        for p in glob.glob("/root/.isabelle/Isabelle2026/heaps/*/Live_S3d_Img") + \
                glob.glob("/root/.isabelle/Isabelle2026/heaps/*/log/Live_S3d_Img*"):
            shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)

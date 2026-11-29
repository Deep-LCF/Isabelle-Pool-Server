"""Heavy, live: the heap pool builds a project's heap image through the component's tool
`isabelle ips_build_heap` (Isabelle's `Build.build` of one session, its heap stored, without the
user's preferences file), and the same tool's `-n` (no build) then finds the session current;
after a change of the theory, `-n` finds it out of date and builds nothing.

A small project on the HOL image, never HOL-Analysis. The pool has a state folder of its own,
so the main server's heap registry is not touched; the image and its build log are removed
afterwards. Run it only on an idle container, under the cap the heavy runs use."""

from __future__ import annotations

import asyncio
import glob
import os
import subprocess
import time
from pathlib import Path
from typing import List

import pytest

from server.app.core import isabelle_env
from server.app.core.config import Heap
from server.app.heaps.heap_pool import HeapPool

pytestmark = pytest.mark.heavy  # runs an isabelle build

SESSION = "Live_Heap_Build"
THEORY = "Live_Heap_Thy"


def _user_heaps() -> str:
    """Isabelle's own ``ISABELLE_HEAPS`` (``isabelle getenv``), where the image is stored."""
    out = subprocess.run(
        [isabelle_env.isabelle_executable(), "getenv", "-b", "ISABELLE_HEAPS"],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
        env=isabelle_env.child_env(),
    ).stdout.strip()
    assert out, "no ISABELLE_HEAPS"
    return out


def _outputs(heaps: str) -> List[str]:
    """The session's image and build log files under the user heaps."""
    return sorted(
        glob.glob(os.path.join(heaps, "*", SESSION))
        + glob.glob(os.path.join(heaps, "*", "log", SESSION + ".*"))
    )


def _check(root_dir: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [isabelle_env.isabelle_executable(), Heap.BUILD_TOOL, "-n", "-d", root_dir, SESSION],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        env=isabelle_env.child_env(),
    )


def test_a_heap_built_through_the_tool_is_current_for_its_no_build_check(tmp_path: Path) -> None:
    heaps = _user_heaps()
    assert not _outputs(heaps), f"{SESSION} outputs exist already: {_outputs(heaps)}"
    project = tmp_path / "project"
    project.mkdir()
    thy = project / f"{THEORY}.thy"
    thy.write_text(
        f'theory {THEORY} imports Main begin\nlemma live_heap: "True" by simp\nend\n',
        encoding="utf-8",
    )
    pool = HeapPool(state_dir=str(tmp_path / "state"), allowed_roots=[str(tmp_path)])
    try:
        started = time.monotonic()
        entry = asyncio.run(pool.build("live", str(project), session_name=SESSION, built_by="live"))
        built_s = time.monotonic() - started
        print(
            f"\nheap build: {entry['status']} in {built_s:.1f} s; log tail:\n"
            f"{entry['build_log_tail'][-600:]}"
        )
        assert entry["status"] == "ready", entry["build_log_tail"][-1500:]
        assert any(os.path.basename(p) == SESSION for p in _outputs(heaps)), _outputs(heaps)

        started = time.monotonic()
        current = _check(entry["root_dir"])
        print(
            f"-n on the built heap: exit {current.returncode} in "
            f"{time.monotonic() - started:.1f} s: {(current.stdout + current.stderr)[-400:]!r}"
        )
        assert current.returncode == 0, current.stdout[-800:] + current.stderr[-800:]
        assert "Running" not in current.stdout

        thy.write_text(
            thy.read_text(encoding="utf-8").replace('"True"', '"True \\<or> False"'),
            encoding="utf-8",
        )
        outdated = _check(entry["root_dir"])
        print(
            f"-n after a change: exit {outdated.returncode}: "
            f"{(outdated.stdout + outdated.stderr)[-400:]!r}"
        )
        assert outdated.returncode != 0 and "Running" not in outdated.stdout
    finally:
        for path in _outputs(heaps):
            os.remove(path)
    assert not _outputs(heaps)

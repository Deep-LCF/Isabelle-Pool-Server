"""The feature notebook (examples/features.ipynb) run headless against the main server: every
section's `assert` must hold (owner, 2026-11-17: the notebook in the live layer, so a section
that breaks fails the run). Light (owner, 2026-11-19): the notebook starts no server, holds one
session and runs no build or ATP; its strict section runs when the main server is strict.
Needs nbclient and ipykernel (`pip install nbclient ipykernel` in the container, as for
pytest); skipped without them."""

from __future__ import annotations

from pathlib import Path

import pytest

from .support import MAIN_URL

nbformat = pytest.importorskip("nbformat")
nbclient = pytest.importorskip("nbclient")
pytest.importorskip("ipykernel")

NOTEBOOK = Path(__file__).resolve().parents[2] / "examples" / "features.ipynb"


@pytest.mark.both_modes  # its strict section runs only on a strict server
def test_every_section_of_the_feature_notebook_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IPS_URL", MAIN_URL)  # the kernel inherits it
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    client = nbclient.NotebookClient(
        nb,
        timeout=300,
        kernel_name="python3",
        resources={"metadata": {"path": str(NOTEBOOK.parent)}},
    )
    client.execute()  # raises CellExecutionError naming the failing section's cell

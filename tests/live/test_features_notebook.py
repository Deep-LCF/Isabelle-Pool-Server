"""The feature notebook (examples/features.ipynb) run headless: every section's `assert` must
hold (owner, 2026-11-17: the notebook in the live layer, so a section that breaks fails the
run). Needs nbclient and ipykernel (`pip install nbclient ipykernel` in the container, as for
pytest); skipped without them. It starts and stops its own strict server on port 8001."""

from __future__ import annotations

from pathlib import Path

import pytest

nbformat = pytest.importorskip("nbformat")
nbclient = pytest.importorskip("nbclient")
pytest.importorskip("ipykernel")

NOTEBOOK = Path(__file__).resolve().parents[2] / "examples" / "features.ipynb"


def test_every_section_of_the_feature_notebook_runs() -> None:
    nb = nbformat.read(str(NOTEBOOK), as_version=4)
    client = nbclient.NotebookClient(nb, timeout=900, kernel_name="python3",
                                     resources={"metadata": {"path": str(NOTEBOOK.parent)}})
    client.execute()  # raises CellExecutionError naming the failing section's cell

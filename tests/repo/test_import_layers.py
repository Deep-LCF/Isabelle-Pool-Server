"""The import gates: Import Linter's contracts in ``pyproject.toml`` ([tool.importlinter]).

The package boundaries (the client and the MCP servers import no server code, the server no
client or MCP code) and the server's layers, highest first: main, api, sessions, fill, bigstep and
heaps, memory, sorry_check, automation, smallstep, strict, gateway, errors, core. A module imports
only from its own layer and the layers below it; the imports listed under ``ignore_imports``
are today's exceptions, each with the change that removes it, and one that matches no import
fails the gate.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path
from typing import List

import pytest

ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = ROOT / "pyproject.toml"
#: The product Python the layers contract covers (directory, its module prefix).
PRODUCT = [(ROOT / "server" / "app", "server.app")]


def _layer_modules() -> List[str]:
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["tool"]["importlinter"]
    names: List[str] = []
    for contract in config["contracts"]:
        if contract["type"] == "layers":
            for layer in contract["layers"]:
                names += [m.strip().strip("()") for m in layer.replace("|", ":").split(":")]
    return names


def _product_modules() -> List[str]:
    out = []
    for directory, prefix in PRODUCT:
        for path in sorted(directory.rglob("*.py")):
            parts = list(path.relative_to(directory).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            out.append(".".join([prefix] + parts))
    return out


def test_the_import_contracts_hold():
    pytest.importorskip("importlinter.cli", reason="the dev extra: pip install -e '.[dev]'")
    # In a process of its own: Import Linter configures logging (dictConfig), which would
    # disable the server's loggers for the tests after this one.
    run = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from importlinter.cli import lint_imports; "
            f"sys.exit(lint_imports(config_filename={str(PYPROJECT)!r}, no_cache=True))",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr


def test_every_product_module_is_in_a_layer():
    layers = _layer_modules()
    missing = [
        m
        for m in _product_modules()
        if not any(m == layer or m.startswith(layer + ".") for layer in layers)
    ]
    assert not missing, f"put each module into its layer in pyproject.toml: {missing}"

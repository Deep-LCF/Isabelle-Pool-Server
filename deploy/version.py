"""The release's version: ``[project] version`` of ``pyproject.toml`` is its one source.

Usage, from the repository root:
    python -m deploy.version           copy the version into client/pyproject.toml
    python -m deploy.version --check   exit 1 when the copy differs

The server reads the source at its start (``server/app/core/config.py``, ``API.VERSION``), so
``GET /`` and the OpenAPI document report it. The client is a distribution of its own, built from
``client/`` alone, so its ``pyproject.toml`` holds a copy, which this script writes;
``tests/repo/test_version.py`` fails when the copy differs. A release sets the version in
``pyproject.toml`` and runs this script.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path
from typing import Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "pyproject.toml"
CLIENT = ROOT / "client" / "pyproject.toml"

#: MAJOR.MINOR.PATCH (Semantic Versioning), which is also a valid Python package version.
SEMVER = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")

_VERSION_LINE = re.compile(r'^version = "[^"\n]*"$', re.M)


def version() -> str:
    """The version ``pyproject.toml`` declares."""
    project = tomllib.loads(SOURCE.read_text(encoding="utf-8"))["project"]
    return str(project["version"])


def render_client(text: str, value: str) -> str:
    """``client/pyproject.toml``'s text with its one ``version = "..."`` line set to ``value``."""
    lines = _VERSION_LINE.findall(text)
    if len(lines) != 1:
        raise ValueError(f"client/pyproject.toml: expected one version line, found {len(lines)}")
    return _VERSION_LINE.sub(f'version = "{value}"', text)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--check", action="store_true", help="exit 1 when the copy differs")
    args = parser.parse_args(argv)
    value = version()
    if not SEMVER.fullmatch(value):
        print(f"pyproject.toml: version {value!r} is not MAJOR.MINOR.PATCH", file=sys.stderr)
        return 1
    current = CLIENT.read_text(encoding="utf-8")
    wanted = render_client(current, value)
    if args.check:
        if current != wanted:
            print(f"client/pyproject.toml differs from {value}: run python -m deploy.version")
            return 1
        print(f"client/pyproject.toml is current ({value})")
        return 0
    if current != wanted:
        CLIENT.write_text(wanted, encoding="utf-8")
        print(f"wrote {CLIENT.relative_to(ROOT)} ({value})")
    else:
        print(f"client/pyproject.toml is current ({value})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

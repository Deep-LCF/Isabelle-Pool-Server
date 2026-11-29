"""No finding ID in product code: the history lives in ``docs/ISSUES.md`` (CLAUDE.md, "Code
organisation": a comment says what the code does and, briefly, why).

The IDs are read from the tracker itself, never from a list kept here: every token of the
tracker's ID form (capitals and digits, a hyphen, a number, an optional letter: ``SRV-26``,
``IR-13a``, ``SORRY7-1``) that ``docs/ISSUES.md`` names, the rows' IDs and the IDs their text and
sections cite. A token that names a text encoding by Python's codec registry (``UTF-16``) is a
standard's name, not a finding. The product files are the tracked files of the server, the REPL
backend's sources and scripts, the deployment scripts, the client and the MCP servers; their
``*.md`` files are documentation, as ``docs/`` is.
"""

from __future__ import annotations

import codecs
import re
import subprocess
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TRACKER = ROOT / "docs" / "ISSUES.md"
PRODUCT_ROOTS = (
    "server/app",
    "server/repl/src",
    "server/repl/Admin",
    "server/repl/thys",
    "deploy",
    "client",
    "mcp_servers",
)
ID_FORM = r"[A-Z][A-Z0-9]*-[0-9]+[a-z]?"
TOKEN = re.compile(rf"(?<![A-Za-z0-9_\-])({ID_FORM})(?![A-Za-z0-9_])")


def _is_encoding(token: str) -> bool:
    try:
        codecs.lookup(token)
    except LookupError:
        return False
    return True


def _tracker_lines() -> list[str]:
    return TRACKER.read_text(encoding="utf-8").splitlines()


def _row_ids() -> list[str]:
    """The first cell of each row of the Open Findings Tracker table (``IR-36 (note)`` gives
    ``IR-36``)."""
    lines = _tracker_lines()
    start = next(i for i, line in enumerate(lines) if line.startswith("## Open Findings Tracker"))
    end = next(i for i, line in enumerate(lines) if i > start and line.startswith("## "))
    rows = [
        line for line in lines[start:end] if line.startswith("| ") and not line.startswith("|---")
    ]
    cells = [row.split("|")[1].strip() for row in rows]
    return [cell.split()[0] for cell in cells if cell != "ID"]


@lru_cache(maxsize=1)
def tracker_ids() -> frozenset[str]:
    named = set(TOKEN.findall("\n".join(_tracker_lines())))
    return frozenset(t for t in named if not _is_encoding(t))


def product_files() -> list[Path]:
    """The tracked files under the roots; outside a git checkout (a release archive), every file
    under them, as the other gate tests walk their folders."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--", *PRODUCT_ROOTS],
            cwd=ROOT,
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8")
    except (OSError, subprocess.CalledProcessError):
        return [
            path
            for root in PRODUCT_ROOTS
            for path in sorted((ROOT / root).rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".md"
        ]
    return [ROOT / p for p in out.split("\0") if p and not p.endswith(".md")]


def test_every_row_id_has_the_id_form() -> None:
    """The form is the tracker's own: a row ID of another shape fails here first."""
    ids = _row_ids()
    assert len(ids) > 300
    odd = [i for i in ids if not re.fullmatch(ID_FORM, i)]
    assert not odd, f"tracker row IDs outside the ID form {ID_FORM}: {odd}"


def test_the_ids_include_every_row_and_the_ids_cited() -> None:
    ids = tracker_ids()
    assert set(_row_ids()) <= ids
    assert {"SRV-26", "IR-44", "SORRY7-1", "CR-2", "IR-13a"} <= ids  # rows and cited IDs
    assert "UTF-16" not in ids  # a codec's name


def test_no_finding_id_in_product_code() -> None:
    files = product_files()
    names = {p.relative_to(ROOT).as_posix() for p in files}
    assert {"server/app/main.py", "client/async_client.py", "mcp_servers/lsp/server.py"} <= names
    assert any(n.endswith(".scala") for n in names) and any(n.endswith(".ML") for n in names)
    ids = tracker_ids()
    found = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            found += [
                f"{path.relative_to(ROOT).as_posix()}:{number}: {t}"
                for t in TOKEN.findall(line)
                if t in ids
            ]
    assert not found, (
        "finding IDs in product code (move the history to docs/ISSUES.md or "
        "docs/DESIGN_CHOICES.md; keep the rule and its why):\n" + "\n".join(found)
    )

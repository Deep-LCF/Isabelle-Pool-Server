"""The deploy files publish the API on this host only: compose's ports and its read-only checkout,
the turnkey image's documented run lines."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict

# SRV-32 (round 3, U15, first commit; IR-17, owner O11, O12): before the default becomes
# permissive, the API is no longer open to a web page, the network or a Docker client's
# writes to the host checkout. No Isabelle.

ROOT = Path(__file__).resolve().parents[2]


def test_compose_publishes_on_localhost_and_mounts_the_checkout_read_only() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    ports = re.findall(r'^\s*- "([^"]+:\d+)"\s*$', compose, re.M)
    assert len(ports) == 4 and all(p.startswith("127.0.0.1:") for p in ports), ports
    assert re.search(r"^\s*- \.:/app:ro\s*$", compose, re.M)
    for path in ("logs", "server/repl/lib", "server/repl/thys"):
        assert re.search(rf"^\s*- \./{re.escape(path)}:/app/{re.escape(path)}\s", compose, re.M), (
            path
        )
    assert "ISABELLE_SERVER_HOST=0.0.0.0" in compose
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^ISABELLE_SERVER_HOST=127\.0\.0\.1$", env_example, re.M)


# Second fix round, Part F (the safety net; the reviewer's NET re-audit, 2026-11-23). Its GC
# tests (F1-F3, F6 M6c) went with the GC pass (the memory round, sub-decision ②).

# ---- F5 (NET3-10) --------------------------------------------------------------------------


def test_f5_the_turnkey_image_keeps_the_code_defaults_lease_age():
    """The turnkey image set 600 s while .env.example and the code say 7200 (round 2 fixes F5)."""
    import re  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    root = Path(__file__).resolve().parents[2]
    from server.app.core.config import ServerSettings  # noqa: PLC0415

    code = str(ServerSettings.model_fields["MAX_LEASE_AGE"].default)
    for place in ("deploy/Dockerfile.export", ".env.example"):
        got = re.findall(r"ISABELLE_MAX_LEASE_AGE=(\d+)", (root / place).read_text())
        assert got and all(v == code for v in got), (place, got)


# The full-operation audit's merge gate (REVIEW_FULL_OPERATION.md §3), host side: one section
# per finding, each failing before its fix. Live counterparts:
# tests/live/test_full_operation_live.py. The evaluation side (F6, and G5's tests of F6 and F7) is
# in the evaluation repository.

# ----- F8: every documented `docker run` of the server is reachable, and on this host only -------


def _docker_runs(path: Any) -> list:
    """The `docker run` commands of a file: shell continuations (`\\`, and `\\\\` in a heredoc)
    joined, and a comment block's lines joined (a command quoted across `#` lines)."""
    import re  # pylint: disable=import-outside-toplevel

    text = re.sub(r"\\{1,2}\n\s*", " ", path.read_text(encoding="utf-8"))
    text = re.sub(r"\n#\s*", " ", text)
    return [m.group(0) for m in re.finditer(r"docker run[^\n`]*", text)]


def test_f8_the_turnkey_run_lines_listen_inside_and_publish_on_this_host() -> None:
    from pathlib import Path  # pylint: disable=import-outside-toplevel

    root = Path(__file__).resolve().parents[2]
    files = [
        root / "deploy" / "export_turnkey.sh",
        root / "deploy" / "Dockerfile.export",
        root / "docs" / "INSTALL_MANUAL.md",
    ]
    runs = [(f.name, r) for f in files for r in _docker_runs(f) if "8000" in r]
    assert len(runs) >= 3, runs
    for name, run in runs:
        assert "ISABELLE_SERVER_HOST=0.0.0.0" in run, (name, run)  # else nothing reaches it
        assert "-p 127.0.0.1:8000:8000" in run and " -p 8000:" not in run, (name, run)

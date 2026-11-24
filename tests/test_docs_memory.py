"""docs/MEMORY.md, the memory workflow's one source (owner, 2026-11-24: "The memory workflow of
IPS needs to be stored somewhere, and eventually be on the website"; fifth fix round B4). It is
public text: every setting it names exists in the code (core/config.py, or the Scala settings the
server passes to the gateway), and it holds no local path."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "MEMORY.md"


def _code_names() -> set:
    texts = [ROOT / "server/app/core/config.py",
             ROOT / "server/repl/src/main/scala/repl/repl_settings.scala",
             ROOT / "server/repl/src/main/scala/repl/repl_backend_gateway.scala"]
    return {n for t in texts for n in re.findall(r"ISABELLE_[A-Z0-9_]+", t.read_text())}


def test_every_setting_named_in_docs_memory_exists_in_the_code():
    names = set(re.findall(r"ISABELLE_[A-Z0-9_]+", DOC.read_text()))
    assert names, "docs/MEMORY.md names no setting"
    assert names <= _code_names(), sorted(names - _code_names())


def test_docs_memory_holds_no_local_path_and_no_draft_comment():
    text = DOC.read_text()
    for bad in ("/Users/", "/home/", "/private/", "<!--"):
        assert bad not in text, bad


def test_claude_md_points_to_docs_memory():
    assert "docs/MEMORY.md" in (ROOT / "CLAUDE.md").read_text()

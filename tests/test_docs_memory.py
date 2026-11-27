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
             ROOT / "server/repl/src/main/scala/repl/gateway/repl_settings.scala",
             ROOT / "server/repl/src/main/scala/repl/gateway/repl_backend_gateway.scala"]
    names = {n for t in texts for n in re.findall(r"ISABELLE_[A-Z0-9_]+", t.read_text())}
    for cfg in ("mcp_servers/lsp/config.py", "mcp_servers/stepwise/config.py"):  # §14's settings
        text = (ROOT / cfg).read_text()
        prefix = re.search(r'^_P = "(ISABELLE_[A-Z0-9_]+)"', text, re.M)
        assert prefix, cfg
        names |= {prefix.group(1) + n for n in re.findall(r'env_\w+\(_P, "([A-Z0-9_]+)"', text)}
    return names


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


def _defaults() -> dict:
    """The default each setting has in core/config.py (``os.getenv("ISABELLE_X", "<default>")``)."""
    text = (ROOT / "server/app/core/config.py").read_text()
    return dict(re.findall(r'os\.getenv\(\s*"(ISABELLE_[A-Z0-9_]+)",\s*"([^"]*)"', text))


def test_every_default_docs_memory_states_is_the_codes():
    """A setting written as `` `ISABELLE_X` (N …) `` states its default N: it must be the code's
    (the replacement round B6; the fifth re-audit's K6 survived the earlier test)."""
    stated = re.findall(r"`(ISABELLE_[A-Z0-9_]+)` \((\d+(?:\.\d+)?)", DOC.read_text())
    assert stated, "docs/MEMORY.md states no default"
    code = _defaults()
    wrong = [(name, n, code.get(name)) for name, n in stated
             if name in code and float(code[name]) != float(n)]
    assert not wrong, wrong


def test_no_removed_memory_mechanism_is_named_as_present():
    """The replacement round removed the release ledger's module and setting, the liveness wait and
    the two GC passes (B1, B2, B4): neither docs/MEMORY.md nor CLAUDE.md names them."""
    removed = ("release_ledger.py", "prover_exit", "ISABELLE_MEMORY_RELEASE_LEDGER_S",
               "ISABELLE_MEMORY_EVICTION_SETTLE_S", "pending_release_bytes", "note_release",
               "would_admit_session", "_gc_passes", "at most two GCs", "at most two passes")
    for path in (DOC, ROOT / "CLAUDE.md"):
        text = path.read_text()
        assert not [r for r in removed if r in text], (path.name, [r for r in removed if r in text])


def test_agents_md_and_design_choices_name_no_removed_memory_rule():
    """RMV8-5 (seventh round): AGENTS.md and docs/DESIGN_CHOICES.md are guarded too; the latter's
    1.6 points to docs/MEMORY.md for the rules now in force."""
    removed = ("release_ledger.py", "prover_exit", "ISABELLE_MEMORY_RELEASE_LEDGER_S",
               "ISABELLE_MEMORY_EVICTION_SETTLE_S", "pending_release_bytes", "_gc_passes",
               "settle between evictions, retry admission", "settle/retry came from")
    for path in (ROOT / "AGENTS.md", ROOT / "docs" / "DESIGN_CHOICES.md"):
        text = path.read_text()
        assert not [r for r in removed if r in text], (path.name, [r for r in removed if r in text])
    choices = (ROOT / "docs" / "DESIGN_CHOICES.md").read_text()
    section = choices[choices.index("### 1.6"):choices.index("### 1.7") if "### 1.7" in choices else None]
    assert "docs/MEMORY.md" in section

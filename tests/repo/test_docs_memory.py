"""docs/MEMORY.md, the memory workflow's one source (owner, 2026-11-24: "The memory workflow of
IPS needs to be stored somewhere, and eventually be on the website"; fifth fix round B4). It is
public text: every setting it names exists in the code (core/config.py, or the Scala settings the
server passes to the gateway), and it holds no local path."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "MEMORY.md"
#: The docs that took CLAUDE.md's and AGENTS.md's detail in the docs diet (2026-11-29).
MOVED_HOMES = (
    ROOT / "docs" / "ARCHITECTURE.md",
    ROOT / "docs" / "DEVELOPMENT.md",
    ROOT / "deploy" / "README.md",
)


def _models() -> list:
    from mcp_servers.lsp.config import LspSettings  # noqa: PLC0415
    from mcp_servers.stepwise.config import StepwiseSettings  # noqa: PLC0415
    from server.app.core.config import SETTINGS_MODELS  # noqa: PLC0415

    return [*SETTINGS_MODELS, StepwiseSettings, LspSettings]  # §14 names the MCP servers' settings


def _env_names(field) -> list:
    alias = field.validation_alias
    return [str(n) for n in getattr(alias, "choices", [alias])]


def _code_names() -> set:
    """Every setting the settings models declare (the Scala gateway's are among them)."""
    return {n for model in _models() for f in model.model_fields.values() for n in _env_names(f)}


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
    """The default each setting has in its model (a computed default has none to compare)."""
    return {
        _env_names(f)[0]: f.default
        for model in _models()
        for f in model.model_fields.values()
        if f.default_factory is None and isinstance(f.default, (int, float))
    }


def test_every_default_docs_memory_states_is_the_codes():
    """A setting written as `` `ISABELLE_X` (N …) `` states its default N: it must be the code's
    (the replacement round B6; the fifth re-audit's K6 survived the earlier test)."""
    stated = re.findall(r"`(ISABELLE_[A-Z0-9_]+)` \((\d+(?:\.\d+)?)", DOC.read_text())
    assert stated, "docs/MEMORY.md states no default"
    code = _defaults()
    assert {name for name, _ in stated} & set(code), "no stated default is compared"
    wrong = [
        (name, n, code.get(name))
        for name, n in stated
        if name in code and float(code[name]) != float(n)
    ]
    assert not wrong, wrong


def test_no_removed_memory_mechanism_is_named_as_present():
    """The replacement round removed the release ledger's module and setting, the liveness wait and
    the two GC passes (B1, B2, B4): neither docs/MEMORY.md nor CLAUDE.md names them, nor the docs
    that took CLAUDE.md's detail in the docs diet (2026-11-29)."""
    removed = (
        "release_ledger.py",
        "prover_exit",
        "ISABELLE_MEMORY_RELEASE_LEDGER_S",
        "ISABELLE_MEMORY_EVICTION_SETTLE_S",
        "pending_release_bytes",
        "note_release",
        "would_admit_session",
        "_gc_passes",
        "at most two GCs",
        "at most two passes",
    )
    for path in (DOC, ROOT / "CLAUDE.md", *MOVED_HOMES):
        text = path.read_text()
        assert not [r for r in removed if r in text], (path.name, [r for r in removed if r in text])


def test_agents_md_and_design_choices_name_no_removed_memory_rule():
    """RMV8-5 (seventh round): AGENTS.md and docs/DESIGN_CHOICES.md are guarded too; the latter's
    1.6 points to docs/MEMORY.md for the rules now in force."""
    removed = (
        "release_ledger.py",
        "prover_exit",
        "ISABELLE_MEMORY_RELEASE_LEDGER_S",
        "ISABELLE_MEMORY_EVICTION_SETTLE_S",
        "pending_release_bytes",
        "_gc_passes",
        "settle between evictions, retry admission",
        "settle/retry came from",
    )
    for path in (ROOT / "AGENTS.md", ROOT / "docs" / "DESIGN_CHOICES.md", *MOVED_HOMES):
        text = path.read_text()
        assert not [r for r in removed if r in text], (path.name, [r for r in removed if r in text])
    choices = (ROOT / "docs" / "DESIGN_CHOICES.md").read_text()
    section = choices[
        choices.index("### 1.6") : choices.index("### 1.7") if "### 1.7" in choices else None
    ]
    assert "docs/MEMORY.md" in section

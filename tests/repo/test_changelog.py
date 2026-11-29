"""CHANGELOG.md keeps its form (Keep a Changelog 1.1.0): ``[Unreleased]`` first, the releases newest
first with their dates, the latest one pyproject.toml's version, a compare link for each heading.
A release's notes are its section (deploy/release_notes.py, run by .github/workflows/release.yml),
refused for a tag that is not the version or a section not dated yet."""

from __future__ import annotations

from typing import List

import pytest

from deploy import release_notes
from deploy import version as release_version

BASE = "https://github.com/o/r"


def _changelog(releases: List[tuple], links: str = "") -> str:
    parts = ["# Changelog\n\nIntro.\n\n## [Unreleased]\n"]
    for name, date in releases:
        parts.append(f"## [{name}] - {date}\n\n### Added\n\n- {name} entry.\n")
    names = ["Unreleased", *[name for name, _ in releases]]
    if not links:
        lines = []
        for i, name in enumerate(names):
            later = "HEAD" if name == "Unreleased" else f"v{name}"
            if i + 1 < len(names):
                lines.append(f"[{name.lower()}]: {BASE}/compare/v{names[i + 1]}...{later}")
            else:
                lines.append(f"[{name.lower()}]: {BASE}/releases/tag/v{name}")
        links = "\n".join(lines) + "\n"
    return "\n".join(parts) + "\n" + links


def test_the_committed_changelog_keeps_its_form() -> None:
    text = release_notes.CHANGELOG.read_text(encoding="utf-8")
    assert release_notes.problems(text, release_version.version()) == []
    assert release_notes.releases(text)[0] == release_version.version()


def test_a_section_is_the_text_between_its_heading_and_the_next() -> None:
    text = _changelog([("2.1.0", "2026-12-01"), ("2.0.0", "2026-11-30")])
    assert release_notes.section(text, "2.1.0") == "### Added\n\n- 2.1.0 entry.\n"
    assert release_notes.section(text, "2.0.0") == "### Added\n\n- 2.0.0 entry.\n"
    with pytest.raises(KeyError):
        release_notes.section(text, "1.0.0")


def test_the_notes_need_the_versions_tag_and_a_date() -> None:
    dated = _changelog([("2.0.0", "2026-11-30"), ("1.0.0", "2026-11-14")])
    assert release_notes.notes(dated, "v2.0.0", "2.0.0") == "### Added\n\n- 2.0.0 entry.\n"
    with pytest.raises(ValueError, match="not v2.0.0"):
        release_notes.notes(dated, "v2.0.1", "2.0.0")
    undated = _changelog([("2.0.0", "YYYY-MM-DD"), ("1.0.0", "2026-11-14")])
    assert release_notes.problems(undated, "2.0.0") == []
    with pytest.raises(ValueError, match="no date yet"):
        release_notes.notes(undated, "v2.0.0", "2.0.0")


@pytest.mark.parametrize(
    ("releases", "version", "found"),
    [
        ([("1.0.0", "2026-11-14"), ("2.0.0", "2026-11-30")], "2.0.0", "newest first"),
        ([("2.0.0", "2026-11-30")], "2.0.1", "pyproject.toml says 2.0.1"),
        ([("2.0.0", "2026-11-30"), ("1.0.0", "YYYY-MM-DD")], "2.0.0", "is not a date"),
        ([("2.0.0", "30-11-2026")], "2.0.0", "is not a date"),
        ([("2.0", "2026-11-30")], "2.0", "MAJOR.MINOR.PATCH"),
    ],
)
def test_a_broken_form_is_named(releases: List[tuple], version: str, found: str) -> None:
    assert any(found in p for p in release_notes.problems(_changelog(releases), version))


def test_a_missing_or_wrong_compare_link_is_named() -> None:
    good = _changelog([("2.0.0", "2026-11-30"), ("1.0.0", "2026-11-14")])
    wrong = good.replace("compare/v1.0.0...v2.0.0", "compare/v1.0.0...v2.0.1")
    assert any("[2.0.0]" in p for p in release_notes.problems(wrong, "2.0.0"))
    unlinked = good[: good.index("[unreleased]:")]
    assert release_notes.problems(unlinked, "2.0.0")
    unheaded = good.replace("## [Unreleased]\n", "")
    assert any("Unreleased" in p for p in release_notes.problems(unheaded, "2.0.0"))


def test_the_command_refuses_the_committed_changelog_until_its_date_is_set(capsys) -> None:
    text = release_notes.CHANGELOG.read_text(encoding="utf-8")
    version = release_version.version()
    code = release_notes.main([f"v{version}"])
    if dict(release_notes.headings(text))[version] == release_notes.DATE_TO_SET:
        assert code == 1 and "no date yet" in capsys.readouterr().err
    else:
        assert code == 0 and capsys.readouterr().out == release_notes.section(text, version)

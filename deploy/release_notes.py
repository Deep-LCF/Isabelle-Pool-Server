"""A release's notes: its section of ``CHANGELOG.md`` (Keep a Changelog 1.1.0, Semantic
Versioning), and the checks of that file's form.

Usage, from the repository root:
    python -m deploy.release_notes v2.0.0    print the 2.0.0 section; exit 1 when the tag is not
                                             ``v`` + pyproject.toml's version, the section has no
                                             date yet, or the file breaks its form

The release workflow (.github/workflows/release.yml) runs it on a pushed tag and gives its output
to ``gh release create`` as the notes. ``tests/repo/test_changelog.py`` checks the form on every
run: ``## [Unreleased]`` first, then each release as ``## [X.Y.Z] - YYYY-MM-DD``, newest first;
the latest release is pyproject.toml's version; a compare link for each heading at the bottom.
The latest release may carry the date ``YYYY-MM-DD`` until its tag day; this script refuses it.
"""

from __future__ import annotations

import argparse
import datetime
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from deploy import version as release_version

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = ROOT / "CHANGELOG.md"

#: The date a release's heading carries until its tag day.
DATE_TO_SET = "YYYY-MM-DD"

_HEADING = re.compile(r"^## \[(?P<name>[^\]]+)\](?: - (?P<date>\S+))?[ \t]*$", re.M)
_LINK = re.compile(r"^\[(?P<name>[^\]]+)\]: (?P<url>\S+)[ \t]*$", re.M)


def _key(version: str) -> Tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def headings(text: str) -> List[Tuple[str, Optional[str]]]:
    """Each ``## [name] - date`` heading: its name and date (None without one), in order."""
    return [(m.group("name"), m.group("date")) for m in _HEADING.finditer(text)]


def releases(text: str) -> List[str]:
    """The released versions, in the file's order (newest first when the form holds)."""
    return [name for name, _ in headings(text) if name != "Unreleased"]


def section(text: str, version: str) -> str:
    """The body of ``version``'s section: from below its heading to the next heading, or to the
    compare links after the last one."""
    matches = list(_HEADING.finditer(text))
    for i, match in enumerate(matches):
        if match.group("name") == version:
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            body = text[match.end() : end]
            first_link = _LINK.search(body)
            if first_link:
                body = body[: first_link.start()]
            return body.strip("\n") + "\n"
    raise KeyError(f"CHANGELOG.md has no section for {version}")


def problems(text: str, version: str) -> List[str]:
    """What breaks the form; empty when it holds. ``version`` is pyproject.toml's."""
    found = headings(text)
    out: List[str] = []
    if not found or found[0] != ("Unreleased", None):
        out.append("the first heading is not '## [Unreleased]'")
    names = releases(text)
    for name, date in found[1:]:
        if not release_version.SEMVER.fullmatch(name):
            out.append(f"'{name}' is not a MAJOR.MINOR.PATCH version")
            continue
        if date is None:
            out.append(f"'{name}' has no date ('## [{name}] - YYYY-MM-DD')")
        elif date != DATE_TO_SET or name != names[0]:
            try:
                datetime.date.fromisoformat(date)
            except ValueError:
                out.append(f"'{name}': '{date}' is not a date (YYYY-MM-DD)")
    ordered = [n for n in names if release_version.SEMVER.fullmatch(n)]
    if ordered != sorted(ordered, key=_key, reverse=True) or len(set(ordered)) != len(ordered):
        out.append(f"the releases are not newest first, each once: {ordered}")
    if not names or names[0] != version:
        out.append(f"the latest release is {names[:1]}, pyproject.toml says {version}")
    out += _link_problems(text, ["Unreleased", *names])
    return out


def _link_problems(text: str, names: List[str]) -> List[str]:
    links: Dict[str, str] = {m.group("name").lower(): m.group("url") for m in _LINK.finditer(text)}
    base = links.get("unreleased", "").split("/compare/")[0]
    if not base.startswith("https://"):
        return ["no '[unreleased]: https://.../compare/vX.Y.Z...HEAD' link"]
    out = []
    for i, name in enumerate(names):
        if i + 1 < len(names):
            later = "HEAD" if name == "Unreleased" else f"v{name}"
            want = f"{base}/compare/v{names[i + 1]}...{later}"
        else:
            want = f"{base}/releases/tag/v{name}" if name != "Unreleased" else f"{base}"
        if links.get(name.lower()) != want:
            out.append(f"the link of [{name}] is {links.get(name.lower())!r}, not {want!r}")
    return out


def notes(text: str, tag: str, version: str) -> str:
    """The release notes of ``tag``; ValueError when the tag, the date or the form is wrong."""
    if tag != f"v{version}":
        raise ValueError(f"the tag {tag} is not v{version}, pyproject.toml's version")
    broken = problems(text, version)
    if broken:
        raise ValueError("CHANGELOG.md breaks its form: " + "; ".join(broken))
    if dict(headings(text))[version] == DATE_TO_SET:
        raise ValueError(f"CHANGELOG.md: the {version} section has no date yet ({DATE_TO_SET})")
    return section(text, version)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("tag", help="the pushed tag, e.g. v2.0.0")
    args = parser.parse_args(argv)
    try:
        text = notes(CHANGELOG.read_text(encoding="utf-8"), args.tag, release_version.version())
    except (ValueError, KeyError) as exc:
        print(f"no release notes: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

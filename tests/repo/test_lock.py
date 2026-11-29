"""The lock (deploy/lock.py): uv.lock matches pyproject.toml and the two PEP 751 exports match
uv.lock; every requirement of pyproject.toml and of the client is pinned in its export at a version
it allows; the image's export is part of the development one; the image and CI install them."""

from __future__ import annotations

import importlib.util
import re
import tomllib
from pathlib import Path
from typing import Dict, List

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from deploy import lock

ROOT = Path(__file__).resolve().parents[2]


def _pins(path: Path) -> Dict[str, str]:
    packages = tomllib.loads(path.read_text(encoding="utf-8"))["packages"]
    return {canonicalize_name(p["name"]): p["version"] for p in packages}


def _requirements(*extras: str) -> List[Requirement]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    client = tomllib.loads((ROOT / "client" / "pyproject.toml").read_text(encoding="utf-8"))
    names = project["dependencies"] + client["project"]["dependencies"]
    for extra in extras:
        names += project["optional-dependencies"][extra]
    return [Requirement(name) for name in names]


@pytest.mark.skipif(importlib.util.find_spec("uv") is None, reason="uv is in the dev install")
def test_uv_lock_matches_pyproject_and_the_exports_match_uv_lock() -> None:
    assert lock.check() == [], "run python -m deploy.lock"


@pytest.mark.parametrize("path", sorted(lock.EXPORTS), ids=lambda p: p.name)
def test_each_requirement_is_pinned_at_a_version_it_allows(path: Path) -> None:
    pins = _pins(path)
    for requirement in _requirements(*lock.EXPORTS[path]):
        version = pins.get(canonicalize_name(requirement.name))
        assert version is not None, f"{requirement.name} is not in {path.name}"
        assert requirement.specifier.contains(version, prereleases=True), (
            f"{path.name}: {requirement.name} {version} is outside {requirement.specifier}"
        )


def test_the_image_export_is_part_of_the_development_export() -> None:
    image, dev = _pins(ROOT / "pylock.toml"), _pins(ROOT / "pylock.dev.toml")
    assert {name: dev.get(name) for name in image} == image


def test_the_image_and_ci_install_the_lock_with_the_same_pip() -> None:
    dockerfile = (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert re.search(r"pip install [^\n]*-r /app/pylock\.toml", dockerfile)
    assert re.search(r"pip install [^\n]*-r pylock\.dev\.toml", ci)
    pips = re.findall(r"pip==([0-9.]+)", dockerfile + ci)
    assert pips and len(set(pips)) == 1, pips

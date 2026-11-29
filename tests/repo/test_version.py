"""The release's version has one source, ``[project] version`` of ``pyproject.toml``
(deploy/version.py): the server reports it, the client's distribution carries the copy the script
writes, and it is MAJOR.MINOR.PATCH."""

from __future__ import annotations

import asyncio
import tomllib

import pytest

from deploy import version as release
from server.app.api.v1.routes.health import root
from server.app.core.config import API


def test_the_version_is_major_minor_patch() -> None:
    assert release.SEMVER.fullmatch(release.version()), release.version()


def test_the_server_reports_the_source() -> None:
    from server.app.main import app  # noqa: PLC0415

    assert API.VERSION == release.version()
    assert app.openapi()["info"]["version"] == release.version()
    assert asyncio.run(root(object()))["version"] == release.version()


def test_the_clients_distribution_carries_the_same_version() -> None:
    client = tomllib.loads(release.CLIENT.read_text(encoding="utf-8"))["project"]
    assert client["version"] == release.version(), "run python -m deploy.version"
    assert release.main(["--check"]) == 0


def test_the_copy_is_written_into_the_one_version_line() -> None:
    text = '[project]\nname = "c"\nversion = "1.0.0"\n\n[tool.x]\nkey = "version"\n'
    assert release.render_client(text, "2.1.0") == text.replace('"1.0.0"', '"2.1.0"')
    with pytest.raises(ValueError):
        release.render_client('[project]\nname = "c"\n', "2.1.0")

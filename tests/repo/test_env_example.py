"""``.env.example`` is generated from the settings models (deploy/env_example.py): the committed
file is the generator's output; the server starts with its values and reads each active value
as written; every line it shows, active or commented, is a value its setting accepts; every
setting a model declares is in it."""

from __future__ import annotations

import re
from typing import Dict

import pytest
from pydantic import ValidationError

from deploy import env_example
from tests.core.test_settings import _start

LINE = re.compile(r"^(#?)(ISABELLE_[A-Z0-9_]+)=(.*)$")


def _lines() -> Dict[str, tuple]:
    out: Dict[str, tuple] = {}
    for line in env_example.TARGET.read_text(encoding="utf-8").splitlines():
        m = LINE.match(line)
        if m:
            value = m.group(3)
            if len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1]
            assert m.group(2) not in out, f"{m.group(2)} twice"
            out[m.group(2)] = (m.group(1) == "", value)
    return out


def _models() -> list:
    return [
        env_example.DeploySettings,
        *env_example.SETTINGS_MODELS,
        env_example.StepwiseSettings,
        env_example.LspSettings,
    ]


def test_the_committed_file_is_the_generators_output():
    assert env_example.TARGET.read_text(encoding="utf-8") == env_example.render(), (
        ".env.example is out of date: run python -m deploy.env_example"
    )


def test_every_declared_setting_is_in_the_file_once():
    lines = _lines()
    declared = [env_example.env_name(m, n, f) for m in _models() for n, f in m.model_fields.items()]
    assert len(declared) == len(set(declared)), "a variable is declared twice"
    assert set(declared) == set(lines), (
        sorted(set(declared) - set(lines)),
        sorted(set(lines) - set(declared)),
    )


def test_the_server_starts_with_the_files_active_values():
    active = {name: value for name, (on, value) in _lines().items() if on}
    assert {
        "ISABELLE_VERSION",
        "ISABELLE_ADMIN_TOKEN",
        "ISABELLE_SERVER_HOST",
        "ISABELLE_SERVER_PORT",
    } <= set(active)  # deploy/setup.sh, native_setup.sh read them
    done = _start(active)
    assert done.returncode == 0, done.stderr


def test_each_active_value_is_read_as_written(monkeypatch):
    lines = _lines()
    for name, (on, value) in lines.items():
        if on:
            monkeypatch.setenv(name, value)
    for model in _models():
        settings = model()
        for fname, field in model.model_fields.items():
            on, value = lines[env_example.env_name(model, fname, field)]
            if on:
                assert env_example._text(getattr(settings, fname)) == value, (fname, value)  # pylint: disable=protected-access


@pytest.mark.parametrize("model", _models(), ids=lambda m: m.__name__)
def test_every_line_shown_is_accepted_when_set(monkeypatch, model):
    """An operator who uncomments a line as it stands gets a server that starts."""
    lines = _lines()
    for fname, field in model.model_fields.items():
        monkeypatch.setenv(
            env_example.env_name(model, fname, field),
            lines[env_example.env_name(model, fname, field)][1],
        )
    try:
        model()
    except ValidationError as exc:  # pragma: no cover - the failure message
        pytest.fail(str(exc))


def test_check_mode_says_whether_the_file_is_current(capsys):
    assert env_example.main(["--check"]) == 0
    assert "is current" in capsys.readouterr().out

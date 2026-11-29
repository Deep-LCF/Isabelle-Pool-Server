"""The settings models (server/app/core/config.py): the start refuses a bad value of every kind
with one error that names the setting, its value and what it accepts; the bool rule is
pydantic's; a setting the Scala gateway reads too takes the gateway's spelling and has the
gateway's default; the derived values follow their settings."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

import pytest
from pydantic import ValidationError

from server.app.core import config
from server.app.core.config import (
    GatewaySettings,
    HeapSettings,
    LoggingSettings,
    MemorySettings,
    ReplSettings,
    ServerSettings,
    TimeoutSettings,
)

ROOT = Path(__file__).resolve().parents[2]
SCALA = ROOT / "server/repl/src/main/scala/repl"


def _start(env: Dict[str, str]) -> subprocess.CompletedProcess[str]:
    """The server's settings read at a start, in a process of their own (nothing else starts)."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("ISABELLE_")}
    clean.update(env, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, "-c", "import server.app.core.config"],
        cwd=ROOT,
        env=clean,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _bad(model: Any, monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> str:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as caught:
        model()
    problems = list(config._problems(caught.value))  # pylint: disable=protected-access
    assert len(problems) == 1, problems
    return problems[0]


# ---- a bad value of each kind --------------------------------------------------------------


def test_a_bad_bool_names_the_setting_its_value_and_the_words(monkeypatch):
    msg = _bad(ServerSettings, monkeypatch, "ISABELLE_ENABLE_MEMORY_MANAGEMENT", "ture")
    assert msg.startswith("ISABELLE_ENABLE_MEMORY_MANAGEMENT='ture' is not accepted: a boolean")
    assert "1, true, yes, on, t, y or 0, false, no, off, f, n" in msg


def test_a_bad_int_names_the_setting(monkeypatch):
    msg = _bad(ServerSettings, monkeypatch, "ISABELLE_POOL_SIZE", "2O")
    assert msg == "ISABELLE_POOL_SIZE='2O' is not accepted: a whole number"


def test_a_bad_float_names_the_setting(monkeypatch):
    msg = _bad(MemorySettings, monkeypatch, "ISABELLE_MEMORY_PRESSURE_THRESHOLD", "85%")
    assert msg == "ISABELLE_MEMORY_PRESSURE_THRESHOLD='85%' is not accepted: a number"


def test_a_bad_path_names_the_setting(monkeypatch):
    msg = _bad(LoggingSettings, monkeypatch, "ISABELLE_SERVER_LOG_DIR", "")
    assert msg == "ISABELLE_SERVER_LOG_DIR='' is not accepted: a path, not empty"


def test_a_bad_list_names_the_setting_and_the_bad_item(monkeypatch):
    msg = _bad(HeapSettings, monkeypatch, "ISABELLE_HEAP_POOL_ALLOWED_ROOTS", "/app:relative/dir")
    assert msg.startswith("ISABELLE_HEAP_POOL_ALLOWED_ROOTS='/app:relative/dir' is not accepted")
    assert "absolute" in msg and "relative/dir" in msg


def test_the_start_stops_with_one_error_naming_every_bad_setting():
    done = _start(
        {
            "ISABELLE_POOL_SIZE": "2O",
            "ISABELLE_ALLOW_ML_COMMANDS": "ture",
            "ISABELLE_REQUEST_TIMEOUT_CAP": "1h",
            "ISABELLE_HEAP_POOL_DIR": "",
            "ISABELLE_HEAP_POOL_ALLOWED_ROOTS": "rel",
        }
    )
    assert done.returncode != 0
    last = done.stderr.strip().splitlines()[-1]
    assert last.startswith("server.app.core.config.SettingsError: the server does not start: ")
    for name in (
        "ISABELLE_POOL_SIZE='2O'",
        "ISABELLE_ALLOW_ML_COMMANDS='ture'",
        "ISABELLE_REQUEST_TIMEOUT_CAP='1h'",
        "ISABELLE_HEAP_POOL_DIR=''",
        "ISABELLE_HEAP_POOL_ALLOWED_ROOTS='rel'",
    ):
        assert name in last, (name, last)


def test_the_start_reads_good_values():
    done = _start({"ISABELLE_POOL_SIZE": "7", "ISABELLE_ENABLE_CACHE": "Y"})
    assert done.returncode == 0, done.stderr


# ---- the bool rule ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "word,value",
    [
        *[(w, True) for w in ("1", "true", "True", "TRUE", "yes", "on", "t", "y", "Y")],
        *[(w, False) for w in ("0", "false", "False", "no", "off", "f", "n", "N")],
    ],
)
def test_the_bool_rule_is_pydantics(monkeypatch, word, value):
    monkeypatch.setenv("ISABELLE_HEAP_POOL_GC_IMAGES", word)
    assert HeapSettings().GC_IMAGES is value


@pytest.mark.parametrize("word", ["", " true", "ture", "2", "enabled"])
def test_any_other_bool_spelling_is_refused(monkeypatch, word):
    assert "a boolean" in _bad(ServerSettings, monkeypatch, "ISABELLE_ENABLE_CACHE", word)


def test_the_gateway_reads_the_same_false_words():
    """The Scala gateway's own reading of its one boolean: the same false words."""
    text = (SCALA / "gateway/repl_backend_gateway.scala").read_text(encoding="utf-8")
    words = re.search(r'ISABELLE_GATEWAY_FATAL_ON_OOM"\).*?exists\(\s*Set\(([^)]*)\)\)', text, re.S)
    assert words, "the gateway's reading of ISABELLE_GATEWAY_FATAL_ON_OOM moved"
    assert set(re.findall(r'"([^"]*)"', words.group(1))) == {"0", "f", "false", "n", "no", "off"}


# ---- the settings the Scala gateway reads too -------------------------------------------------


def _scala_reads() -> Dict[str, str]:
    """Each setting the gateway reads, with the default it falls back to (``getOrElse``)."""
    found: Dict[str, str] = {}
    for path in SCALA.rglob("*.scala"):
        for m in re.finditer(
            r'Repl_Settings\.get\("(ISABELLE_\w+)"\)[^\n]*?getOrElse\("?([^)"]+)"?\)',
            path.read_text(encoding="utf-8"),
        ):
            found[m.group(1)] = m.group(2).rstrip("L")
    return found


def _fields_by_name() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for model in config.SETTINGS_MODELS:
        for field in model.model_fields.values():
            alias = field.validation_alias
            names = alias.choices if hasattr(alias, "choices") else [alias]
            out[str(names[0])] = field
    return out


def test_every_setting_the_gateway_reads_is_declared_with_the_gateways_default():
    declared = set(
        re.findall(
            r'"(ISABELLE_\w+)"',
            re.search(
                r"NAMES: Set\[String\] = Set\(([^)]*)\)",
                (SCALA / "gateway/repl_settings.scala").read_text(encoding="utf-8"),
            ).group(1),
        )
    )
    fields = _fields_by_name()
    assert declared <= set(fields), sorted(declared - set(fields))
    reads = _scala_reads()
    assert reads, "no gateway read found"
    for name, default in reads.items():
        assert float(fields[name].default) == float(default), (name, fields[name].default, default)


@pytest.mark.parametrize("value", [" 20", "20.0", "1_000", "2e1", "twenty"])
def test_a_whole_number_the_gateway_reads_takes_its_spelling(monkeypatch, value):
    msg = _bad(ReplSettings, monkeypatch, "ISABELLE_REPL_SUBGOALS_TIMEOUT", value)
    assert msg.endswith("a whole number in digits, as the Scala gateway reads it")


def test_the_gateways_numbers_are_read_in_their_spelling(monkeypatch):
    monkeypatch.setenv("ISABELLE_REPL_SETTLE_TIMEOUT", "45")
    monkeypatch.setenv("ISABELLE_PARALLEL_PROOFS", "0")
    monkeypatch.setenv("ISABELLE_REPL_TEARDOWN_STEP_WAIT", "2.5")
    assert ReplSettings().SETTLE_TIMEOUT_S == 45.0
    assert GatewaySettings().PARALLEL_PROOFS == 0
    assert GatewaySettings().TEARDOWN_STEP_WAIT == 2.5
    assert "a decimal" in _bad(
        GatewaySettings, monkeypatch, "ISABELLE_REPL_TEARDOWN_STEP_WAIT", "inf"
    )


# ---- derived values, lists, the token -------------------------------------------------------


def test_the_derived_timeouts_follow_their_settings(monkeypatch):
    monkeypatch.setenv("ISABELLE_REQUEST_TIMEOUT_CAP", "100")
    monkeypatch.setenv("ISABELLE_TIMEOUT_COMMAND", "500")
    monkeypatch.setenv("ISABELLE_KEEP_MAX_S", "0")
    t = TimeoutSettings()
    assert (t.COMMAND_DEFAULT, t.COMMAND_DEFAULT_CONFIGURED, t.KEEP_MAX_S) == (100.0, 500.0, 100.0)
    assert t.BIGSTEP_DEFAULT == 100.0
    monkeypatch.setenv("ISABELLE_KEEP_MAX_S", "30")
    assert TimeoutSettings().KEEP_MAX_S == 30.0


def test_the_lists_split_as_before(monkeypatch):
    monkeypatch.setenv("ISABELLE_CORS_ORIGINS", " http://a, ,http://b ")
    assert ServerSettings().CORS_ORIGINS == ("http://a", "http://b")
    monkeypatch.setenv("ISABELLE_HEAP_POOL_ALLOWED_ROOTS", "/a::/b")
    assert HeapSettings().ALLOWED_ROOTS == ["/a", "/b"]
    monkeypatch.setenv("ISABELLE_HEAP_POOL_ALLOWED_ROOTS", "")
    assert HeapSettings().ALLOWED_ROOTS == [config._REPO_ROOT, config._ISABELLE_USER_DIR]  # pylint: disable=protected-access


def test_the_log_level_is_read_in_capitals(monkeypatch):
    monkeypatch.setenv("ISABELLE_SERVER_LOG_LEVEL", "debug")
    assert LoggingSettings().LOG_LEVEL == "DEBUG"


def test_the_admin_token_is_not_in_the_models_repr(monkeypatch):
    monkeypatch.setenv("ISABELLE_ADMIN_TOKEN", "admin-secret-xyz")
    settings = ServerSettings()
    assert settings.ADMIN_TOKEN == "admin-secret-xyz" and "admin-secret-xyz" not in repr(settings)


def test_a_setting_reads_its_exact_name(monkeypatch):
    """Names are case-sensitive; a misspelt name is not read (a known limit)."""
    monkeypatch.delenv("ISABELLE_POOL_SIZE", raising=False)
    monkeypatch.setenv("isabelle_pool_size", "7")
    monkeypatch.setenv("ISABELLE_POOLSIZE", "7")
    assert ServerSettings().DEFAULT_POOL_SIZE == 24


def test_a_test_may_patch_a_setting_and_a_constant(monkeypatch):
    monkeypatch.setattr(config.Server, "ALLOW_ML_COMMANDS", False)
    monkeypatch.setattr(TimeoutSettings, "BIGSTEP_SETUP_ALLOWANCE_S", 0.5)
    assert config.Server.ALLOW_ML_COMMANDS is False
    assert config.Timeouts.BIGSTEP_SETUP_ALLOWANCE_S == 0.5


def test_every_setting_is_read_through_a_model():
    """No product module reads a setting from the environment itself: ``os.getenv`` and
    ``os.environ.get`` appear nowhere in the server or the MCP servers (core/isabelle_env.py
    copies the environment for the processes it starts, which reads no setting)."""
    found = []
    for pkg in ("server/app", "mcp_servers"):
        for path in sorted((ROOT / pkg).rglob("*.py")):
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"\bos\.getenv\(|\bos\.environ\.get\(", line):
                    found.append(f"{path.relative_to(ROOT)}:{i}: {line.strip()}")
    assert not found, found

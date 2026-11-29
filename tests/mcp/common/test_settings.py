"""The MCP servers' settings models (mcp_servers/stepwise/config.py, mcp_servers/lsp/config.py),
each read once at its server's start: a bad value stops the start with pydantic's error, which
names the variable and its value; the bool rule is pydantic's; the earlier URL name is read when
the new one is unset; the scratch wait follows the attempt timeout."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from mcp_servers.lsp.config import LspSettings
from mcp_servers.stepwise.config import StepwiseSettings


@pytest.mark.parametrize(
    "model,name,value",
    [
        (LspSettings, "ISABELLE_MCP_LSP_FIELD_FROM_IMPORTS", "ture"),
        (LspSettings, "ISABELLE_MCP_LSP_PORT", "88x"),
        (LspSettings, "ISABELLE_MCP_LSP_FILL_PATIENCE_S", "4m"),
        (StepwiseSettings, "ISABELLE_MCP_MAX_PARALLEL", "four"),
        (StepwiseSettings, "ISABELLE_MCP_CHUNK_TIMEOUT", ""),
    ],
)
def test_a_bad_value_names_the_variable_and_the_value(monkeypatch, model, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as caught:
        model()
    text = str(caught.value)
    assert name in text and f"input_value={value!r}" in text, text


@pytest.mark.parametrize(
    "word,value",
    [("t", True), ("Y", True), ("on", True), ("0", False), ("n", False), ("off", False)],
)
def test_the_bool_rule_is_pydantics(monkeypatch, word, value):
    monkeypatch.setenv("ISABELLE_MCP_LSP_CLOSE_DESTROYS", word)
    assert LspSettings().CLOSE_DESTROYS is value


@pytest.mark.parametrize(
    "model,prefix", [(LspSettings, "ISABELLE_MCP_LSP_"), (StepwiseSettings, "ISABELLE_MCP_")]
)
def test_the_earlier_url_name_is_read_when_the_new_one_is_unset(monkeypatch, model, prefix):
    monkeypatch.delenv(prefix + "SERVER_URL", raising=False)
    monkeypatch.setenv(prefix + "GYM_URL", "http://old:1")
    assert model().SERVER_URL == "http://old:1" and model().GYM_URL == "http://old:1"
    monkeypatch.setenv(prefix + "SERVER_URL", "http://new:2")
    assert model().SERVER_URL == "http://new:2" and model().GYM_URL == "http://new:2"


def test_the_scratch_wait_follows_the_attempt_timeout(monkeypatch):
    monkeypatch.setenv("ISABELLE_MCP_LSP_ATTEMPT_TIMEOUT", "100")
    assert LspSettings().SCRATCH_WAIT_TIMEOUT == 160.0
    monkeypatch.setenv("ISABELLE_MCP_LSP_SCRATCH_WAIT_TIMEOUT", "5")
    assert LspSettings().SCRATCH_WAIT_TIMEOUT == 5.0


def test_the_two_servers_read_their_own_prefix(monkeypatch):
    monkeypatch.setenv("ISABELLE_MCP_PORT", "9001")
    monkeypatch.setenv("ISABELLE_MCP_LSP_PORT", "9002")
    assert (StepwiseSettings().PORT, LspSettings().PORT) == (9001, 9002)


def test_the_defaults_are_unchanged(monkeypatch):
    for name in (
        "SERVER_URL",
        "GYM_URL",
        "PORT",
        "SCRATCH_WAIT_TIMEOUT",
        "ATTEMPT_TIMEOUT",
        "FIELD_FROM_IMPORTS",
        "CHUNK_TIMEOUT",
        "MAX_PARALLEL",
    ):
        monkeypatch.delenv("ISABELLE_MCP_LSP_" + name, raising=False)
        monkeypatch.delenv("ISABELLE_MCP_" + name, raising=False)
    lsp, step = LspSettings(), StepwiseSettings()
    assert (lsp.SERVER_URL, lsp.PORT, lsp.SCRATCH_WAIT_TIMEOUT, lsp.FIELD_FROM_IMPORTS) == (
        "http://localhost:8000",
        8849,
        240.0,
        False,
    )
    assert (step.SERVER_URL, step.PORT, step.CHUNK_TIMEOUT, step.MAX_PARALLEL) == (
        "http://localhost:8000",
        8848,
        180.0,
        4,
    )

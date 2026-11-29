"""Configuration of the Isabelle Pool Server chunk-centric MCP server: a pydantic-settings model
read once from the environment (prefix ISABELLE_MCP_) when this module is imported. A value a
field does not accept stops the start with pydantic's error, which names the variable; a name
the model does not declare is not read."""

from __future__ import annotations

from functools import cached_property

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..common.memory_advice import ToolNames

_P = "ISABELLE_MCP_"

# How THIS server names the actions the memory advice refers to.
TOOLS = ToolNames(
    release_idle="close_theory()",
    close="close_theory()",
    list_sessions="list_my_sessions()",
    memory_status="memory_status()",
    reopen="call enter_theory(name, imports) again",
)


class StepwiseSettings(BaseSettings):
    """STEPWISE MCP SERVER: the chunk-centric MCP server's settings."""

    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")

    SERVER_URL: str = Field(
        "http://localhost:8000",
        validation_alias=AliasChoices(_P + "SERVER_URL", _P + "GYM_URL"),
        description="The Pool Server's URL (..._GYM_URL, the older name, is read when this "
        "one is unset).",
    )
    SERVER_UDS: str = Field(
        "",
        validation_alias=_P + "SERVER_UDS",
        examples=["/run/ips/ips.sock"],
        description="The server's Unix socket, when it listens on one (ISABELLE_SERVER_UDS): "
        "requests then go through it and the URL only names the host. Empty: TCP to the URL.",
    )
    DEFAULT_FIELD: str = Field(
        "HOL",
        validation_alias=_P + "FIELD",
        description="The session image of a theory this server enters.",
    )
    MAX_PARALLEL: int = Field(
        4,
        validation_alias=_P + "MAX_PARALLEL",
        description="The most verify_batch items run at once; kept small for the server's "
        "memory admission, and never above its pool in practice.",
    )
    CHUNK_TIMEOUT: float = Field(
        180.0,
        validation_alias=_P + "CHUNK_TIMEOUT",
        description="The default wall budget (s) of verify_chunk and of each verify_batch item.",
    )
    HTTP_TIMEOUT: float = Field(
        600.0,
        validation_alias=_P + "HTTP_TIMEOUT",
        description="The HTTP client's timeout (s); it must exceed the chunk timeout and the "
        "server's grace.",
    )
    ADVICE_IDLE_S: int = Field(
        120,
        validation_alias=_P + "ADVICE_IDLE_S",
        description="A session this connection holds counts as idle for memory advice and "
        "reminders after this many seconds without a tool call.",
    )
    IDLE_RELEASE_S: float = Field(
        0.0,
        validation_alias=_P + "IDLE_RELEASE_S",
        description="Idle release: a connection with no tool call for this many seconds has "
        "its theory session closed, as when its MCP session ends; its next call says so. 0 "
        "(the default): off, until a soft release with resume replaces it; a held lease then "
        "lives until the server's lease reaper (ISABELLE_MAX_LEASE_AGE after its last use).",
    )
    TRANSPORT: str = Field(
        "stdio",
        validation_alias=_P + "TRANSPORT",
        description="The MCP transport: stdio (local) or streamable-http (remote).",
    )
    HOST: str = Field(
        "127.0.0.1",
        validation_alias=_P + "HOST",
        description="The streamable-http transport's address.",
    )
    PORT: int = Field(
        8848, validation_alias=_P + "PORT", description="The streamable-http transport's port."
    )

    @cached_property
    def GYM_URL(self) -> str:  # pylint: disable=invalid-name
        """The Pool Server URL under its earlier attribute name."""
        return self.SERVER_URL


Config = StepwiseSettings()

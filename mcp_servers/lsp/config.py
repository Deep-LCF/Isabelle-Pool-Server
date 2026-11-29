"""Configuration of the Isabelle Pool Server LSP-like MCP server: a pydantic-settings model read
once from the environment (prefix ISABELLE_MCP_LSP_) when this module is imported. A value a
field does not accept stops the start with pydantic's error, which names the variable; a name
the model does not declare is not read."""

from __future__ import annotations

from functools import cached_property
from typing import Optional

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_P = "ISABELLE_MCP_LSP_"


class LspSettings(BaseSettings):
    """LSP MCP SERVER: the file-sync MCP server's settings."""

    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")

    SERVER_URL: str = Field(
        "http://localhost:8000",
        validation_alias=AliasChoices(_P + "SERVER_URL", _P + "GYM_URL"),
        description="The Pool Server's URL (..._GYM_URL, the project's earlier name, is read "
        "when this one is unset).",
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
        description="The session image of file bindings and scratch sessions.",
    )
    FIELD_FROM_IMPORTS: bool = Field(
        False,
        validation_alias=_P + "FIELD_FROM_IMPORTS",
        description="Start file bindings and scratch sessions on the session image the "
        "server's header read suggests for the file's dotted imports (`suggested_field` of "
        "POST /parse_theory_header: by Isabelle's session graph, the named session that "
        "requires the others in its imports, else the first named) instead of the field above. "
        'A file importing "HOL-Computational_Algebra.Computational_Algebra" '
        "then starts on that image (seconds) rather than loading its theories from source "
        "into the HOL image (minutes; isabelle_open can time out). An image the server lacks "
        "is built on first use, inside the acquire: prebuild the big ones (deploy/setup.sh "
        "--build-heaps).",
    )
    DEFAULT_TASK_GROUP: str = Field(
        "default",
        validation_alias=_P + "TASK_GROUP",
        description="The task group of the sessions this server takes.",
    )
    HTTP_TIMEOUT: float = Field(
        600.0,
        validation_alias=_P + "HTTP_TIMEOUT",
        description="The HTTP client's timeout (s); it must exceed the load and build budgets.",
    )
    LOAD_TIMEOUT: float = Field(
        120.0,
        validation_alias=_P + "LOAD_TIMEOUT",
        description="Wall budget (s) of a load_document sync.",
    )
    ATTEMPT_TIMEOUT: float = Field(
        180.0,
        validation_alias=_P + "ATTEMPT_TIMEOUT",
        description="Wall budget (s) of one candidate's verification.",
    )
    MAX_PARALLEL: int = Field(
        4,
        validation_alias=_P + "MAX_PARALLEL",
        description="The most candidates of a multi_attempt verified at once (bounded by the "
        "server's pool).",
    )
    SCRATCH_POOL_SIZE: int = Field(
        4,
        validation_alias=_P + "SCRATCH_POOL_SIZE",
        description="Warm scratch sessions kept per context (task group, heap, imports, "
        "field), reused across calls: each use is a load_document reset.",
    )
    SCRATCH_WAIT_TIMEOUT_CONFIGURED: Optional[float] = Field(
        None,
        validation_alias=_P + "SCRATCH_WAIT_TIMEOUT",
        examples=["240.0"],
        description="The longest wait (s) for a scratch slot once the pool is full (a "
        "legitimate wait is one other candidate's verification); past it a clear error, "
        "never a hang. Unset: the attempt timeout + 60.",
    )
    SCRATCH_IDLE_S: float = Field(
        300.0,
        validation_alias=_P + "SCRATCH_IDLE_S",
        description="Warm scratch sessions idle longer than this (s) are closed at the next "
        "acquire or reminder: they are leased, so the server never evicts them.",
    )
    ADVICE_IDLE_S: int = Field(
        120,
        validation_alias=_P + "ADVICE_IDLE_S",
        description="A held session counts as idle for memory advice and reminders after "
        "this many seconds without a tool call.",
    )
    IDLE_RELEASE_S: float = Field(
        0.0,
        validation_alias=_P + "IDLE_RELEASE_S",
        description="Idle release: a connection with no tool call for this many seconds has "
        "its file sessions released, as when its MCP session ends (the server ends a fill "
        "job with the lease); its next call says so and starts fresh. 0 (the default): off, "
        "until a soft release with resume replaces it; a held lease then lives until the "
        "server's lease reaper (ISABELLE_MAX_LEASE_AGE after its last use), also for a "
        "streamable-HTTP client that stops without a DELETE.",
    )
    CLOSE_DESTROYS: bool = Field(
        False,
        validation_alias=_P + "CLOSE_DESTROYS",
        description="isabelle_close destroys the session (an immediate teardown that frees "
        "memory) instead of the warm release back to the pool; the call's `destroy` argument "
        "overrides it.",
    )
    FILL_TIMEOUT_S: int = Field(
        30,
        validation_alias=_P + "FILL_TIMEOUT_S",
        description="isabelle_fill_sorries' sledgehammer budget per sorry (s; the server's "
        "default is ISABELLE_FILL_TIMEOUT_S).",
    )
    FILL_MAX_TOTAL_S: float = Field(
        600.0,
        validation_alias=_P + "FILL_MAX_TOTAL_S",
        description="isabelle_fill_sorries' wall budget of the job (s; the server's default "
        "is ISABELLE_FILL_MAX_TOTAL_S).",
    )
    FILL_PATIENCE_S: float = Field(
        240.0,
        validation_alias=_P + "FILL_PATIENCE_S",
        description="How long (s) isabelle_fill_sorries waits before it returns the partial "
        "state with `continuing: true`; keep it at most the MCP client's tool timeout - 60.",
    )
    FILL_POLL_S: float = Field(
        3.0,
        validation_alias=_P + "FILL_POLL_S",
        description="How often (s) isabelle_fill_sorries polls the job (each poll touches the "
        "registry).",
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
        8849, validation_alias=_P + "PORT", description="The streamable-http transport's port."
    )

    @cached_property
    def SCRATCH_WAIT_TIMEOUT(self) -> float:  # pylint: disable=invalid-name
        """The scratch wait: the setting, else the attempt timeout + 60."""
        if self.SCRATCH_WAIT_TIMEOUT_CONFIGURED is not None:
            return self.SCRATCH_WAIT_TIMEOUT_CONFIGURED
        return self.ATTEMPT_TIMEOUT + 60.0

    @cached_property
    def GYM_URL(self) -> str:  # pylint: disable=invalid-name
        """The Pool Server URL under its earlier attribute name."""
        return self.SERVER_URL


Config = LspSettings()

"""The server's settings: one pydantic-settings model per group, read once from the
environment when this module is imported (the server's start).

Each field names its environment variable (``validation_alias``) and describes itself; the
descriptions are the documentation, and ``deploy/env_example.py`` writes ``.env.example`` from
them. A value the field's type does not accept stops the start with one error that names every
such setting, its value and what it accepts. A name no model declares is not read, so a
misspelt name is ignored.

The rules of the values: a boolean is pydantic's (``1``, ``true``, ``yes``, ``on``, ``t``,
``y`` or ``0``, ``false``, ``no``, ``off``, ``f``, ``n``, in any case); a number is pydantic's;
a setting the Scala gateway also reads takes the spelling the gateway reads (digits for a whole
number), so that both read the same value; a path is not empty; a list is a separated string.

A class constant beside the fields (``ClassVar``) is a fixed number, not a setting.
"""

import os
import re
import tomllib
from functools import cached_property
from typing import Annotated, Any, ClassVar, Dict, Final, Iterator, List, Optional, Tuple, TypeVar

from pydantic import AfterValidator, BeforeValidator, Field, ValidationError
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class _Settings(BaseSettings):
    """The base of the server's settings models: the environment only, names as written."""

    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")


# ---------------------------------------------------------------------------------------------
# The value kinds beyond pydantic's own types.

_WHOLE = re.compile(r"[+-]?[0-9]+")
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _gateway_whole(value: Any) -> Any:
    """The Scala gateway reads this setting itself (``toLongOption``): only digits with an
    optional sign; any other spelling would make it fall back to its own default."""
    if isinstance(value, str) and not _WHOLE.fullmatch(value):
        raise ValueError("a whole number in digits, as the Scala gateway reads it")
    return value


def _gateway_decimal(value: Any) -> Any:
    """The Scala gateway reads this setting itself (``toDoubleOption``): a plain decimal."""
    if isinstance(value, str) and not _DECIMAL.fullmatch(value):
        raise ValueError("a decimal number, as the Scala gateway reads it")
    return value


def _path(value: str) -> str:
    """A path setting: an empty one would read as the working directory."""
    if not value:
        raise ValueError("a path, not empty")
    return value


def _comma_list(value: Any) -> Any:
    """``a, b`` -> ``("a", "b")``: items stripped, empty items dropped."""
    if isinstance(value, str):
        return tuple(item.strip() for item in value.split(",") if item.strip())
    return value


#: A whole number the Scala gateway reads too.
GatewayWhole = Annotated[int, BeforeValidator(_gateway_whole)]
#: A path; not empty.
PathText = Annotated[str, AfterValidator(_path)]


# Host-aware defaults for the heap pool: the user's Isabelle data dir and this checkout. In the
# container (HOME=/root, the repository at /app) they are /root/.isabelle and /app, the
# isabelle_user_data volume and the repository mount; on a native host ~/.isabelle and the clone,
# so neither deployment needs an override (deploy/native_setup.sh relies on this).
_ISABELLE_USER_DIR: Final = os.path.join(os.path.expanduser("~"), ".isabelle")
_REPO_ROOT: Final = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)


def _default_roots() -> List[str]:
    return [_REPO_ROOT, _ISABELLE_USER_DIR]


def _heap_roots(value: Any) -> Any:
    """``/a:/b`` -> ``["/a", "/b"]``; empty items dropped; empty: the default roots. Each root
    is absolute: a heap ``project`` must be absolute, and a relative root would be read from
    the server's working directory."""
    if not isinstance(value, str):
        return value
    if not value:
        return _default_roots()
    roots = [root for root in value.split(":") if root]
    relative = [root for root in roots if not root.startswith("/")]
    if relative:
        raise ValueError(
            f"colon-separated absolute directories; not absolute: {', '.join(relative)}"
        )
    return roots


def _default_sledgehammer_slots() -> int:
    return max(1, min(8, (os.cpu_count() or 4) // 8))


def _release_version() -> str:
    """The release's version: ``[project] version`` of ``pyproject.toml``, its one source. The
    server runs from its checkout (it loads ``server/repl/`` at run time), so the file is beside
    it in the container, on a native install and in an editable install alike. An installed
    package's metadata is not read: the image installs no package, and an editable install's
    metadata keeps the version of its install until it is reinstalled."""
    with open(os.path.join(_REPO_ROOT, "pyproject.toml"), "rb") as f:
        return str(tomllib.load(f)["project"]["version"])


class API:
    VERSION: Final = _release_version()


# ---------------------------------------------------------------------------------------------
# The models.


class ServerSettings(_Settings):
    """SERVER: the pool, the mode, the API's address and the admin credential."""

    DEFAULT_POOL_SIZE: int = Field(
        24,
        validation_alias="ISABELLE_POOL_SIZE",
        json_schema_extra={"env_example": "3"},
        description="The largest number of sessions at once. Each session holds 1.5 to 4 GB "
        "(HOL-Analysis-scale at the top): the pool size times about 4 GB must fit under the "
        "container's memory limit, with room for one `isabelle build`. GET / reports it as "
        "`max_pool_size`.",
    )
    ENABLE_MEMORY_MANAGEMENT: bool = Field(
        True,
        validation_alias="ISABELLE_ENABLE_MEMORY_MANAGEMENT",
        description="The memory safety net: the admission rule, the relief of idle sessions "
        "and the memory facts (docs/MEMORY.md). false turns it off.",
    )
    ENABLE_CACHE: bool = Field(
        False,
        validation_alias="ISABELLE_ENABLE_CACHE",
        description="Reuse a session for the same import dependencies (experimental).",
    )
    INITIAL_SESSIONS: int = Field(
        3,
        validation_alias="ISABELLE_INITIAL_SESSIONS",
        json_schema_extra={"env_example": "0"},
        description="Sessions started at the server's start (0: the first request pays for "
        "its session).",
    )
    MAX_CACHE_SIZE: int = Field(
        1, validation_alias="ISABELLE_MAX_CACHE_SIZE", description="Cached sessions per import set."
    )
    SHOW_STATES: bool = Field(
        True,
        validation_alias="ISABELLE_SHOW_STATES",
        json_schema_extra={"env_example": "false"},
        description="Isabelle's proof-state messages in the answers (show_states). GET "
        ".../goals reads them: with false it answers empty goal lists. On, each command has "
        "one state message more, so small-step answers grow.",
    )
    ASCII_OUTPUT: bool = Field(
        True,
        validation_alias="ISABELLE_ASCII_OUTPUT",
        description="Write rendered output (goals, states, query results) in Isabelle's "
        "ASCII notation (\\<name>), mapped with Isabelle's own symbol table "
        "($ISABELLE_HOME/etc/symbols); false gives the Unicode symbols PIDE renders. "
        "Document text is never changed.",
    )
    DEFAULT_FIELD: str = Field(
        "HOL",
        validation_alias="ISABELLE_DEFAULT_FIELD",
        description="The session image of a new session that names none (HOL, HOL-Analysis, ...).",
    )
    ADMIN_TOKEN: str = Field(
        "",
        validation_alias="ISABELLE_ADMIN_TOKEN",
        repr=False,
        json_schema_extra={"env_example": ""},
        description="The admin credential, sent as X-Admin-Token: the admin console (/admin), "
        "GET /api/v1/admin/sessions (lease ids included), the force-close of unleased "
        "sessions and the heap pool's delete endpoints need it (heap builds do not). Empty: "
        "those endpoints are off. deploy/setup.sh generates one.",
    )
    ALLOW_ML_COMMANDS: bool = Field(
        True,
        validation_alias="ISABELLE_ALLOW_ML_COMMANDS",
        json_schema_extra={"env_example": "true"},
        description="The server's mode, reported as `ml_mode`. true, PERMISSIVE: client text "
        "may run ML as in Isabelle itself, so a theory can forge its verdict and any client "
        "can run code as the server's account; keep the API to its users (127.0.0.1, or "
        "ISABELLE_SERVER_UDS). false, STRICT, best effort with known holes (docs/ISSUES.md): "
        "ML, ML tactics and antiquotations, file IO, code_printing and axiomatization get 422 "
        "(server/app/strict/input_guards.py), and big-step also refuses sorry and other "
        "cheats, unnamed goals and oracles (strict_check.py).",
    )
    HOST: str = Field(
        "127.0.0.1",
        validation_alias="ISABELLE_SERVER_HOST",
        json_schema_extra={"env_example": "127.0.0.1"},
        description="The address the API listens on. 127.0.0.1: this machine only. "
        "docker-compose.yml sets 0.0.0.0 inside the container and publishes the port on the "
        "host's 127.0.0.1.",
    )
    CORS_ORIGINS: Annotated[Tuple[str, ...], NoDecode, BeforeValidator(_comma_list)] = Field(
        (),
        validation_alias="ISABELLE_CORS_ORIGINS",
        description="Browser origins that may call the API, comma-separated. None by default, "
        "so a page the user opens cannot drive the server; /admin is same-origin.",
    )
    PORT: int = Field(
        8000,
        validation_alias="ISABELLE_SERVER_PORT",
        json_schema_extra={"env_example": "8000"},
        description="The API's TCP port.",
    )
    UDS: str = Field(
        "",
        validation_alias="ISABELLE_SERVER_UDS",
        examples=["/run/ips/ips.sock"],
        description="A Unix socket to listen on instead of TCP (server/app/core/uds.py; "
        "docs/INSTALL_MANUAL.md): only accounts that can enter its directory reach the API. "
        "The directory must be the server account's own, mode 0750 (with the users' group, "
        "which ISABELLE_SERVER_UDS_GROUP sets at the start) or 0700. Empty: TCP. Clients: "
        "uds=, the MCP servers' ..._SERVER_UDS, or --uds.",
    )
    UDS_GROUP: str = Field(
        "",
        validation_alias="ISABELLE_SERVER_UDS_GROUP",
        examples=["ipsusers"],
        description="The group the socket's directory gets at the start.",
    )
    MAX_LEASE_AGE: int = Field(
        7200,
        validation_alias="ISABELLE_MAX_LEASE_AGE",
        description="Seconds after its last use before a leased session is closed. A "
        "thinking agent can be quiet for long; a dead MCP or agent process's sessions end at "
        "this bound.",
    )
    MAX_CONCURRENT_SLEDGEHAMMER: int = Field(
        default_factory=_default_sledgehammer_slots,
        validation_alias="ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER",
        examples=["4"],
        description="Sledgehammer slots: one fixed count for interactive /sledgehammer calls "
        "and fill_sorries steps, whatever the memory tier (automation/sledgehammer_slots.py). "
        "No new solver starts while a fresh reading says critical: fill steps park until it "
        "drops, interactive calls are refused (503). Each sledgehammer runs several provers "
        "at once, so too many at once can run the shared gateway JVM out of memory. Default: "
        "an eighth of the cores, at least 1 and at most 8.",
    )
    MAX_CONCURRENT_BIGSTEP_BUILDS: int = Field(
        1,
        validation_alias="ISABELLE_MAX_CONCURRENT_BIGSTEP_BUILDS",
        description="Concurrent `isabelle build` processes of big-step verification (POST "
        "/api/v1/sessions/bigstep). Not derived from the pool: each build is bounded only by "
        "ISABELLE_ML_MAXHEAP_MB, and all share one cgroup. Heap-pool builds have their own "
        "count, ISABELLE_MAX_CONCURRENT_BUILDS. Both kinds get 503 memory_pressure (retry: "
        "unknown) while a fresh reading refuses.",
    )
    DIAGNOSTIC_MAX_LEN: int = Field(
        4000,
        validation_alias="ISABELLE_DIAGNOSTIC_MAX_LEN",
        description="The longest command POST .../diagnostic accepts (characters).",
    )


class HeapSettings(_Settings):
    """HEAP POOL: verified per-project heaps (`isabelle build -b`), shared by the sessions of a
    task group."""

    STATE_DIR: PathText = Field(
        default_factory=lambda: os.path.join(_ISABELLE_USER_DIR, "heap_pool"),
        validation_alias="ISABELLE_HEAP_POOL_DIR",
        examples=["/root/.isabelle/heap_pool"],
        description="The heap pool's state directory (one JSON manifest per heap), under the "
        "Isabelle user directory (the isabelle_user_data volume in the container) so the "
        "manifests survive a restart. Default: ~/.isabelle/heap_pool.",
    )
    MAX_CONCURRENT_BUILDS: int = Field(
        1,
        validation_alias="ISABELLE_MAX_CONCURRENT_BUILDS",
        description="Concurrent heap-pool builds (POST /api/v1/heaps/build).",
    )
    BUILD_TIMEOUT_S: float = Field(
        3600.0,
        validation_alias="ISABELLE_HEAP_POOL_BUILD_TIMEOUT_S",
        description="Wall budget of one heap build (s).",
    )
    GC_IMAGES: bool = Field(
        True,
        validation_alias="ISABELLE_HEAP_POOL_GC_IMAGES",
        description="Remove the heap image and build logs of a deleted heap when no other "
        "pool entry uses its session name.",
    )
    ALLOWED_ROOTS: Annotated[List[str], NoDecode, BeforeValidator(_heap_roots)] = Field(
        default_factory=_default_roots,
        validation_alias="ISABELLE_HEAP_POOL_ALLOWED_ROOTS",
        examples=["/app:/root/.isabelle"],
        description="The directories under which a heap's `project` directory may lie, "
        "colon-separated absolute paths. `isabelle build -d <project>` runs whatever theories "
        "and ROOT lie there, so the operator chooses the set; any other project gets 422. "
        "Default: this checkout and ~/.isabelle (/app and /root/.isabelle in the container).",
    )

    #: The bound (s) on a heap build request's first memory check (it runs on the admission
    #: threads; a heap request has no timeout of its own): past it, 409 heap_busy, nothing built.
    ADMISSION_WAIT_S: ClassVar[float] = 30.0
    DEFAULT_TASK_GROUP: ClassVar[str] = "default"
    #: The heap pool's build: the component's `ips_build_heap`, Isabelle's `Build.build` of one
    #: session with its heap stored, with fixed arguments and without the user's preferences
    #: file; `-n` builds nothing and only checks that the session is current
    #: (server/repl/src/main/scala/repl/build/ips_build_heap.scala). Same name there.
    BUILD_TOOL: ClassVar[str] = "ips_build_heap"
    #: The bound (s) on one staleness check (`BUILD_TOOL -n`, one JVM) at a session start on a
    #: project heap: past it, 502 heap_check_failed, nothing started, the heap's status kept.
    CHECK_TIMEOUT_S: ClassVar[float] = 120.0
    #: Big-step's build: the component's `ips_process_theories`, Isabelle's `process_theories`
    #: with fixed arguments and without the user's preferences file: the theories as Isabelle's
    #: private `Draft` session (server/repl/src/main/scala/repl/build/ips_process_theories.scala).
    #: Same name there.
    PROCESS_THEORIES_TOOL: ClassVar[str] = "ips_process_theories"
    #: The component's tool that prints the theory names Isabelle resolves to a global theory
    #: (`Main`, `Pure`, ...): big-step refuses them as `theory_name`.
    GLOBAL_THEORIES_TOOL: ClassVar[str] = "ips_global_theories"


class ReplSettings(_Settings):
    """REPL AND PY4J GATEWAY: the budgets of the Python <-> Scala bridge."""

    SUBGOALS_TIMEOUT_S: GatewayWhole = Field(
        20,
        validation_alias="ISABELLE_REPL_SUBGOALS_TIMEOUT",
        description="Budget (s) of each overlay query (subgoals, in_proof, state), and of the "
        "probes after a report that Python passes to verify_chunk and PUT .../document. The "
        "Scala gateway reads it too.",
    )
    SETTLE_TIMEOUT_S: Annotated[float, BeforeValidator(_gateway_whole)] = Field(
        60.0,
        validation_alias="ISABELLE_REPL_SETTLE_TIMEOUT",
        examples=["60"],
        description="The settle wait (s) of a wait with no request timeout (a rollback). The "
        "Scala gateway reads it too (Repl_Session), in whole seconds.",
    )
    LOCAL_FACTS_TIMEOUT_S: GatewayWhole = Field(
        20,
        validation_alias="ISABELLE_REPL_LOCAL_FACTS_TIMEOUT",
        description="Budget (s) of the local-facts query. The Scala gateway reads it too.",
    )
    GLOBAL_FACTS_TIMEOUT_MIN: GatewayWhole = Field(
        5,
        validation_alias="ISABELLE_REPL_GLOBAL_FACTS_TIMEOUT_MINUTES",
        description="Budget (minutes) of the global-facts query. The Scala gateway reads it too.",
    )
    MEM_TIMEOUT_S: GatewayWhole = Field(
        5,
        validation_alias="ISABELLE_REPL_MEM_TIMEOUT",
        description="Budget (s) of a prover's memory reads: the gateway's wait for the "
        "prover's pid at its start (Scala Heap_Watch) and Python's reads of the pid and the "
        "heap (memory/session_memory.py). Small on purpose: they run in the request path.",
    )
    GATEWAY_POLL_INTERVAL: float = Field(
        0.1,
        validation_alias="ISABELLE_REPL_GATEWAY_POLL_INTERVAL",
        description="How often (s) the server polls a starting gateway JVM.",
    )
    GATEWAY_POLL_TIMEOUT: float = Field(
        20.0,
        validation_alias="ISABELLE_REPL_GATEWAY_POLL_TIMEOUT",
        description="How long (s) the server polls a starting gateway JVM.",
    )
    GATEWAY_TERMINATE_WAIT: float = Field(
        3.0,
        validation_alias="ISABELLE_REPL_GATEWAY_TERMINATE_WAIT",
        description="How long (s) the server waits for a terminated gateway JVM to exit "
        "before it kills it.",
    )
    BACKEND_EXIT_TIMEOUT: float = Field(
        120.0,
        validation_alias="ISABELLE_BACKEND_EXIT_TIMEOUT",
        description="How long (s) a session's close waits for the JVM's teardown: at least "
        "the JVM's own shutdown bound (ISABELLE_REPL_SHUTDOWN_WAIT, 120 s), since a second "
        "shutdown call waits that long and the teardown's bounded steps can take more than "
        "60 s.",
    )
    BACKEND_JOIN_TIMEOUT: float = Field(
        5.0,
        validation_alias="ISABELLE_BACKEND_JOIN_TIMEOUT",
        description="How long (s) a session's close waits for its worker thread.",
    )
    BACKEND_QUEUE_POLL: float = Field(
        0.1,
        validation_alias="ISABELLE_BACKEND_QUEUE_POLL",
        description="How often (s) a session's worker thread polls its queue.",
    )
    PY4J_READ_TIMEOUT: float = Field(
        900.0,
        validation_alias="ISABELLE_PY4J_READ_TIMEOUT",
        description="The socket read timeout (s) of every Py4J call. A caller that stops "
        "waiting leaves the worker thread blocked on the read, so a JVM that accepts but "
        "never answers would hold that thread forever, and every later job would queue "
        "behind it; this bound frees it with an error. It must exceed the slowest legitimate "
        "call. The gateway's start raises it, with a warning, to the value derived from the "
        "other budgets when below it (the largest budget, the request cap included, two "
        "probes, the grace and a 600 s margin: about 4250 s with the defaults).",
    )


class MemorySettings(_Settings):
    """MEMORY: the admission rule, the tiers, the fill job's budgets and the ML heap cap
    (docs/MEMORY.md)."""

    PRESSURE_THRESHOLD: float = Field(
        85.0,
        validation_alias="ISABELLE_MEMORY_PRESSURE_THRESHOLD",
        json_schema_extra={"env_example": "80.0"},
        description="Refuse new sessions and builds above this used percentage of the "
        "container's memory (the cgroup, else the host).",
    )
    MIN_AVAILABLE_MB: int = Field(
        512,
        validation_alias="ISABELLE_MEMORY_MIN_AVAILABLE_MB",
        description="Refuse them too below this much available memory (MB).",
    )
    FALLBACK_SYSTEM_MB: int = Field(
        4096,
        validation_alias="ISABELLE_MEMORY_FALLBACK_SYSTEM_MB",
        description="The memory limit (MB) assumed when neither the cgroup nor the host's "
        "MemTotal can be read.",
    )
    WARNING_THRESHOLD: float = Field(
        70.0,
        validation_alias="ISABELLE_MEMORY_WARNING_THRESHOLD",
        description="The tier reported as X-Memory-State on every answer: warning from this "
        "used percentage on (a label: only the sweep's interval follows it), critical once "
        "the admission rule refuses. Leased sessions are never evicted; clients are reminded "
        "at warning and critical.",
    )
    FACTS_LIST_CAP: int = Field(
        50,
        validation_alias="ISABELLE_MEMORY_FACTS_LIST_CAP",
        description="The most evictable or leased session rows in a memory 503 body and in "
        "GET /api/v1/memory.",
    )
    FILL_TIMEOUT_S: int = Field(
        30,
        validation_alias="ISABELLE_FILL_TIMEOUT_S",
        description="The fill_sorries job's default sledgehammer budget per sorry (s).",
    )
    FILL_MAX_TOTAL_S: float = Field(
        600.0,
        validation_alias="ISABELLE_FILL_MAX_TOTAL_S",
        description="The fill_sorries job's default wall budget (s), parking included; the "
        "rest is skipped.",
    )
    FILL_PARK_POLL_S: float = Field(
        5.0,
        validation_alias="ISABELLE_FILL_PARK_POLL_S",
        description="How often (s) a parked fill step reads the tier again.",
    )
    FILL_SAMPLE_S: float = Field(
        2.0,
        validation_alias="ISABELLE_FILL_SAMPLE_S",
        description="How often (s) a running fill step samples its solvers' memory.",
    )
    WARNING_SWEEP_INTERVAL_S: float = Field(
        10.0,
        validation_alias="ISABELLE_MEMORY_WARNING_SWEEP_INTERVAL_S",
        description="The sweep's interval (s) while the tier is warning or critical (else "
        "ISABELLE_CLEANUP_INTERVAL).",
    )
    ML_MAXHEAP_MB: int = Field(
        9216,
        validation_alias="ISABELLE_ML_MAXHEAP_MB",
        description="The hard ML heap cap (MB) of every poly process, a session's prover or "
        "an `isabelle build` child: server/repl/Admin/ensure_settings.sh writes it into the "
        "Isabelle user settings (Poly/ML --maxheap) at the container's start, and Poly/ML "
        "enforces it. The server reads it for its start-up capacity check only. Builds see a "
        "change at once, sessions after a restart.",
    )
    GATEWAY_UNCOMMIT_DELAY_S: int = Field(
        30,
        validation_alias="ISABELLE_GATEWAY_UNCOMMIT_DELAY_S",
        description="The gateway JVM's uncommit delay (s; ZGC's ZUncommitDelay, set in the "
        "gateway's own launch options): free heap pages go back to the system this long "
        "after the JVM's own GC frees them (the JDK's default is 300 s). The server never "
        "asks the JVM to collect.",
    )


class TimeoutSettings(_Settings):
    """TIMEOUTS: per-operation wall budgets (s)."""

    REQUEST_CAP_S: float = Field(
        3600.0,
        validation_alias="ISABELLE_REQUEST_TIMEOUT_CAP",
        description="The largest request `timeout` any request accepts (422 above it). The "
        "derived Py4J read timeout is built from it (gateway/backend_waits.py).",
    )
    COMMAND_DEFAULT_CONFIGURED: float = Field(
        30.0,
        validation_alias="ISABELLE_TIMEOUT_COMMAND",
        description="The default request `timeout`; above ISABELLE_REQUEST_TIMEOUT_CAP it is "
        "clamped to the cap, and the gateway's start logs the clamp.",
    )
    KEEP_MAX_S: float = Field(
        0.0,
        validation_alias="ISABELLE_KEEP_MAX_S",
        description="How long a run kept by an incremental PUT .../document (a sync that "
        "timed out) may go on before the sweep resets that session's document, leased or "
        "not; the session shows it as background_since meanwhile. 0: the request cap "
        "(ISABELLE_REQUEST_TIMEOUT_CAP).",
    )
    BACKEND_GRACE_S: float = Field(
        10.0,
        validation_alias="ISABELLE_TIMEOUT_BACKEND_GRACE",
        description="Added above a budget the JVM keeps (a step, a diagnostic) for Python's "
        "own wait, so the backend's own timeout answer always arrives first.",
    )
    BIGSTEP_DEFAULT_CONFIGURED: float = Field(
        300.0,
        validation_alias="ISABELLE_TIMEOUT_BIGSTEP",
        description="Big-step's default `timeout`, clamped to the cap as the command's.",
    )
    IDLE_DEFAULT: float = Field(
        300.0,
        validation_alias="ISABELLE_TIMEOUT_STATUS",
        description="The idle time (s) after which a session reads as idle in its status.",
    )
    PROOF_STATE: float = Field(
        30.0,
        validation_alias="ISABELLE_TIMEOUT_PROOF_STATE",
        description="Budget (s) of a proof-state or subgoals read.",
    )
    CHECKPOINT_SAVE: float = Field(
        30.0,
        validation_alias="ISABELLE_TIMEOUT_CHECKPOINT_SAVE",
        description="Budget (s) of a checkpoint's save.",
    )
    CHECKPOINT_RESTORE: float = Field(
        30.0,
        validation_alias="ISABELLE_TIMEOUT_CHECKPOINT_RESTORE",
        description="Budget (s) of a checkpoint's restore.",
    )
    CLEANUP_INTERVAL: int = Field(
        60,
        validation_alias="ISABELLE_CLEANUP_INTERVAL",
        description="Seconds between the background sweeps of the pool.",
    )
    SESSION_IDLE_TIMEOUT: int = Field(
        1800,
        validation_alias="ISABELLE_IDLE_TIMEOUT",
        description="Seconds before an idle session with no lease is closed.",
    )
    SESSION_CREATE: float = Field(
        600.0,
        validation_alias="ISABELLE_TIMEOUT_SESSION_CREATE",
        description="Wall budget (s) of creating a session's backend (acquire, create): a "
        "wedged gateway then fails the request with 503 instead of holding it while the Py4J "
        "read blocks. Keep it below ISABELLE_PY4J_READ_TIMEOUT.",
    )

    #: The largest sledgehammer budget a request accepts (interactive and fill, 1-300 s), and
    #: the fill probe's largest try0 / nitpick budgets: the request models and the backend wait
    #: table (backend_waits.jvm_budgets_s) read them from here.
    SLEDGEHAMMER_MAX_S: ClassVar[int] = 300
    FILL_TRY0_MAX_S: ClassVar[int] = 60
    FILL_NITPICK_MAX_S: ClassVar[int] = 120
    #: How much of a big-step request's timeout its own setup may use before the build starts.
    #: The setup without a wait (the cached table of global theories, hashes, cache and lock
    #: lookups, two memory admission reads) takes milliseconds; a loaded host adds scheduling
    #: delays of up to some hundred: 1 s covers them. A real wait (a build slot, the same text's
    #: build, the first read of the global theories) lasts seconds, as one `isabelle build`
    #: alone needs seconds to start. A build that times out after waits longer than this did
    #: not have its full time: 503 bigstep_time_cut, not the 200 "retry with a larger timeout".
    #: The allowance grows with the timeout: max(this, FRACTION x the timeout), so a 600 s
    #: build that waited 2 s for a slot counts as having had its full time and keeps its verdict.
    BIGSTEP_SETUP_ALLOWANCE_S: ClassVar[float] = 1.0
    BIGSTEP_SETUP_ALLOWANCE_FRACTION: ClassVar[float] = 0.05

    def model_post_init(self, context: Any) -> None:
        super().model_post_init(context)
        if not self.KEEP_MAX_S:
            self.KEEP_MAX_S = self.REQUEST_CAP_S

    @cached_property
    def COMMAND_DEFAULT(self) -> float:  # pylint: disable=invalid-name
        """The default request `timeout`, clamped to the cap: pydantic applies `le=` to sent
        values, not to defaults."""
        return min(self.COMMAND_DEFAULT_CONFIGURED, self.REQUEST_CAP_S)

    @cached_property
    def BIGSTEP_DEFAULT(self) -> float:  # pylint: disable=invalid-name
        """Big-step's default `timeout`, clamped to the cap."""
        return min(self.BIGSTEP_DEFAULT_CONFIGURED, self.REQUEST_CAP_S)


class LoggingSettings(_Settings):
    """LOGGING: the server's log and its request lines."""

    LOG_LEVEL: Annotated[str, AfterValidator(str.upper)] = Field(
        "INFO",
        validation_alias="ISABELLE_SERVER_LOG_LEVEL",
        description="The log level (DEBUG, INFO, WARNING, ERROR), any case.",
    )
    LOG_DIR: PathText = Field(
        "logs",
        validation_alias="ISABELLE_SERVER_LOG_DIR",
        description="The log directory, relative to the working directory or absolute; also "
        "the gateway JVM's logs and, through ensure_settings.sh, its GC logs.",
    )
    LOG_FILE: str = Field(
        "server.log",
        validation_alias="ISABELLE_SERVER_LOG_FILE",
        description="The server's log file in the log directory.",
    )
    MAX_LOG_SIZE_BYTES: int = Field(
        10 * 1024 * 1024,
        validation_alias="ISABELLE_SERVER_MAX_LOG_SIZE_BYTES",
        description="The size (bytes) at which the log file rotates.",
    )
    BACKUP_COUNT: int = Field(
        5,
        validation_alias="ISABELLE_SERVER_LOG_BACKUP_COUNT",
        description="Rotated log files kept.",
    )
    ENABLE_FILE_LOGGING: bool = Field(
        True,
        validation_alias="ISABELLE_SERVER_ENABLE_FILE_LOGGING",
        description="Write the log file (false: the console only).",
    )
    REQUEST_HEADER_NAME: str = Field(
        "X-Request-ID",
        validation_alias="ISABELLE_SERVER_REQUEST_ID_HEADER",
        description="The request-id header the server reads and answers with.",
    )
    COMMAND_PREVIEW_CHARS: int = Field(
        120,
        validation_alias="ISABELLE_SERVER_COMMAND_PREVIEW_CHARS",
        description="Characters of a command shown in a log line.",
    )
    THEORY_PREVIEW_CHARS: int = Field(
        160,
        validation_alias="ISABELLE_SERVER_THEORY_PREVIEW_CHARS",
        description="Characters of a theory text shown in a log line.",
    )


class GatewaySettings(_Settings):
    """SCALA GATEWAY: settings only the gateway JVM reads (Scala Repl_Settings, from its stdin
    message, which carries every ISABELLE_* variable). Declared here so the start checks them
    and .env.example lists them."""

    FATAL_ON_OOM: bool = Field(
        True,
        validation_alias="ISABELLE_GATEWAY_FATAL_ON_OOM",
        description="Replace a gateway JVM that runs out of memory (every session on it ends). "
        "false keeps it running, for diagnostics.",
    )
    PARALLEL_PROOFS: GatewayWhole = Field(
        2,
        validation_alias="ISABELLE_PARALLEL_PROOFS",
        description="Isabelle's parallel_proofs of each session: 0 checks proofs sequentially; any "
        "value above 0 forks proofs at every level, nested have/show bodies included (Isabelle "
        "maps 1 and 2 alike to its interactive level 3).",
    )
    SESSION_THREADS: GatewayWhole = Field(
        4,
        validation_alias="ISABELLE_SESSION_THREADS",
        description="Isabelle's `threads` of each session (the ML scheduler's workers follow "
        "it), capped so that concurrent sessions do not each take every core.",
    )
    SHUTDOWN_WAIT: GatewayWhole = Field(
        120,
        validation_alias="ISABELLE_REPL_SHUTDOWN_WAIT",
        description="How long (s) a second shutdown of the gateway's sessions waits for the first.",
    )
    TEARDOWN_STEP_WAIT: Annotated[float, BeforeValidator(_gateway_decimal)] = Field(
        10.0,
        validation_alias="ISABELLE_REPL_TEARDOWN_STEP_WAIT",
        description="Wall time (s) of each step of a session's teardown in the gateway.",
    )


class IsabelleSettings(_Settings):
    """ISABELLE: Isabelle's own settings, read from the server's environment."""

    HOME: Optional[PathText] = Field(
        None,
        validation_alias="ISABELLE_HOME",
        examples=["/opt/isabelle"],
        description="The Isabelle distribution: the server starts $ISABELLE_HOME/bin/isabelle, "
        "never a PATH lookup. Unset: /opt/isabelle (docker-compose.yml sets it); the reader of "
        "Isabelle's symbol table then also looks in /usr/local/isabelle and "
        "/home/isabelle/isabelle.",
    )


class RegularExp:
    THEORY_HEADER_RE = re.compile(r"(?ms)\btheory\b.+?\bimports\b.+?\bbegin\b")


# ---------------------------------------------------------------------------------------------
# The start: every model read once; every bad value named in one error.

#: What a value of each pydantic error type must be.
_ACCEPTS: Final[Dict[str, str]] = {
    "bool_parsing": "a boolean: 1, true, yes, on, t, y or 0, false, no, off, f, n (any case)",
    "int_parsing": "a whole number",
    "int_from_float": "a whole number",
    "float_parsing": "a number",
}


class SettingsError(ValueError):
    """A setting's value is not accepted: the server does not start."""


def _problems(exc: ValidationError) -> Iterator[str]:
    for err in exc.errors():
        if err["type"] == "default_factory_not_called":  # follows from another field's error
            continue
        name = err["loc"][0] if err["loc"] else "?"
        accepts = _ACCEPTS.get(err["type"]) or str(err.get("ctx", {}).get("error") or err["msg"])
        yield f"{name}={err['input']!r} is not accepted: {accepts}"


_S = TypeVar("_S", bound=_Settings)
_bad: List[str] = []


def _load(model: type[_S]) -> _S:
    """The model read from the environment; a bad value is noted for the one error below."""
    try:
        return model()
    except ValidationError as exc:
        _bad.extend(_problems(exc))
    placeholder: _S = model.model_construct()  # its defaults; the start stops below
    return placeholder


Server = _load(ServerSettings)
Heap = _load(HeapSettings)
Repl = _load(ReplSettings)
Memory = _load(MemorySettings)
Timeouts = _load(TimeoutSettings)
Logging = _load(LoggingSettings)
Gateway = _load(GatewaySettings)
Isabelle = _load(IsabelleSettings)

if _bad:
    raise SettingsError("the server does not start: " + "; ".join(_bad))

#: Every settings model, in the order .env.example lists them.
SETTINGS_MODELS: Final = (
    ServerSettings,
    HeapSettings,
    ReplSettings,
    MemorySettings,
    TimeoutSettings,
    LoggingSettings,
    GatewaySettings,
    IsabelleSettings,
)

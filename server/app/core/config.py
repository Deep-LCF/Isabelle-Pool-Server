import os
from typing import Final
import re


class API:
    VERSION: Final = "0.1.0"


class Server:
    DEFAULT_POOL_SIZE: Final = int(os.getenv("ISABELLE_POOL_SIZE", "24"))
    ENABLE_MEMORY_MANAGEMENT: Final = os.getenv("ISABELLE_ENABLE_MEMORY_MANAGEMENT", "true").lower() in {
        "1", "true", "yes", "on",
    }
    ENABLE_CACHE: Final = os.getenv("ISABELLE_ENABLE_CACHE", "false").lower() in {
        "1", "true", "yes", "on",
    }
    INITIAL_SESSIONS: Final = int(os.getenv("ISABELLE_INITIAL_SESSIONS", "3"))
    MAX_CACHE_SIZE: Final = int(os.getenv("ISABELLE_MAX_CACHE_SIZE", "1"))
    # Default true since Stage 2.2: goals_at_line (GET .../goals) REQUIRES state
    # messages, which only exist with show_states on. Trade-off: one state message
    # per command, so small-step output grows; the chunk-centric MCP is
    # verify_chunk-based (JSON status reports, not state text) so impact is small.
    # Set ISABELLE_SHOW_STATES=false to opt out (goals_at_line then returns empty
    # goal lists).
    SHOW_STATES: Final = os.getenv("ISABELLE_SHOW_STATES", "true").lower() in {
        "1", "true", "yes", "on",
    }
    # Rendered-output normalisation: the PIDE layer decodes \<...> escapes into
    # Unicode codepoints (the jEdit display convention), so goal/state/query
    # output arrives as UTF symbols while document source stays as-written.
    # normalise_for_isabelle maps rendered output back to \<name> ASCII notation
    # using Isabelle's OWN symbol table ($ISABELLE_HOME/etc/symbols), so the
    # mapping always matches the installed Isabelle version. Display-only —
    # document text is never touched. Set false to receive raw Unicode.
    ASCII_OUTPUT: Final = os.getenv("ISABELLE_ASCII_OUTPUT", "true").lower() in {
        "1", "true", "yes", "on",
    }
    DEFAULT_FIELD: Final = os.getenv("ISABELLE_DEFAULT_FIELD", "HOL")
    # Optional admin credential (off when empty): required as X-Admin-Token on
    # /api/v1/admin/* endpoints (full session listing incl. lease ids, used by
    # the admin console's force-close). The first and only credential on an
    # otherwise unauthenticated server — opt-in per the lease-leak fix.
    ADMIN_TOKEN: Final = os.getenv("ISABELLE_ADMIN_TOKEN", "")
    # The server's mode (owner MD0, 2026-11-16; SRV-32). true, the default, is the PERMISSIVE
    # mode: client Isar text may run ML, as in Isabelle itself, so a theory can forge its
    # verdict and any client can run code as the server's account (security comes from
    # isolation: an API limited to its users, no secrets in a prover's environment). false is
    # the STRICT mode, best effort with known holes (docs/ISSUES.md SRV-36, SRV-37; frozen, owner
    # 2026-11-19): server.app.core.input_guards refuses ML,
    # ML tactics and antiquotations, file IO, code_printing and axiomatization with 422, and
    # big-step refuses cheats, unnamed goals and oracles (strict_check.py). Responses report
    # the mode as `ml_mode` (MD2).
    ALLOW_ML_COMMANDS: Final = os.getenv("ISABELLE_ALLOW_ML_COMMANDS", "true").lower() in {
        "1", "true", "yes", "on",
    }
    # 127.0.0.1 by default (SRV-32, IR-17, owner O11): a fresh native install does not serve
    # its network; Docker sets 0.0.0.0 inside the container (docker-compose.yml).
    HOST: Final = os.getenv("ISABELLE_SERVER_HOST", "127.0.0.1")
    # Origins a browser may call the API from (comma-separated); none by default, so a page
    # the user opens cannot drive the server (SRV-32, O11). `/admin` is same-origin.
    CORS_ORIGINS: Final = tuple(o.strip() for o in os.getenv("ISABELLE_CORS_ORIGINS", "").split(",") if o.strip())
    PORT: Final = int(os.getenv("ISABELLE_SERVER_PORT", "8000"))
    # A Unix socket to listen on INSTEAD of TCP (SRV-32, owner O7 (b); server/app/core/uds.py).
    # Its directory must be the server account's own with mode 0750 (the users' group) or 0700;
    # UDS_GROUP, when set, gives the directory that group at the start. Empty: TCP.
    UDS: Final = os.getenv("ISABELLE_SERVER_UDS", "")
    UDS_GROUP: Final = os.getenv("ISABELLE_SERVER_UDS_GROUP", "")
    MAX_LEASE_AGE: Final = int(os.getenv("ISABELLE_MAX_LEASE_AGE", "7200")) # 2 hours
    # Bound concurrent sledgehammer (and other heavy ML) calls. sledgehammer is
    # itself a multi-prover parallel job; too many at once spikes memory and can
    # OOM-kill the shared gateway JVM. Defaults to an eighth of the cores, at least 1 and at most
    # 8 (fifth fix round B3, RV6-3: this comment said "half the cores").
    MAX_CONCURRENT_SLEDGEHAMMER: Final = int(
        os.getenv("ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER", str(max(1, min(8, (os.cpu_count() or 4) // 8))))
    )
    # Concurrent `isabelle build` processes for big-step verification
    # (POST /api/v1/sessions/bigstep). Used to be derived from the session pool
    # (pool_size // 2) with no memory consideration: with pool 6 that allowed
    # three builds, each bounded only by the ML heap cap, inside one cgroup.
    # Sibling knob for heap-pool builds: ISABELLE_MAX_CONCURRENT_BUILDS (Heap).
    MAX_CONCURRENT_BIGSTEP_BUILDS: Final = int(
        os.getenv("ISABELLE_MAX_CONCURRENT_BIGSTEP_BUILDS", "1")
    )


def _heap_env(name: str, default: str) -> str:
    """Heap-pool knob: `ISABELLE_HEAP_POOL_<name>`, falling back to the pre-rename
    `ISABELLE_HEAP_<name>` (renamed 2026-10-05 so nothing in our namespace shadows
    Isabelle's own ISABELLE_HEAPS family). Fallback is kept for one release."""
    new, old = f"ISABELLE_HEAP_POOL_{name}", f"ISABELLE_HEAP_{name}"
    if new in os.environ:
        return os.environ[new]
    if old in os.environ:
        import warnings
        warnings.warn(f"{old} is deprecated; use {new}", DeprecationWarning, stacklevel=2)
        return os.environ[old]
    return default


# Host-aware defaults for the heap pool: the user's Isabelle data dir and this
# checkout. In the container (HOME=/root, repo at /app) they evaluate to
# /root/.isabelle and /app — the isabelle_user_data volume and the repo mount —
# and on a native host to ~/.isabelle and the clone, so no .env overrides are
# needed for either deployment (deploy/native_setup.sh relies on this).
_ISABELLE_USER_DIR: Final = os.path.join(os.path.expanduser("~"), ".isabelle")
_REPO_ROOT: Final = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


class Heap:
    # Heap pool (Stage 3): verified per-project heaps built with
    # `isabelle build -b`, shareable by every session of the owning task group.
    # State dir lives under the Isabelle user dir (the isabelle_user_data
    # volume in the container) so manifests survive container restarts.
    STATE_DIR: Final = os.getenv("ISABELLE_HEAP_POOL_DIR", os.path.join(_ISABELLE_USER_DIR, "heap_pool"))
    MAX_CONCURRENT_BUILDS: Final = int(os.getenv("ISABELLE_MAX_CONCURRENT_BUILDS", "1"))
    BUILD_TIMEOUT_S: Final = float(_heap_env("BUILD_TIMEOUT_S", "3600"))
    # The bound on a heap build request's first memory check (it runs on the admission
    # threads; a heap request has no timeout of its own): past it, 409 heap_busy, nothing was
    # built (owner, round 2 decision 4 (b)).
    ADMISSION_WAIT_S: Final = 30.0
    DEFAULT_TASK_GROUP: Final = "default"
    # The Isabelle tool every server-run build uses (big-step, the heap pool): our
    # component's `ips_build`, Isabelle's `build` without the user's preferences file
    # (server/repl/src/main/scala/repl/ips_build.scala; REPL-33). Same name there.
    BUILD_TOOL: Final = "ips_build"
    # Our component's tool that prints the theory names Isabelle resolves to a global theory
    # (`Main`, `Pure`, ...): big-step refuses them as `theory_name` (IR-20, SRV-27).
    GLOBAL_THEORIES_TOOL: Final = "ips_global_theories"
    # Remove the on-disk heap image + build logs when a heap record is deleted
    # and no other pool entry references the same session name.
    GC_IMAGES: Final = _heap_env("GC_IMAGES", "true").lower() == "true"
    # Directories under which heap `project` dirs may live (colon-separated).
    # `isabelle build -d <project>` executes whatever theories/ROOT are there,
    # so the set is operator-chosen; anything else is 422. Default: this
    # checkout and the Isabelle user dir (/app and /root/.isabelle in the container).
    _roots_env = _heap_env("ALLOWED_ROOTS", "")
    ALLOWED_ROOTS: Final = (
        [r for r in _roots_env.split(":") if r] if _roots_env else [_REPO_ROOT, _ISABELLE_USER_DIR]
    )

class Repl:
    SUBGOALS_TIMEOUT_S: Final       = int(os.getenv("ISABELLE_REPL_SUBGOALS_TIMEOUT", "20"))
    # The rollback's settle wait (Scala Repl_Session.SETTLE_BUDGET_MS reads the same name).
    SETTLE_TIMEOUT_S: Final = float(os.getenv("ISABELLE_REPL_SETTLE_TIMEOUT", "60"))
    LOCAL_FACTS_TIMEOUT_S: Final    = int(os.getenv("ISABELLE_REPL_LOCAL_FACTS_TIMEOUT", "20"))
    GLOBAL_FACTS_TIMEOUT_MIN: Final = int(os.getenv("ISABELLE_REPL_GLOBAL_FACTS_TIMEOUT_MINUTES", "5"))
    # Memory probe (REPL.ML isabelle_pool_server_mem) budget; the Scala side
    # reads the same variable (Backend_Probes.MEM_BUDGET_MS). Small on purpose:
    # the probe runs in the request path after ordinary commands.
    MEM_TIMEOUT_S: Final = int(os.getenv("ISABELLE_REPL_MEM_TIMEOUT", "5"))

    GATEWAY_POLL_INTERVAL: Final    = float(os.getenv("ISABELLE_REPL_GATEWAY_POLL_INTERVAL", "0.1"))
    GATEWAY_POLL_TIMEOUT: Final     = float(os.getenv("ISABELLE_REPL_GATEWAY_POLL_TIMEOUT", "20.0"))
    GATEWAY_TERMINATE_WAIT: Final   = float(os.getenv("ISABELLE_REPL_GATEWAY_TERMINATE_WAIT", "3.0"))

    # >= the JVM's shutdown bound (ISABELLE_REPL_SHUTDOWN_WAIT, 120 s): a second shutdown
    # call waits that long, and the teardown's bounded steps can take longer than 60 s (D12).
    BACKEND_EXIT_TIMEOUT: Final     = float(os.getenv("ISABELLE_BACKEND_EXIT_TIMEOUT", "120.0"))
    BACKEND_JOIN_TIMEOUT: Final     = float(os.getenv("ISABELLE_BACKEND_JOIN_TIMEOUT", "5.0"))
    BACKEND_QUEUE_POLL: Final       = float(os.getenv("ISABELLE_BACKEND_QUEUE_POLL", "0.1"))

    # Socket-level read timeout for EVERY Py4J call. Caller-side
    # future.result(timeout=...) abandons a future but leaves the worker
    # thread blocked on the Py4J read — a wedged JVM (alive, accepts, never
    # answers) then pins that thread forever and every later job queues
    # behind it (the 2026-09-10 57-minute acquire hang). A generous bound
    # unblocks the thread with a proper exception. Must exceed the slowest
    # legitimate call (load_document under GC distress was ~500 s).
    PY4J_READ_TIMEOUT: Final        = float(os.getenv("ISABELLE_PY4J_READ_TIMEOUT", "900.0"))


class Memory:
    # Python/cgroup-based memory management (server-side). The pressure %, the
    # available-memory floor, and the host-memory fallback are read from the
    # container cgroup by server.app.services.memory_monitor.MemoryMonitor.
    PRESSURE_THRESHOLD: Final   = float(os.getenv("ISABELLE_MEMORY_PRESSURE_THRESHOLD", "85.0"))
    # 512 (was 256): matches .env.example and the documented deployments.
    MIN_AVAILABLE_MB: Final = int(os.getenv("ISABELLE_MEMORY_MIN_AVAILABLE_MB", "512"))
    FALLBACK_SYSTEM_MB: Final   = int(os.getenv("ISABELLE_MEMORY_FALLBACK_SYSTEM_MB", "4096"))
    # Run-time tiers (MemoryMonitor.state_for, reported as X-Memory-State on
    # every response): "warning" from this used-% on, "critical" once the
    # admission rule above refuses. Clients are REMINDED at warning/critical;
    # leased sessions are never evicted (owner decision D3).
    WARNING_THRESHOLD: Final = float(
        os.getenv("ISABELLE_MEMORY_WARNING_THRESHOLD", "70.0")
    )
    # The per-session memory probe runs at most once per session per interval.
    PROBE_MIN_INTERVAL_S: Final = float(
        os.getenv("ISABELLE_MEMORY_PROBE_MIN_INTERVAL_S", "15")
    )
    # Cap on the evictable / leased session lists in 503 bodies and /memory.
    FACTS_LIST_CAP: Final = int(os.getenv("ISABELLE_MEMORY_FACTS_LIST_CAP", "50"))
    # fill_sorries (plan 2026-10-18): per-sorry sledgehammer budget, wall bound of
    # one job (incl. time parked), how often a parked job re-checks the tier, and
    # how often a running step samples the ATP processes' memory.
    FILL_TIMEOUT_S: Final = int(os.getenv("ISABELLE_FILL_TIMEOUT_S", "30"))
    FILL_MAX_TOTAL_S: Final = float(os.getenv("ISABELLE_FILL_MAX_TOTAL_S", "600"))
    FILL_PARK_POLL_S: Final = float(os.getenv("ISABELLE_FILL_PARK_POLL_S", "5"))
    FILL_SAMPLE_S: Final = float(os.getenv("ISABELLE_FILL_SAMPLE_S", "2"))
    # Budget admission (batch 3): expected resident size of a NEW session by
    # Isabelle session/field ("HOL=2048,HOL-Analysis=4096"; unknown fields use
    # SESSION_ESTIMATE_MB), and of one `isabelle build` process. A create or
    # build is admitted only if used + reserved (in-flight creates and builds)
    # + estimate stays under the pressure threshold and the available floor.
    SESSION_ESTIMATES: Final = os.getenv(
        "ISABELLE_MEMORY_SESSION_ESTIMATES",
        "HOL=2048,HOL-Library=3072,HOL-Analysis=4096",
    )
    BUILD_ESTIMATE_MB: Final = int(
        os.getenv("ISABELLE_MEMORY_BUILD_ESTIMATE_MB", "4096")
    )
    # Sweep interval while the tier is warning/critical (the normal interval is
    # ISABELLE_CLEANUP_INTERVAL).
    WARNING_SWEEP_INTERVAL_S: Final = float(
        os.getenv("ISABELLE_MEMORY_WARNING_SWEEP_INTERVAL_S", "10")
    )
    # The heads ("|"-separated, case-sensitive) of an error message that mean the ML
    # runtime ran out of memory: a message counts only when its own first line begins with
    # one, never when a printed goal or term contains it (success_checker.classify_error_kind;
    # round 2 fixes A1).
    ERROR_PATTERNS: Final = tuple(
        p
        for p in os.getenv(
            "ISABELLE_MEMORY_ERROR_PATTERNS",
            "Out of memory|Run out of store|exception Size raised",
        ).split("|")
        if p
    )
    # Capacity sanity check at startup (server/app/services/memory_policy.py):
    # expected resident size of one session, the hard per-process ML heap cap
    # (the same ISABELLE_ML_MAXHEAP_MB the entrypoint writes into the Isabelle
    # user settings — read here for the check only; Python never enforces it)
    # and the gateway JVM's launcher-default heap (-Xmx4g, docs/ISSUES.md Bug 11).
    SESSION_ESTIMATE_MB: Final = int(
        os.getenv("ISABELLE_MEMORY_SESSION_ESTIMATE_MB", "2048")
    )
    ML_MAXHEAP_MB: Final = int(os.getenv("ISABELLE_ML_MAXHEAP_MB", "9216"))
    JVM_HEAP_MB: Final = 4096
    SERVER_START_RETRIES: Final = int(os.getenv("ISABELLE_SERVER_START_RETRIES", "5"))
    # The most the relief waits, after evicting one idle session, for that session's prover to
    # exit before reading the memory again (fifth fix round B1, MEM6-1; it was a fixed 2 s pause).
    # 10 s: a prover exits well within a second once its session stops, and the bound covers a
    # large heap's release on a loaded host while keeping a create's wait bounded; past it the
    # relief reads anyway, and the release ledger keeps the prover's RSS credited while it lives.
    EVICTION_SETTLE_S: Final    = float(os.getenv("ISABELLE_MEMORY_EVICTION_SETTLE_S", "10"))
    # A closed session's memory (its last RSS reading) counts as free for admission while its
    # prover process exists, at most this long (fifth fix round B1; the only bound where the
    # prover's liveness cannot be read).
    RELEASE_LEDGER_S: Final = float(os.getenv("ISABELLE_MEMORY_RELEASE_LEDGER_S", "20"))


class Timeouts:
    # The largest request `timeout` any request model accepts (422 above it; REPL-23, D11).
    # The derived Py4J read timeout is built from it (server/app/services/backend_waits.py).
    REQUEST_CAP_S: Final        = float(os.getenv("ISABELLE_REQUEST_TIMEOUT_CAP", "3600.0"))
    # The largest sledgehammer budget a request accepts (interactive and fill, 1-300 s), and
    # the fill probe's largest try0 / nitpick budgets: the request models and the backend wait
    # table (backend_waits.jvm_budgets_s, round 3 review IR-32) read them from here.
    SLEDGEHAMMER_MAX_S: Final   = 300
    FILL_TRY0_MAX_S: Final      = 60
    FILL_NITPICK_MAX_S: Final   = 120
    # The default request `timeout`. Pydantic applies `le=` to sent values, not to defaults,
    # so a configured default above the cap is clamped to it here (SRV-30); the gateway
    # start logs the clamp (backend_waits.effective_read_timeout_s).
    COMMAND_DEFAULT_CONFIGURED: Final = float(os.getenv("ISABELLE_TIMEOUT_COMMAND", "30.0"))
    COMMAND_DEFAULT: Final      = min(COMMAND_DEFAULT_CONFIGURED, REQUEST_CAP_S)
    # How long a run kept by an incremental document load may go on before the sweep resets
    # the document (SRV-23, B-23 C2). 0 means the default, the request cap (REVIEW_V3 R6).
    KEEP_MAX_S: Final           = float(os.getenv("ISABELLE_KEEP_MAX_S", "0")) or REQUEST_CAP_S
    # Added ABOVE a JVM-enforced wall budget (step / diagnostic) for the Python-side
    # future timeout, so the backend's own timeout result always arrives first.
    BACKEND_GRACE_S: Final      = float(os.getenv("ISABELLE_TIMEOUT_BACKEND_GRACE", "10.0"))
    # Big-step's default `timeout`, clamped to the cap like COMMAND_DEFAULT (isolation B9, P3).
    BIGSTEP_DEFAULT_CONFIGURED: Final = float(os.getenv("ISABELLE_TIMEOUT_BIGSTEP", "300.0"))
    BIGSTEP_DEFAULT: Final      = min(BIGSTEP_DEFAULT_CONFIGURED, REQUEST_CAP_S)
    # How much of a big-step request's timeout its own setup may use before the build starts
    # (owner Q2 = (c), isolation round 2 B3). The setup without a wait (the cached table of
    # global theories, hashes, cache and lock lookups, two memory admission reads) takes
    # milliseconds, a loaded host adds scheduling delays of up to some hundred: 1 s covers them.
    # A real wait (a build slot, the same text's build, the first read of the global theories)
    # lasts seconds, as one `isabelle build` alone needs seconds to start. A build that times
    # out after waits longer than this did not have its full time: 503 bigstep_time_cut, not
    # the 200 "retry with a larger timeout". The allowance grows with the timeout (owner, round 2
    # decision 2 (b)): max(this, FRACTION x the timeout), so a 600 s build that waited 2 s for a
    # slot had its full time in the owner's sense and keeps its verdict.
    BIGSTEP_SETUP_ALLOWANCE_S: Final = 1.0
    BIGSTEP_SETUP_ALLOWANCE_FRACTION: Final = 0.05
    IDLE_DEFAULT: Final       = float(os.getenv("ISABELLE_TIMEOUT_STATUS", "300.0"))
    PROOF_STATE: Final          = float(os.getenv("ISABELLE_TIMEOUT_PROOF_STATE", "30.0"))
    CHECKPOINT_SAVE: Final      = float(os.getenv("ISABELLE_TIMEOUT_CHECKPOINT_SAVE", "30.0"))
    CHECKPOINT_RESTORE: Final   = float(os.getenv("ISABELLE_TIMEOUT_CHECKPOINT_RESTORE", "30.0"))
    CLEANUP_INTERVAL: Final     = int(os.getenv("ISABELLE_CLEANUP_INTERVAL", "60"))
    SESSION_IDLE_TIMEOUT: Final = int(os.getenv("ISABELLE_IDLE_TIMEOUT", "1800"))
    # Wall budget for creating a session's backend (acquire/create). Without
    # it a wedged gateway holds the request for as long as the Py4J read
    # blocks (2026-09-10: 57-minute hung acquire). Must stay below
    # Repl.PY4J_READ_TIMEOUT so the client gets the clean timeout error.
    SESSION_CREATE: Final       = float(os.getenv("ISABELLE_TIMEOUT_SESSION_CREATE", "600.0"))

class RegularExp:
    IMPORT_RE = re.compile(r'(?ms)\bimports\b(?P<imports>.*?)\bbegin\b')
    IMPORT_TOKEN_RE = re.compile(r'"[^"]+"|[A-Za-z_][A-Za-z0-9_./-]*')
    THEORY_RE = re.compile(r'(?ms)^[ \t]*theory\s+(?:"([^"\n]+)"|([A-Za-z0-9_\'.-]+))')
    THEORY_HEADER_RE = re.compile(r'(?ms)\btheory\b.+?\bimports\b.+?\bbegin\b')


class Logging:
    LOG_LEVEL: Final = os.getenv("ISABELLE_SERVER_LOG_LEVEL", "INFO").upper()
    LOG_DIR: Final = os.getenv("ISABELLE_SERVER_LOG_DIR", "logs")
    LOG_FILE: Final = os.getenv("ISABELLE_SERVER_LOG_FILE", "server.log")
    MAX_LOG_SIZE_BYTES: Final = int(
        os.getenv("ISABELLE_SERVER_MAX_LOG_SIZE_BYTES", str(10 * 1024 * 1024))
    )
    BACKUP_COUNT: Final = int(os.getenv("ISABELLE_SERVER_LOG_BACKUP_COUNT", "5"))
    ENABLE_FILE_LOGGING: Final = os.getenv("ISABELLE_SERVER_ENABLE_FILE_LOGGING", "true").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    REQUEST_HEADER_NAME: Final = os.getenv("ISABELLE_SERVER_REQUEST_ID_HEADER", "X-Request-ID")
    COMMAND_PREVIEW_CHARS: Final = int(os.getenv("ISABELLE_SERVER_COMMAND_PREVIEW_CHARS", "120"))
    THEORY_PREVIEW_CHARS: Final = int(os.getenv("ISABELLE_SERVER_THEORY_PREVIEW_CHARS", "160"))

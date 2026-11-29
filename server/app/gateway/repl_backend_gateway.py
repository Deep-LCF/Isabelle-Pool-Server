"""Utilities associated with the process that runs the Scala REPL gateway."""

import concurrent.futures
import json
import os
import secrets
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Optional, Protocol, cast

import py4j
import py4j.java_collections
from py4j.java_gateway import GatewayParameters, JavaGateway

from server.app.core import isabelle_env
from server.app.core.config import Logging, Memory, Repl
from server.app.core.logging import get_logger
from server.app.core import process_tree

logger = get_logger(__name__)

# Locate the Scala gateway source RELATIVE TO THIS FILE (server/app/gateway/ → server/repl),
# never via a hard-coded /app/repl: it must keep working wherever the repo is mounted.
REPL_ROOT = Path(__file__).resolve().parents[2] / "repl"
repl_gateway_path = (
    REPL_ROOT / "src" / "main" / "scala" / "repl" / "gateway" / "repl_backend_gateway.scala"
)
isabelle_executable = Path(isabelle_env.isabelle_executable())

# The per-start Py4J auth token and IPS's settings reach the gateway JVM as one JSON line
# on its stdin (Scala `Repl_Settings`):
# never argv (visible to every account through ps), never an environment variable (the
# prover would expand it through `$VAR`), never a log.


#: Environment variable that marks every process of one gateway (see terminate).
GATEWAY_MARK_KEY = "ISABELLE_POOL_GATEWAY_MARK"


def _gateway_log_dir() -> Path:
    d = Path(Logging.LOG_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d


EnvStateID = int


class Outputs(Protocol):
    """Protocol for separated outputs from the Scala backend."""

    def output(self) -> str: ...
    def error(self) -> str: ...


class ReplResult(Protocol):
    # pylint: disable=missing-docstring
    """Protocol for results from the Scala backend."""

    def separated_output(self) -> Outputs: ...
    def total_output(self) -> str: ...
    def messages_json(self) -> str: ...
    def statuses_json(self) -> str: ...
    def in_node(self) -> bool: ...
    def inserted(self) -> bool: ...
    def timed_out(self) -> bool: ...


# pylint: disable=missing-docstring
class ReplBackend(Protocol):
    """Protocol matching the Scala ``repl.ReplBackend`` class.

    Every public method on the Scala side should have an entry here so that
    static type checkers can catch interface drift early; the sync is enforced by
    tests/gateway/test_backend_protocol.py.
    """

    # --- lifecycle (backend_lifecycle.scala) ---
    def current_thy_name_string(self) -> str: ...
    def enter_thy(self, input_thy_name: str) -> ReplResult: ...
    # a theory header read by Isabelle's Thy_Header, the gateway entry's stateless call
    # reached through this backend (it reads no session); JSON
    def read_theory_header(self, text: str) -> str: ...
    def reset(self) -> ReplResult: ...
    def exit(self) -> None: ...
    def is_session_valid(self) -> bool: ...
    def recreate_session_if_needed(self) -> None: ...

    # --- probes (backend_probes.scala) ---
    def open_subgoals(self) -> py4j.java_collections.JavaList[str]: ...
    def in_proof(self) -> bool: ...
    def local_facts(self) -> py4j.java_collections.JavaList[str]: ...
    def global_facts(self, limit: int) -> py4j.java_collections.JavaList[str]: ...
    def sledgehammer(self, timeout_s: int) -> py4j.java_collections.JavaList[str]: ...
    # The prover's memory as Isabelle reports it (Scala Heap_Watch): its latest runtime
    # statistics, "key=value" per line with age_ms ("" before the first post), and its pid,
    # asked once at its start ("" when unknown). Reads in the JVM, no prover worker.
    def ml_heap(self) -> str: ...
    def ml_pid(self) -> str: ...
    def session_phase(self) -> str: ...
    # Isabelle's record of how the prover ended: the return code of its Terminated phase,
    # waiting up to wait_ms for it (-1 while it runs), and Isabelle's words for a code.
    def prover_return_code(self, wait_ms: int) -> int: ...
    def return_code_text(self, rc: int) -> str: ...
    # Poly/ML's out-of-store lines on the prover's stderr since an epoch-ms time,
    # "<ms>\t<line>" per line; a list read in the JVM.
    def store_lines_since(self, since_ms: int) -> str: ...
    def uncovered_imports(self, session_theories: str, requested: str) -> str: ...

    def get_proof_state(self) -> ReplResult: ...
    def probe_transient(self, isar_string: str, wall_budget_ms: int) -> ReplResult: ...
    # find_theorems / find_consts as Isabelle's query operations: an overlay, no edit
    def find_query(self, isar_string: str, wall_budget_ms: int) -> ReplResult: ...
    def get_source(self) -> ReplResult: ...
    # every command of the node settled within the budget (the kept-run sweep asks)
    def node_settled(self, budget_ms: int) -> bool: ...
    # the strict door and the oracle walk around a step (strict_steps.py)
    def strict_before(self, text: str, strict: bool, token: str, budget_ms: int) -> str: ...
    def strict_after(self, strict: bool, door: str, token: str, budget_ms: int) -> str: ...
    # Isabelle's record of every fact the theory stores (the fill job's final check); JSON
    def fact_records(self, budget_ms: int) -> str: ...

    # --- chunk ops (backend_chunk_ops.scala) ---
    # step: wall-bounded; on budget expiry the inserted command is ROLLED BACK
    # (transactional, like verify_chunk) and the result carries a timeout error; with
    # rollback_failed (the strict mode) a failed step is rolled back too.
    def step(self, isar_string: str, wall_budget_ms: int, rollback_failed: bool) -> ReplResult: ...
    def verify_chunk(self, isar_string: str, wall_budget_ms: int, probe_budget_ms: int) -> str: ...
    def rollback(self) -> ReplResult: ...
    def seal_document_load(self) -> ReplResult: ...
    def save_state(self) -> EnvStateID: ...
    def restore_state(self, state_id: EnvStateID) -> bool: ...

    # --- file ops (backend_file_ops.scala) ---
    def step_chunk_report(
        self, isar_string: str, wall_budget_ms: int, probe_state: bool, probe_budget_ms: int
    ) -> str: ...
    def sync_document(
        self, text: str, wall_budget_ms: int, probe_state: bool, probe_budget_ms: int
    ) -> str: ...
    def command_at_line(self, line: int) -> str: ...
    def goals_at_line(self, line: int) -> str: ...
    def hover_at(self, line: int, col: int) -> str: ...
    def definition_at(self, line: int, col: int) -> str: ...
    def sledgehammer_at(self, line: int, subgoal: int, timeout_s: int) -> str: ...
    # fill_sorries: host = the command with report index `index`; JSON with subgoals.
    # every fact resting on sorry is sledgehammer's `del:` (IPS_Sorry_Check.sorry_fact_override).
    def sledgehammer_at_command(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self, index: int, subgoal: int, timeout_s: int, max_proofs: int, provers: str
    ) -> str: ...
    # The same with isar_proofs on: a structured proof when the one-liner fails.
    def sledgehammer_at_command_isar(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self, index: int, subgoal: int, timeout_s: int, max_proofs: int, provers: str
    ) -> str: ...
    # fill_sorries' probe before the hammer (try0, goal shape, nitpick); JSON.
    def fill_probe_at_command(
        self, index: int, subgoal: int, try0_s: int, nitpick_s: int
    ) -> str: ...
    # fill_sorries' check of a found proof: the lemmas resting on sorry it uses; JSON.
    def fill_check_at_command(self, index: int, text: str, check_s: int) -> str: ...


class ReplBackendGatewayEntry(Protocol):
    """The Scala ``object ReplBackendGateway`` as Python calls it. Every
    parameter is listed, since Scala defaults never reach Py4J; the drift test compares
    this with the object's public methods (tests/gateway/test_backend_protocol.py)."""

    def alive(self) -> bool: ...
    def fatal_error(self) -> str: ...
    def get_repl_backend_tagged(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        tag: str,
        show_states: bool,
        enable_cache: bool,
        max_cache_size: int,
        initial_thys: py4j.java_collections.JavaList[str],
        field: str,
        session_dirs: py4j.java_collections.JavaList[str],
    ) -> ReplBackend: ...
    def close_backend(self, tag: str) -> bool: ...
    # a theory header read by Isabelle's Thy_Header (no session); JSON
    def read_theory_header(self, text: str) -> str: ...
    def reap_fence(self) -> int: ...
    def reap_backends(
        self, live: py4j.java_collections.JavaList[str], fence: int
    ) -> py4j.java_collections.JavaList[str]: ...
    def registered_backends(self) -> py4j.java_collections.JavaList[str]: ...


def gateway_jvm_options(log_dir: Path) -> "list[str]":
    """IPS's own launch options of the gateway JVM (``isabelle scala`` passes each ``-J`` option
    to the JVM): its GC log (``ISABELLE_TOOL_JAVA_OPTIONS``, where ``ensure_settings.sh`` puts the
    other JVMs' GC logs, does not reach it) and ZGC's uncommit delay
    (``ISABELLE_GATEWAY_UNCOMMIT_DELAY_S``), so the heap the JVM frees itself goes back to the OS
    soon. IPS never asks the JVM to collect (``docs/MEMORY.md``, "No GC lever")."""
    return [
        f"-J-XX:ZUncommitDelay={max(1, int(Memory.GATEWAY_UNCOMMIT_DELAY_S))}",
        f"-J-Xlog:gc*:file={log_dir.resolve()}/gateway-jvm-gc.log:time,uptime,level,tags:"
        "filecount=3,filesize=10M",
    ]


def exit_cause(rc: Optional[int]) -> str:
    """The words for a gateway JVM process that ended with ``rc`` (``Popen.returncode``: a
    negative code is the signal that killed it; 137 is 128 + 9 from the launcher's shell). A kill
    names no sender: the kill rule's OOM-kill count says whether the kernel recorded one
    (``memory.prover_judge``)."""
    if rc is not None and rc < 0:
        return f"the gateway JVM was killed by signal {-rc}"
    if rc == 137:
        return "the gateway JVM exited with code 137 (killed by signal 9)"
    return f"the gateway JVM exited with code {rc}"


class ReplBackendGatewayProcess:
    """
    Class to manage an instance of the Scala REPL gateway process.
    """

    # Configurable via subclass or monkey-patch; avoids hardcoded magic numbers.
    POLL_INTERVAL: float = Repl.GATEWAY_POLL_INTERVAL
    POLL_TIMEOUT: float = Repl.GATEWAY_POLL_TIMEOUT
    TERMINATE_WAIT: float = Repl.GATEWAY_TERMINATE_WAIT

    #: Why the last liveness check judged the gateway dead (``is_alive``), in the server's
    #: words; None while it is alive. Every session the replacement ends is told this.
    death_cause: Optional[str] = None
    death_memory: bool = False  # the JVM's own record says it ran out of memory (fatal_error)
    death_killed: bool = False  # its process was killed by signal 9

    def __init__(self, read_timeout: Optional[float] = None) -> None:
        """``read_timeout``: the Py4J read timeout (s); the server passes the value derived
        from its budgets (backend_waits.effective_read_timeout_s)."""
        # pylint: disable=consider-using-with, subprocess-popen-preexec-fn
        log_dir = _gateway_log_dir()
        # JVM stderr goes straight to a durable append log; JVM stdout is
        # pumped there too once the Py4J port line has been consumed. This
        # survives server restarts (unlike the server's own stdout file).
        self._jvm_log = open(  # noqa: SIM115 — lives as long as the process
            log_dir / "gateway-jvm.log", "a", buffering=1, encoding="utf-8"
        )
        token = secrets.token_urlsafe(32)  # fresh at every start
        # Every process this gateway starts inherits the marker (provers too,
        # also after the JVM died and init adopted them): terminate() finds and
        # ends them by it, without the JVM and without trusting recorded pids.
        self.marker = uuid.uuid4().hex
        logger.info(
            "isabelle children inherit only %s; withheld from them: %s",
            ", ".join(isabelle_env.OS_BASICS),
            ", ".join(isabelle_env.withheld_names()),
        )
        self.process = subprocess.Popen(
            [isabelle_executable, "scala", *gateway_jvm_options(log_dir), str(repl_gateway_path)],
            env=isabelle_env.child_env({GATEWAY_MARK_KEY: self.marker}),
            stdin=subprocess.PIPE,  # the token and the settings, read once at start
            # Isabelle uses many child processes, so we start a new process group
            preexec_fn=os.setsid,
            # Port number will be passed via stdout
            stdout=subprocess.PIPE,
            stderr=self._jvm_log,
            text=True,
        )
        message = json.dumps({"token": token, "settings": isabelle_env.ips_settings()})
        try:
            if self.process.stdin is not None:
                self.process.stdin.write(message + "\n")
                self.process.stdin.close()
        except (BrokenPipeError, OSError) as exc:
            raise RuntimeError("the gateway JVM exited before it read its settings") from exc
        if self.process.stdout is None:
            raise RuntimeError("Scala REPL gateway process failed to start (stdout is None).")
        try:
            # never ended as a prover's tree (process_tree.tree_root / kill_trees)
            self._pgid: Optional[int] = os.getpgid(self.process.pid)
            process_tree.protect_group(self._pgid)
        except OSError:
            self._pgid = None
        port = int(self.process.stdout.readline().strip())
        # Keep the pipe open and pump the JVM's remaining stdout into the
        # durable log — closing it here (the old behavior) silently discarded
        # everything the JVM printed after startup.
        threading.Thread(
            target=self._pump_stdout,
            args=(self.process.stdout,),
            name="gateway-jvm-stdout-pump",
            daemon=True,
        ).start()
        self.process.stdout = None
        self.gateway = JavaGateway(
            gateway_parameters=GatewayParameters(
                port=port, read_timeout=read_timeout or Repl.PY4J_READ_TIMEOUT, auth_token=token
            )
        )

    @property
    def entry(self) -> ReplBackendGatewayEntry:
        """The one typed handle to the Scala ``object ReplBackendGateway``."""
        return cast(ReplBackendGatewayEntry, self.gateway.jvm.repl.ReplBackendGateway)

    def _pump_stdout(self, stream) -> None:
        try:
            for line in stream:
                self._jvm_log.write(line)
        except (ValueError, OSError):
            pass  # stream closed during shutdown

    def has_terminated(self) -> bool:
        """Check if the Scala REPL gateway process has terminated."""
        return self.process.poll() is not None

    #: Seconds the wedge probe may take before the gateway counts as dead.
    PROBE_TIMEOUT: float = 5.0

    def is_alive(self) -> bool:
        """Functional liveness: process up AND the gateway answers the wedge
        probe (a JVM can be alive with its Event_Timer
        dead, which process liveness alone cannot see).

        The probe is bounded: a JVM that never answers counts as dead. Any
        error (including an older gateway lacking the ``alive`` method) reads
        as not-alive, so recovery replaces the gateway with one that has it.
        """
        if self.has_terminated():
            logger.error(
                "gateway JVM terminated exit_code=%s (see logs/gateway-jvm.log "
                "and gateway-jvm-gc.log for the cause)",
                self.process.returncode,
            )
            self.death_cause = exit_cause(self.process.returncode)
            self.death_memory, self.death_killed = False, self.process.returncode in (-9, 137)
            return False
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            future = pool.submit(self.entry.alive)
            alive = bool(future.result(timeout=self.PROBE_TIMEOUT))
            if not alive:
                # Why: a thread died of an OutOfMemoryError (the JVM marks itself
                # dead), or the Event_Timer is wedged. Bounded like the probe.
                try:
                    reason = pool.submit(self.entry.fatal_error).result(timeout=self.PROBE_TIMEOUT)
                except Exception:
                    reason = ""
                logger.error(
                    "gateway liveness probe answered false: %s",
                    reason or "Event_Timer wedged",
                )
                self.death_cause = (
                    f"the gateway JVM ran out of memory ({str(reason)[:300]})"
                    if reason
                    else "the gateway answered its liveness probe false (its Event_Timer is wedged)"
                )
                self.death_memory, self.death_killed = bool(reason), False
            else:
                self.death_cause, self.death_memory, self.death_killed = None, False, False
            return alive
        except Exception as e:
            logger.warning("gateway liveness probe failed: %s: %s", type(e).__name__, e)
            self.death_cause = (
                f"the gateway did not answer its liveness probe within "
                f"{self.PROBE_TIMEOUT:g} s ({type(e).__name__})"
            )
            self.death_memory, self.death_killed = False, False
            return False
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------
    # Generic polling helper of the factory call.
    # ------------------------------------------------------------------

    def _poll_gateway(self, method_name: str, *args) -> ReplBackend:
        """Call a factory method on the Scala ``ReplBackendGateway`` object,
        retrying on ``Py4JNetworkError`` until the gateway is ready.

        Parameters
        ----------
        method_name : name of the static method on ``repl.ReplBackendGateway``
        *args : positional arguments forwarded to the Scala method
        """
        start_time = time.time()
        while time.time() - start_time < self.POLL_TIMEOUT:
            if self.has_terminated():
                raise RuntimeError("Scala REPL gateway process has terminated.")
            try:
                factory = getattr(self.entry, method_name)
                # Py4J proxies are untyped; the Protocol states the contract
                # (tests/gateway/test_backend_protocol.py keeps it in sync with Scala).
                return cast(ReplBackend, factory(*args))
            except py4j.protocol.Py4JNetworkError:
                time.sleep(self.POLL_INTERVAL)
        raise RuntimeError(
            f"Failed to call ReplBackendGateway.{method_name} within {self.POLL_TIMEOUT}s."
        )

    # ------------------------------------------------------------------
    # The factory — its signature matches the Scala gateway exactly
    # (repl/src/main/scala/repl/repl_backend_gateway.scala).
    #
    # Tagged backends (repl_backend_gateway.scala, "Tagged backends and the
    # reaper"): the server tags each backend with its session id, so a backend it
    # gave up on, or no longer holds, can be stopped without a handle to it.
    # ------------------------------------------------------------------

    def get_repl_backend_tagged(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        tag: str,
        show_states: bool,
        enable_cache: bool,
        max_cache_size: int,
        initial_thys: "py4j.java_collections.JavaList[str]",
        field: str,
        session_dirs: "py4j.java_collections.JavaList[str]",
    ) -> ReplBackend:
        return self._poll_gateway(
            "get_repl_backend_tagged",
            tag,
            show_states,
            enable_cache,
            max_cache_size,
            initial_thys,
            field,
            session_dirs,
        )

    def close_backend(self, tag: str) -> bool:
        """Stop (in the JVM, in the background) the backend tagged ``tag``."""
        return bool(self.entry.close_backend(tag))

    def reap_fence(self) -> int:
        return int(self.entry.reap_fence())

    def read_theory_header(self, text: str) -> str:
        """Isabelle's read of a theory header (``Thy_Header``), as the gateway's JSON: no
        session, no document."""
        return str(self.entry.read_theory_header(text))

    def reap_backends(self, live: "list[str]", fence: int) -> "list[str]":
        """Stop every tagged backend registered at or before ``fence`` whose tag
        is not in ``live``; returns the tags stopped."""
        java_live = self.gateway.jvm.java.util.ArrayList()
        for tag in live:
            java_live.add(tag)
        reaped = self.entry.reap_backends(java_live, fence)
        return [str(t) for t in reaped]

    def _signal_group(self, sig: int) -> None:
        """Send ``sig`` to the gateway's whole process group.

        The gateway is started with ``preexec_fn=os.setsid`` so that the
        ``isabelle scala`` launcher and the JVM it spawns live in one process
        group. Signalling only ``self.process`` reaches the launcher shell but
        leaves the JVM grandchild orphaned (reparented to init), which leaks a
        multi-GB heap on every shutdown. The provers are NOT in this group:
        Isabelle starts each ML process with ``setsid`` in a group of its own,
        so they outlive a killed JVM unless something reaps them.
        """
        try:
            pgid = os.getpgid(self.process.pid)
        except (ProcessLookupError, OSError):
            pgid = None
        if pgid is not None:
            try:
                os.killpg(pgid, sig)
                return
            except (ProcessLookupError, OSError):
                pass
        # Fallback: group already gone or getpgid failed — signal the process.
        try:
            self.process.send_signal(sig)
        except (ProcessLookupError, OSError, ValueError):
            pass

    def terminate(self) -> None:
        """Gracefully terminate the Scala REPL gateway and all its children.

        Sends SIGTERM to the gateway process group, waits up to
        ``TERMINATE_WAIT`` for a clean exit, then SIGKILLs the group as a
        backstop so no orphaned JVM/Isabelle processes survive.
        """
        # Step 1: Shutdown Py4J gateway (tells Scala we're done).
        try:
            self.gateway.shutdown()
            print("Gateway shutdown initiated")
        except Exception as e:
            print(f"Gateway shutdown warning: {e}")

        # Step 2: Give Isabelle time to cleanup threads gracefully.
        time.sleep(0.5)

        # Step 3: SIGTERM the whole process group (not just the launcher shell).
        self._signal_group(signal.SIGTERM)
        print("Terminate signal sent to gateway process group")

        # Step 4: Wait for graceful shutdown.
        wait_start_time = time.time()
        while time.time() - wait_start_time < self.TERMINATE_WAIT:
            if self.process.poll() is not None:
                print(f"Gateway leader exited after {time.time() - wait_start_time:.2f}s")
                break
            time.sleep(0.1)
        else:
            print(f"Gateway leader did not exit after {self.TERMINATE_WAIT}s")

        # Step 5: SIGKILL the group unconditionally as a backstop. If the group
        # already exited this is a no-op (ESRCH is swallowed); if the JVM
        # grandchild outlived its launcher, this reaps it instead of leaking it.
        self._signal_group(signal.SIGKILL)
        try:
            self.process.wait(timeout=2)
        except Exception:
            pass
        # Step 6: end the prover trees that outlived the JVM. They are in their
        # own process groups (bash_process calls setsid), so the group signals
        # above do not reach them, and once the JVM is gone (killed here, or
        # OOM-killed before recovery) init has adopted them: they are found by
        # the marker every process of this gateway inherited.
        # The gateway's group is gone (killed above): it no longer needs protection.
        pgid = getattr(self, "_pgid", None)
        if pgid is not None:
            process_tree.unprotect_group(pgid)
        marker = getattr(self, "marker", None)
        left = process_tree.marked(GATEWAY_MARK_KEY, marker) if marker else []
        survivors = process_tree.kill_trees(left, grace=self.TERMINATE_WAIT)
        if survivors:
            logger.warning("ended %d process(es) left behind by the gateway JVM", len(survivors))
        print("Gateway process group terminated")

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import signal
import tempfile
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import (Any, AsyncIterator, Awaitable, Callable, Dict, FrozenSet, List, Optional,
                    Sequence, Tuple)

from server.app.core.logging import get_logger
from server.app.core.isabelle_env import child_env, isabelle_executable
from server.app.core.config import Heap, Server, Timeouts
from server.app.errors import BigStepBusy, BigStepTimeCut, BuildKilled, TheoryNameRefused
from server.app.smallstep.internal_models import BigStepExecuteResult
from server.app.strict import strict_check
from server.app.memory import oom_ranking
from server.app.memory.build_memory import build_kill
from server.app.errors import ERROR_KIND_MEMORY
from server.app.core import process_tree

try:
    from server.app.smallstep.unicode_normaliser import normalise_for_isabelle
except ImportError:
    normalise_for_isabelle = None


logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Safety net: strip transient ML_val commands. The state probes (subgoals /
# facts / sledgehammer) are overlay queries and never touch the document, so
# this only guards text a client assembled from older sessions, whose probes
# were `ML_val` inserts that could leak into a saved proof. Harmless no-ops in
# jEdit, but `isabelle build` rejects them.
# ---------------------------------------------------------------------------
_MLVAL_RE = re.compile(r'^ML_val\b.*\n?', flags=re.MULTILINE)


def _strip_mlval(text: str) -> str:
    return _MLVAL_RE.sub("", text)


# ---------------------------------------------------------------------------
# Killing an `isabelle build`. `isabelle` is a shell wrapper around a JVM
# (`isabelle.Isabelle_Tool build`) that in turn runs Poly/ML; our stdout and
# stderr pipes are inherited by all three. A kill of the wrapper alone leaves
# the JVM and Poly/ML holding the pipes: communicate() never sees EOF, and the
# handler keeps the bigstep semaphore (default 1) for ever, so every later
# POST /api/v1/sessions/bigstep waits for it until its own budget runs out (409 bigstep_busy).
# So builds start in their own session (process group) and are killed as a
# group, with a bounded reap. The build's Poly/ML process is not in that group:
# Isabelle starts it through `bash_process`, which calls setsid (process_tree.py),
# so a group kill alone would leave it running a looping proof after the "timed
# out" answer. Each build carries a marker in its environment, inherited by every
# descendant, and the kill ends every process that carries it.
# ---------------------------------------------------------------------------
BUILD_MARK_KEY = "IPS_BUILD_MARK"


def build_env() -> Tuple[Dict[str, str], str]:
    """A build's environment (``child_env``) with a fresh marker, and the marker: pass both to
    ``kill_build_tree`` so a timeout ends the build's processes in other sessions too."""
    mark = uuid.uuid4().hex
    return child_env({BUILD_MARK_KEY: mark}), mark


async def kill_build_tree(proc: asyncio.subprocess.Process, mark: Optional[str] = None,
                          reap_timeout: float = 30.0) -> None:
    """SIGKILL the build's whole process group, then every process carrying its ``mark``
    (its Poly/ML process lives in a session of its own), then reap it with a bounded wait.

    Requires the process to have been started with ``start_new_session=True`` (its pid is
    then its pgid; ``killpg`` on the pid still reaches the group after the leader was reaped).
    A reap that still times out is logged and abandoned rather than awaited for ever."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    if mark:
        left = await asyncio.to_thread(process_tree.marked, BUILD_MARK_KEY, mark)
        if left:
            logger.warning("isabelle build: ending %d process(es) outside its group: %s", len(left), left)
            await asyncio.to_thread(process_tree.kill_trees, left, grace=1.0)
    try:
        await asyncio.wait_for(proc.communicate(), timeout=reap_timeout)
    except asyncio.TimeoutError:
        logger.warning(
            "isabelle build pid=%s still holds its pipes %.0fs after SIGKILL; abandoning it",
            proc.pid, reap_timeout,
        )


def normalize_theories(theories: Optional[List[str]]) -> List[str]:
    if not theories:
        return []
    out: List[str] = []
    for t in theories:
        if t is None:
            continue
        s = str(t).strip()
        if s:
            out.append(s)
    return sorted(set(out))


def build_dependency_key(field: str, theories: Optional[List[str]]) -> str:
    deps = normalize_theories(theories)
    raw = f"{field}::{'|'.join(deps)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def stable_theory_hash(field: str, dependency_key: str, theory_text: str) -> str:
    raw = f"{field}::{dependency_key}::{theory_text}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def write_root(
    root_path: Path,
    session_name: str,
    parent_session: str,
    theory_name: str,
    extra_theories: Sequence[str] = (),
) -> None:
    # a second line behind the request model: nothing interpolated may close a quote
    for name, value in (("session", session_name), ("parent", parent_session), ("theory", theory_name),
                        *(("theory", x) for x in extra_theories)):
        if '"' in value or "\n" in value:
            raise ValueError(f"refusing a ROOT whose {name} name contains a quote or newline")
    theories = "".join(f'\n    "{name}"' for name in (theory_name, *extra_theories))
    root_text = f'''session "{session_name}" = "{parent_session}" +
  options [document = false, browser_info = false]
  theories{theories}
'''
    root_path.write_text(root_text, encoding="utf-8")


# ---------------------------------------------------------------------------
# Global theory names. A `theory_name` such as `Main` makes
# the session's `theories "Main"` resolve to the library's global theory: the submitted file
# is never read and the build succeeds (live, both modes). Isabelle's own table of them comes
# from our component's tool, read once per server process; never a list of ours.
# ---------------------------------------------------------------------------
_GLOBAL_THEORIES: Optional[FrozenSet[str]] = None
GLOBAL_THEORIES_TIMEOUT_S = 120.0


async def global_theories(isabelle_bin: str) -> FrozenSet[str]:
    """The names Isabelle resolves to a global theory (``isabelle ips_global_theories``,
    ``Sessions.Structure.global_theories``), cached. Raises RuntimeError when the tool fails;
    big-step then vouches for nothing."""
    global _GLOBAL_THEORIES  # pylint: disable=global-statement
    if _GLOBAL_THEORIES is not None:
        return _GLOBAL_THEORIES
    env, mark = build_env()
    proc = await asyncio.create_subprocess_exec(
        isabelle_bin, Heap.GLOBAL_THEORIES_TOOL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=env, start_new_session=True)
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=GLOBAL_THEORIES_TIMEOUT_S)
    except asyncio.TimeoutError:
        await kill_build_tree(proc, mark)
        raise RuntimeError(f"isabelle {Heap.GLOBAL_THEORIES_TOOL} did not answer in "
                           f"{GLOBAL_THEORIES_TIMEOUT_S:.0f} s") from None
    names = frozenset(line.strip() for line in out_b.decode("utf-8", "replace").splitlines()
                      if line.strip())
    if proc.returncode != 0 or not names:
        raise RuntimeError(f"isabelle {Heap.GLOBAL_THEORIES_TOOL} failed (exit "
                           f"{proc.returncode}): {err_b.decode('utf-8', 'replace')[-300:]}")
    _GLOBAL_THEORIES = names
    return names


def build_mode() -> str:
    """Big-step's ``mode``: the build, named with the server's mode."""
    return "build_permissive" if Server.ALLOW_ML_COMMANDS else "build_strict"


# The successes the cache keeps, least recently used out first (a few KiB per distinct text:
# unbounded, it would grow with every text).
CACHE_SIZE = 1024


_BUSY_WHY = {
    "lock": "the same text's build, sent before it, still ran (when that build succeeds, a "
            "retry reads its result)",
    "slot": "every big-step build slot stayed in use",
    "start": "the waits and checks before the build used all of it",
    "memory": "the memory admission check (is there room for another build?) did not finish "
              "in time",
}


def _busy(why: str, timeout: float) -> BigStepBusy:
    if why == "memory":  # a memory answer: no wait advised
        return BigStepBusy(f"this request's timeout ({timeout:.1f} s) ran out before its build "
                           f"could start: {_BUSY_WHY[why]}; nothing was built. Whether a retry "
                           "helps is unknown: GET /api/v1/memory shows the server's memory",
                           memory=True)
    return BigStepBusy(f"this request's timeout ({timeout:.1f} s) ran out before its build could "
                       f"start: {_BUSY_WHY[why]}; nothing was built: retry later, or with a "
                       "larger timeout")


def setup_allowance(budget: float) -> float:
    """How long a request's waits may take before its build counts as cut short: the larger of
    ``Timeouts.BIGSTEP_SETUP_ALLOWANCE_S`` and ``BIGSTEP_SETUP_ALLOWANCE_FRACTION`` of its
    timeout."""
    return max(Timeouts.BIGSTEP_SETUP_ALLOWANCE_S,
               Timeouts.BIGSTEP_SETUP_ALLOWANCE_FRACTION * budget)


def _time_cut(ran: float, waited: float, budget: float) -> BigStepTimeCut:
    """A build that timed out after waits longer than the setup allowance: it did not have its
    full time, so the timeout is the server's, not a verdict."""
    return BigStepTimeCut(
        f"isabelle build ran {ran:.1f} s and timed out, but the waits before it started took "
        f"{waited:.1f} s of the request's timeout ({budget:.1f} s: a build slot, the same text's "
        "earlier build, the memory admission, Isabelle's global-theory table), more than the "
        f"{setup_allowance(budget):g} s the waits may take (the larger of "
        f"{Timeouts.BIGSTEP_SETUP_ALLOWANCE_S:g} s and "
        f"{Timeouts.BIGSTEP_SETUP_ALLOWANCE_FRACTION:.0%} of the timeout): the build did "
        "not have its full time; nothing was verified and this is no verdict on the text; "
        "whether a retry helps is unknown (the waits come from other requests): the caller "
        "decides", build_s=ran, waited_s=waited, timeout_s=budget)


async def _wait_until(acquire: Callable[[], Awaitable[Any]], deadline: float, timeout: float,
                      why: str) -> None:
    """``acquire()`` within the request's ``deadline`` (``time.monotonic``), else ``BigStepBusy``:
    the waits count in a big-step request's timeout."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise _busy(why, timeout)
    try:
        await asyncio.wait_for(acquire(), left)
    except asyncio.TimeoutError:
        raise _busy(why, timeout) from None


async def _admit_until(admit: Callable[[float], Awaitable[None]], deadline: float,
                       timeout: float) -> None:
    """The memory admission check with what is left of the request's ``deadline``: ``admit``
    bounds its own waits by it (``build_admit(within=…)``) and raises ``asyncio.TimeoutError``
    past it, which answers ``BigStepBusy`` naming the check. Not ``wait_for(admit(), …)``: a
    wrapping task would return to this one only after the next admission had started, and that
    check would not count this build."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise _busy("memory", timeout)
    try:
        await admit(left)
    except asyncio.TimeoutError:
        raise _busy("memory", timeout) from None


class BuildVerifier:
    def __init__(
        self,
        *,
        isabelle_bin: Optional[str] = None,
        max_concurrent_builds: int = 4,
        build_jobs_per_request: int = 1,
        temp_parent: Optional[Path] = None,
        cache_size: Optional[int] = None,
        oom_kills: Optional[Callable[[], Optional[int]]] = None,
    ) -> None:
        self.isabelle_bin = isabelle_bin or isabelle_executable()  # like the gateway, not PATH
        # the container's OOM-kill count (None where it cannot be read), read at a build's start
        # and end: the kill rule (build_memory.build_kill); none given, no count to compare
        self.oom_kills = oom_kills
        self.build_jobs_per_request = build_jobs_per_request
        self.temp_parent = temp_parent
        self.max_concurrent_builds = max_concurrent_builds
        self._sem = asyncio.Semaphore(max_concurrent_builds)
        # Builds currently running `isabelle build` (memory facts payload).
        self.inflight = 0
        self.cache_size = CACHE_SIZE if cache_size is None else cache_size
        self._cache: "OrderedDict[str, BigStepExecuteResult]" = OrderedDict()
        # One lock per key while a request for it runs, with the count of its holders and
        # waiters: the last one out removes it, so the map holds only requests in flight.
        self._locks: Dict[str, Tuple[asyncio.Lock, List[int]]] = {}

    def _oom_count(self) -> Optional[int]:
        """The container's OOM-kill count now, or None. A cgroup file read, which waits on no
        disk, so it runs in the event loop: a worker thread could wait behind session operations
        at the build's start."""
        if self.oom_kills is None:
            return None
        try:
            got = self.oom_kills()
        except Exception:  # pylint: disable=broad-exception-caught
            return None
        return got if isinstance(got, int) else None

    def _cached(self, key: str) -> Optional[BigStepExecuteResult]:
        """A cached success for ``key`` (now the most recently used), served with no build time."""
        hit = self._cache.get(key)
        if hit is None:
            return None
        self._cache.move_to_end(key)
        return hit.model_copy(update={"execution_time": 0.0})

    def _remember(self, key: str, result: BigStepExecuteResult) -> None:
        self._cache[key] = result
        self._cache.move_to_end(key)
        while len(self._cache) > max(0, self.cache_size):
            self._cache.popitem(last=False)

    async def verify(
        self,
        *,
        theory_name: str,
        theory_text: str,
        dependencies: Optional[List[str]] = None,
        field: Optional[str],
        timeout: float,
        admit: Optional[Callable[[float], Awaitable[None]]] = None,
    ) -> BigStepExecuteResult:
        """Verify ``theory_text``; ``admit`` (the memory gate) is awaited only on
        a cache miss, right before a build process would start — an already
        verified theory is served from the cache even under memory pressure.

        ``timeout`` is the whole request's budget: the waits for the same
        text's earlier request and for a build slot count in it, and the build gets what they
        leave. A wait that uses it up raises ``BigStepBusy`` (409; nothing was built). A build
        that times out after waits longer than ``setup_allowance(budget)`` raises
        ``BigStepTimeCut`` (503: it did not have its full time); after shorter waits
        it answers the timeout (``retry: larger_timeout``).
        ``admit`` runs before the slot wait (no queueing when there is no room now) and again
        once the slot is held (the room may be gone after the queue), each time given the
        seconds left of the timeout, which it keeps; the build
        is counted in ``inflight`` right after that second check, with no await between, so the
        next check counts it."""
        deadline = time.monotonic() + timeout
        try:
            reserved = await global_theories(self.isabelle_bin)
        except RuntimeError as exc:
            logger.error("big-step cannot read Isabelle's global theories: %s", exc)
            return BigStepExecuteResult(
                success=False, execution_time=0.0, mode=build_mode(), theory_verified=False,
                error=f"cannot check theory_name against Isabelle's global theories ({exc}); "
                      "nothing was checked, so this is no verdict on the text: retry later",
                error_kind="check_unavailable", retry="safe")
        if theory_name in reserved:
            raise TheoryNameRefused(
                f"theory_name {theory_name!r} is the name of one of Isabelle's global theories: "
                "the build would check the library's theory, not the submitted text; choose "
                "another name")
        parent_session = (field or "HOL").strip() or "HOL"
        # big-step reads no header: the cache key holds the text, and Isabelle's build refuses
        # a theory whose header names another theory than its file ("Bad theory name")
        dependency_key = build_dependency_key(parent_session, normalize_theories(dependencies))
        # the verdict depends on the mode (the strict check runs only when strict) and on the
        # name the text must declare (Isabelle's build checks it; a hit must not skip that
        # check), so the key does too;
        # the field is in it as the parent session
        mode = "permissive" if Server.ALLOW_ML_COMMANDS else "strict"
        theory_hash = stable_theory_hash(
            parent_session, f"{dependency_key}|{mode}|{theory_name}", theory_text)

        cached = self._cached(theory_hash)
        if cached is not None:
            return cached

        async with self._key_lock(theory_hash, deadline, timeout):
            cached = self._cached(theory_hash)
            if cached is not None:
                return cached

            if admit is not None:
                await _admit_until(admit, deadline, timeout)
            async with self._slot(deadline, timeout):
                if admit is not None:
                    await _admit_until(admit, deadline, timeout)  # again, slot held
                left = deadline - time.monotonic()
                if left <= 0:
                    raise _busy("start", timeout)
                self.inflight += 1  # no await since the check: the next one counts this build
                try:
                    result = await self._run_build(
                        theory_name=theory_name,
                        theory_text=theory_text,
                        parent_session=parent_session,
                        dependency_key=dependency_key,
                        timeout=left,
                        budget=timeout,
                    )
                finally:
                    self.inflight -= 1

            if result.success:
                self._remember(theory_hash, result)
            return result

    @contextlib.asynccontextmanager
    async def _key_lock(self, key: str, deadline: float, timeout: float) -> AsyncIterator[None]:
        """One request per key at a time (the second one of a text waits and then reads the
        cache), the wait bounded by the request's ``deadline``. The lock is removed when its
        last holder or waiter leaves."""
        lock, users = self._locks.setdefault(key, (asyncio.Lock(), [0]))
        users[0] += 1
        try:
            await _wait_until(lock.acquire, deadline, timeout, "lock")
            try:
                yield
            finally:
                lock.release()
        finally:
            users[0] -= 1
            if users[0] == 0:
                self._locks.pop(key, None)

    @contextlib.asynccontextmanager
    async def _slot(self, deadline: float, timeout: float) -> AsyncIterator[None]:
        """A build slot (``max_concurrent_builds``), the wait bounded by ``deadline``."""
        await _wait_until(self._sem.acquire, deadline, timeout, "slot")
        try:
            yield
        finally:
            self._sem.release()

    async def _run_build(
        self,
        *,
        theory_name: str,
        theory_text: str,
        parent_session: str,
        dependency_key: str,
        timeout: float,
        budget: Optional[float] = None,
    ) -> BigStepExecuteResult:
        """Build within ``timeout``: what the request's ``budget`` left after its waits."""
        start = time.perf_counter()

        temp_ctx = tempfile.TemporaryDirectory(
            prefix="isabelle-build-server-",
            dir=str(self.temp_parent) if self.temp_parent else None,
        )

        try:
            temp_dir = Path(temp_ctx.name)
            # Normalise Unicode symbols → Isabelle \<name> escapes before writing to disk.
            # Strip transient ML_val commands that may have leaked from probes
            normalised = _strip_mlval(theory_text)
            try:
                if normalise_for_isabelle is not None:
                    normalised = normalise_for_isabelle(normalised)
                    if normalised != theory_text:
                        logger.info("unicode_normaliser: symbols were normalised (input=%d output=%d chars)",
                                    len(theory_text), len(normalised))
            except Exception:
                logger.exception("unicode_normaliser failed — using raw theory text")
            thy_file = (temp_dir / f"{theory_name}.thy").resolve()
            if thy_file.parent != temp_dir.resolve():  # never outside its directory
                raise ValueError(f"theory_name {theory_name!r} leaves the build directory")
            thy_file.write_text(normalised, encoding="utf-8")

            session_name = f"Build_{dependency_key[:10]}_{hashlib.sha256(theory_text.encode()).hexdigest()[:10]}"
            # strict mode: the server's check theory joins the session; permissive mode: a
            # plain isabelle build with its own verdict
            strict = not Server.ALLOW_ML_COMMANDS
            extra = ([strict_check.write_check_theory(temp_dir, session_name, theory_name)]
                     if strict else [])
            write_root(
                temp_dir / "ROOT",
                session_name=session_name,
                parent_session=parent_session,
                theory_name=theory_name,
                extra_theories=extra,
            )

            cmd = [
                self.isabelle_bin,
                Heap.BUILD_TOOL,  # ips_build: Isabelle's build without the preferences file
                "-D",
                str(temp_dir),
                "-j",
                str(self.build_jobs_per_request),
                "-o",
                "document=false",
                "-o",
                "browser_info=false",
                session_name,
            ]

            logger.info("running isabelle build session=%s parent_session=%s", session_name, parent_session)
            env, mark = build_env()       # no secret to expand through `$VAR`; marked
            oom_before = self._oom_count()  # the kill rule's count at the build's start
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                start_new_session=True,   # its own process group: see kill_build_tree
            )
            oom_ranking.mark_build(proc)  # 900, inherited by its JVM and Poly/ML

            try:
                stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            except asyncio.TimeoutError:
                logger.warning("isabelle build session=%s timed out after %.0fs; killing its process group",
                               session_name, timeout)
                ran = time.perf_counter() - start
                await kill_build_tree(proc, mark)
                waited = (budget or timeout) - timeout
                if budget and waited > setup_allowance(budget):
                    raise _time_cut(ran, waited, budget)  # not its full time
                spent = (f" (the request's timeout is {budget:.1f}s; {waited:.1f}s of it went "
                         "before the build started, waiting for a build slot or the same "
                         "text's earlier build)" if budget and waited >= 0.05 else "")
                return BigStepExecuteResult(
                    success=False,
                    error=f"isabelle build timed out after {timeout:.1f}s{spent}; nothing was "
                          "verified: retry with a larger timeout", retry="larger_timeout",
                    execution_time=time.perf_counter() - start,
                    mode=build_mode(),
                    theory_verified=False,
                )

            stdout = stdout_b.decode("utf-8", errors="replace")
            stderr = stderr_b.decode("utf-8", errors="replace")
            ok = proc.returncode == 0

            # the kill rule: the build tool's exit code and the OOM-kill count, never the log
            oom_after = None if ok else self._oom_count()
            kill = None if ok else build_kill(proc.returncode, oom_before, oom_after)
            if kill is not None:
                logger.warning("isabelle build session=%s was killed by signal 9 (exit %s); the "
                               "OOM-kill count %s at its start, %s at its end", session_name,
                               proc.returncode, oom_before, oom_after)
            if kill is not None and not kill.memory:  # no verdict, and no memory error either
                raise BuildKilled(f"a big-step build did not finish: {kill.text}; nothing was "
                                  "verified or kept, and this is no verdict on the text. Whether "
                                  "a retry helps is unknown: the caller decides")
            if kill is not None:  # no verdict on the text: the route's memory 503
                return BigStepExecuteResult(
                    success=False, output=(stdout[-4000:] or None), error=kill.text,
                    error_kind=ERROR_KIND_MEMORY, execution_time=time.perf_counter() - start,
                    mode=build_mode(), theory_verified=False)
            checked = None if ok else strict_check.check_error(
                stdout + "\n" + stderr, extra[0] if extra else "", theory_name)
            return BigStepExecuteResult(
                success=ok,
                output=(stdout[-4000:] or None),
                error=None if ok else (
                    checked or stderr[-4000:] or stdout[-4000:]
                    or f"isabelle build failed with exit code {proc.returncode}"
                ),
                execution_time=time.perf_counter() - start,
                mode=build_mode(),
                theory_verified=ok,
            )
        finally:
            temp_ctx.cleanup()

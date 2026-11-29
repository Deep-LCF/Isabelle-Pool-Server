"""The memory round's removal gate (design (B), 2026-11-25): no product file and no current doc
names a mechanism, setting or field the round removed (the suspension, the GC pass and the JVM step,
the size estimates and the plan's arithmetic, the slots' tier shrinking and second refusal, the
overlay heap probe; the fix round: the message classifier for memory; the prover-death round: the
death answer's many builders, the kill rule that read a bare kill by signal 9 as memory, and the
prototype's option toggles). History stays where it belongs: docs/ISSUES.md, its archive
docs/ISSUES_ARCHIVE.md, docs/MOVED_PATHS.md and the round's records are not scanned; neither are
the tests, which name the removed names to assert that they are gone.

Two lists: the hand list below (the earlier rounds' names, the prototype's names that never were
in a commit, and a short list of removed wordings), and the list derived from the prover-death
round's own deletions (``removed_names_derived.json``, written by ``removed_gate.py derive`` from
git; its residual is stated in ``removed_gate.py``)."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Iterator, List, Tuple

from tests.repo import removed_gate

ROOT = Path(__file__).resolve().parents[2]


DERIVED = json.loads(
    (Path(__file__).parent / "removed_names_derived.json").read_text(encoding="utf-8")
)


REMOVED = [
    # ② the GC lever
    "memory_gc",
    "held_off",
    "jvm_step",
    "jvm_facts",
    "jvm_release",
    "jvm_memory",
    "Jvm_Memory",
    "full_gc",
    "last_gc_at",
    "gc_freed_mb",
    # ① the suspension
    "memory_suspension",
    "suspend_all",
    "Suspension",
    "SUSPENSION_MARK",
    "SUSPENDED_TEXT",
    "claim_adds",
    "AddingSession",
    "adding_in_request",
    "post_stopped",
    "suspension_facts",
    "on_memory_error",
    "memory_critical",
    "MEMORY_CRITICAL",
    "NOT_CHECKED_CRITICAL",
    # ③ the estimates and the plan's arithmetic
    "SESSION_ESTIMATES_MB",
    "estimate_session_mb",
    "_parse_estimates",
    "reserved_bytes",
    "session_budget_bytes",
    "admits_session",
    "headroom_bytes",
    "headroom_mb",
    "reserved_mb",
    "relief_order",
    "close_planned",
    "JVM_HEAP_MB",
    "ISABELLE_MEMORY_SESSION_ESTIMATES",
    "ISABELLE_MEMORY_SESSION_ESTIMATE_MB",
    "ISABELLE_MEMORY_BUILD_ESTIMATE_MB",
    # the slots
    "STATE_CAPACITY",
    "capacity_now",
    "refuse_heavy_if_critical",
    # ④ the overlay heap probe
    "mem_stats",
    "maybe_probe_mem",
    "record_mem_stats",
    "probe_memory",
    "mem_probe_error",
    "cached_ml_pid",
    "forget_ml_pid",
    "MEM_BUDGET_MS",
    "ISABELLE_MEMORY_PROBE_MIN_INTERVAL_S",
    "isabelle_pool_server_mem",
    # the message classifier for memory (only Poly/ML's and Isabelle's records decide)
    "ERROR_PATTERNS",
    "ISABELLE_MEMORY_ERROR_PATTERNS",
    "classify_error_kind",
    "is_memory_head",
    "message_head",
    "kind_for",
    "report_line",
    "header_error_text",
    # the prover-death round: one judge (memory/prover_judge.py) replaced the death builders
    "died_text",
    "ended_why",
    "ProverDeath",
    "death_of",
    "read_death",
    "store_line",
    "KILLED_HINT",
    "_died_line",
    "_discard",
    "_tier",
    # ... the kill rule that read a bare kill by signal 9 as memory, and the prototype's toggles
    "KILL_RULE",
    "GATEWAY_MEMORY_END",
    "LOAD_FACTS",
    "load_facts",
    "CHECK_READ_ROUTES",
    "Q1_WINDOW",
    # ... and the prototype's names the round replaced
    "end_state",
    "HasProverEnd",
    "ended_by_ips",
    "ips_cause",
    "ips_memory",
    "ips_killed",
    "_ips_end",
    "gateway_end_why",
    "HEDGED_KILL",
    "HEDGED_KILL_NO_COUNT",
    "HEDGED_GATEWAY_KILL",
    "GATEWAY_END",
]


#: Removed calls and answers too generic to scan as one name (``died``, ``text``, ``noted``).
REMOVED_SHAPES = [
    "memory_error.died(",
    "watch.begin(",
    "watch.after(",
    ".noted(",
    "fill_memory.text(",
    'Refused(404, "prover_died"',
    # the kill rule A's words for a prover's bare kill
    "the prover was killed by signal 9, as the kernel's OOM killer does",
    "as the kernel's OOM killer does",
    # the earlier rule that a kill by signal 9 is a memory error, as CLAUDE.md and docs/MEMORY.md
    # worded it
    "killed by signal 9 (Isabelle's return code 137)",
    "killed by signal 9, Isabelle's return code 137",
    "A prover killed by signal 9 is a memory error",
    "killed by signal 9, what the kernel's OOM killer sends",
]


PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])(" + "|".join(re.escape(n) for n in REMOVED) + r")(?![A-Za-z0-9_])"
)


CODE_DIRS = ["server", "mcp_servers", "client", "examples", "deploy"]


CODE_SUFFIXES = {".py", ".scala", ".ML", ".thy", ".sh", ".ipynb", ".yml", ".yaml", ".toml", ".md"}


DOCS = [
    "docs/MEMORY.md",
    "CLAUDE.md",
    "AGENTS.md",
    "docs/ARCHITECTURE.md",  # with docs/DEVELOPMENT.md, the detail CLAUDE.md held until 2026-11-29
    "docs/DEVELOPMENT.md",
    "README.md",
    ".env.example",
    "docker-compose.yml",
    "pyproject.toml",
]


def _files() -> Iterator[Path]:
    for d in CODE_DIRS:
        for p in sorted((ROOT / d).rglob("*")):
            if p.is_file() and p.suffix in CODE_SUFFIXES and "__pycache__" not in p.parts:
                yield p
    for f in DOCS:
        if (ROOT / f).exists():
            yield ROOT / f


def test_no_removed_memory_name_is_left() -> None:
    found: List[Tuple[str, int, str]] = []
    for path in _files():
        for i, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            for m in PATTERN.finditer(line):
                found.append((str(path.relative_to(ROOT)), i, m.group(1)))
            for shape in REMOVED_SHAPES:
                if shape in line:
                    found.append((str(path.relative_to(ROOT)), i, shape))
    assert not found, "\n".join(f"{p}:{i}: {n}" for p, i, n in found[:80])


def test_no_derived_removed_name_is_back() -> None:
    hits = removed_gate.check(ROOT, DERIVED)
    assert not hits, "\n".join(f"{p}:{ln} {what}" for p, ln, what in hits)


# The pre-merge round after the re-audit (REVIEW_FULL_OPERATION_ROUND2.md §2, G1–G6), host side:
# one section per item, each failing before its fix. Agent F's scenario tests and the missing
# tests of G5 are in tests/test_full_operation_fixes.py; the arbiter's tests (G1's other half, G2)
# are in the evaluation repository.

# ----- G1: the gate is removed (owner, 2026-11-19: "remove gate, its a failure") ----------------


def test_g1_the_server_has_no_gate() -> None:
    """The server half of G1; the arbiter's half is in the evaluation repository."""
    from server.app.api.v1.schemas.execution_models import CommandResponse  # pylint: disable=import-outside-toplevel

    problems = []
    if "gate" in CommandResponse.model_fields:
        problems.append("big-step's schema still has `gate`")
    if (
        importlib.util.find_spec("server.app.services") is not None  # the package went too
        and importlib.util.find_spec("server.app.services.gate_scan") is not None
    ):
        problems.append("services/gate_scan.py is still there")

    assert not problems, problems

"""The memory safety net's recent actions, as facts (round 2 decision 8, brief F6).

Each layer of the ladder (``claude-work/2026-11-20-review-round2/EVAL_D8b.md`` §3) that acts
records it here with ``record(kind, **facts)``; ``GET /api/v1/memory`` shows ``snapshot()``
under ``safety_net``. Facts only, never advice: the MCP words the advice.

Kinds in use (each entry also carries ``kind`` and ``at``, epoch seconds):

- ``gc`` (L1): ``session_id``, ``freed_mb``, ``heap_before_mb``, ``heap_after_mb``, ``took_s``;
- ``out_of_store`` (L9): ``session_id``, ``line`` (Poly/ML's own line), ``line_at`` (its own
  time), once per line, when a call reads it (``memory_suspension.store_line``);
- ``oom_score_adj`` (L10): ``cls``, ``value`` (``oom_ranking``), once per value change; never a
  process id, an internal handle (NET3-11).

Each kind keeps its newest ``ISABELLE_MEMORY_FACTS_LIST_CAP`` entries (default 50): L10 changes
a session's value at every operation's start and end, and a cap shared by all kinds would push
out a rare GC or out-of-store line. The snapshot lists every kind's entries, newest first.

A layer with standing facts (L10's class table) registers a provider with ``register``; the
snapshot shows its answer under its name. Thread-safe: layers record from worker threads and
from the event loop.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from server.app.core.config import Memory
from server.app.core.logging import get_logger

logger = get_logger(__name__)

_lock = threading.Lock()
_seq = itertools.count()  # ties in ``at`` keep the order of recording
_by_kind: Dict[str, Deque[Tuple[int, Dict[str, Any]]]] = {}
_sections: Dict[str, Callable[[], Any]] = {}


def cap() -> int:
    """How many entries each kind keeps (``ISABELLE_MEMORY_FACTS_LIST_CAP``)."""
    return max(1, int(Memory.FACTS_LIST_CAP))


def record(kind: str, /, **facts: Any) -> Dict[str, Any]:
    """Add one action: ``facts`` plus ``kind`` and ``at`` (now, epoch seconds). Returns the entry.
    Never raises into its caller's path for a bad fact: the entry keeps what was given."""
    entry: Dict[str, Any] = {**facts, "kind": str(kind), "at": time.time()}
    with _lock:
        kept = _by_kind.get(entry["kind"])
        if kept is None or kept.maxlen != cap():
            kept = _by_kind[entry["kind"]] = deque(kept or (), maxlen=cap())
        kept.append((next(_seq), entry))
    return dict(entry)


def latest(kind: str) -> Optional[Dict[str, Any]]:
    """The newest kept entry of ``kind`` (a copy), or None."""
    with _lock:
        kept = _by_kind.get(str(kind))
        return dict(kept[-1][1]) if kept else None


def register(name: str, provider: Callable[[], Any]) -> None:
    """Show ``provider()`` under ``name`` in every snapshot (a layer's standing facts)."""
    with _lock:
        _sections[str(name)] = provider


def actions() -> List[Dict[str, Any]]:
    """Every kept entry, newest first (copies)."""
    with _lock:
        rows = [row for kept in _by_kind.values() for row in kept]
    rows.sort(key=lambda row: (row[1]["at"], row[0]), reverse=True)
    return [dict(entry) for _seq_no, entry in rows]


def snapshot() -> Dict[str, Any]:
    """``{actions, cap, <section>...}``: the recent actions newest first, the per-kind cap, and
    each registered section's facts (None when its provider failed: logged, never raised)."""
    out: Dict[str, Any] = {"actions": actions(), "cap": cap()}
    with _lock:
        sections = dict(_sections)
    for name, provider in sections.items():
        try:
            out[name] = provider()
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("safety net section %s failed (shown as null)", name)
            out[name] = None
    return out


def reset() -> None:
    """Forget every action (tests); the registered sections stay."""
    with _lock:
        _by_kind.clear()

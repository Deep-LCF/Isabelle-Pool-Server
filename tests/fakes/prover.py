"""A fake session's prover memory for the tests: a ``ProverMemory`` over the fake, carrying the
fake's own values of its fields and its own overrides of its methods, read when the fake's
``prover`` is first asked for. The reads of a prover that the fake does not override answer as a
session with no memory facts always did: no JVM read, no ``/proc`` read (``read_memory`` False,
``check_prover_dead`` False, ``prover_alive`` / ``prover_running`` None, ``prover_end`` and
``store_lines_since`` None: unknown).

Use: ``prover = functools.cached_property(prover_of)`` in the fake's class, or
``fake.prover = prover_of(fake)``."""

from __future__ import annotations

from typing import Any, Dict

from server.app.memory.session_memory import HEAP_KEY, ProverMemory

#: What the fake may define for its prover (fields and methods of ``ProverMemory``).
MEMBERS = (
    "ml_pid",
    "ml_starttime",
    "ml_heap",
    "ml_phase",
    "rss_bytes",
    "rss_sampled_at",
    "mem_sampled_at",
    "heap_sampled_at",
    "sledgehammer_rss_bytes",
    "sledgehammer_peak_bytes",
    "sledgehammer_shared_with",
    "sledgehammer_sampled_at",
    "prover_end_state",
    "record_pid",
    "record_heap",
    "read_memory",
    "read_rss",
    "set_rss",
    "forget",
    "note_sledgehammer_rss",
    "clear_sledgehammer_rss",
    "prover_alive",
    "prover_running",
    "check_prover_dead",
    "prover_end",
    "store_lines_since",
    "memory_fields",
)

#: The reads of a prover the fake has none of: their answer when nothing can be told.
UNKNOWN: Dict[str, Any] = {
    "read_memory": lambda now=None: False,
    "check_prover_dead": lambda timeout=5.0: False,
    "prover_alive": lambda: None,
    "prover_running": lambda: None,
    "prover_end": lambda: None,
    "store_lines_since": lambda since: None,
}


def _defines(fake: Any, name: str) -> bool:
    return name in vars(fake) or any(name in vars(c) for c in type(fake).__mro__[:-1])


def prover_of(fake: Any) -> ProverMemory:
    """The fake's prover memory, with the fake's own fields and methods (instance or class)."""
    prover = ProverMemory(fake)
    for name, answer in UNKNOWN.items():
        setattr(prover, name, answer)
    for name in MEMBERS + ("heap_bytes",):
        if _defines(fake, name):
            value = getattr(fake, name)
            if name == "heap_bytes":  # a figure the prover reads from its heap stats
                prover.ml_heap = {} if value is None else {HEAP_KEY: value}
            else:
                setattr(prover, name, value)
    return prover

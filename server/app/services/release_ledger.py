"""The release ledger's rule (fifth fix round B1, MEM6-1; owner Q4, 2026-11-24: "the common
procedure" of other systems, kubelet, earlyoom, lmkd; ``docs/MEMORY.md`` §2.4).

A session that ended counts as freed for admission by its last RSS reading, but only while its
prover process still exists: until then the memory reading still holds that prover; once it has
exited, the fresh reading shows the free, so the credit is 0. A zombie, or a pid reused by another
process, counts as gone. No drop of the reading is split among ends, and there is no base and no
fold: a rise or a free elsewhere changes nothing. ``Memory.RELEASE_LEDGER_S`` (20 s) stays an upper
bound, and is the only bound where liveness cannot be read (no pid: a session never probed).

Each entry is ``(rss, pid, starttime, until)``. ``alive(pid, starttime)`` answers True, False or
None (unknown): ``memory_monitor.prover_alive``. The caller holds the ledger's lock around each
function: a read writes nothing; a prune reads and writes in that one hold (MEM5-1).
"""

from __future__ import annotations

from typing import Callable, List, Optional, Tuple

Entry = Tuple[int, Optional[int], Optional[int], float]
Part = Tuple[int, Optional[int], Optional[int], float, int]
Alive = Callable[[Optional[int], Optional[int]], Optional[bool]]


def credit_of(entry: Entry, now: float, alive: Alive) -> int:
    """The entry's credit now: its RSS while within its bound and its prover not gone, else 0."""
    rss, pid, start, until = entry
    if now >= until or alive(pid, start) is False:
        return 0
    return rss


def parts_of(ledger: List[Entry], now: float, alive: Alive) -> List[Part]:
    """The entries with a credit now, each with it. A pure read."""
    out: List[Part] = []
    for entry in ledger:
        credit = credit_of(entry, now, alive)
        if credit > 0:
            out.append((*entry, credit))
    return out


def prune(ledger: List[Entry], now: float, alive: Alive) -> None:
    """Drop the entries whose prover is gone or whose bound passed; the others keep their credit
    unchanged."""
    ledger[:] = [entry for entry in ledger if credit_of(entry, now, alive) > 0]

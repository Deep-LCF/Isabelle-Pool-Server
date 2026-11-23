"""The release ledger's rule (round 2 fixes B4; second fix round B2; third fix round B1; fourth
fix round B4, B5): a session that ended counts as freed for admission until the memory reading
shows it, at most ``Memory.RELEASE_LEDGER_S``.

Each entry is ``(rss, before, until)``: the session's last RSS reading, the memory reading at its
end (None when there was none) and when the entry expires. The reading's drop since the
first-ended entry's end is given to the entries in the order the sessions ended (FIFO), so two
ends never both claim one drop (MEM4-4), and a create that evicts reads the same credit as the
admission facts' dry run (MEM5-6). The caller holds the ledger's lock around each function: a
read writes nothing; a prune reads and writes in that one hold (MEM5-1).
"""

from __future__ import annotations

from typing import List, Optional, Tuple

Entry = Tuple[int, Optional[int], float]
Part = Tuple[int, Optional[int], float, int]


def parts_of(ledger: List[Entry], used_bytes: int, now: float) -> List[Part]:
    """The entries the reading ``used_bytes`` does not yet show freed, with their pending part.
    One pass: a pure read."""
    out: List[Part] = []
    if not ledger:
        return out
    head = ledger[0][1]
    drop = max(0, head - used_bytes) if head is not None else 0
    for rss, before, until in ledger:
        freed = min(rss, drop)
        drop -= freed
        if now < until and rss - freed > 0:
            out.append((rss, before, until, rss - freed))
    return out


def prune(ledger: List[Entry], used_bytes: int, now: float) -> None:
    """Drop the first-ended entries, while the REAL reading ``used_bytes`` shows them freed or they
    expired. The part of a dropped entry's drop that came after the next entry's end moves into
    that entry's base (``before``), so the next read does not count that drop again."""
    while ledger:
        rss, before, until = ledger[0]
        freed = min(rss, max(0, before - used_bytes)) if before is not None else 0
        if now < until and freed < rss:
            return
        ledger.pop(0)
        if ledger and before is not None:
            nrss, nbefore, nuntil = ledger[0]
            if nbefore is not None:
                after = freed - min(freed, max(0, before - nbefore))
                ledger[0] = (nrss, nbefore - after, nuntil)

"""The fill job's final load (``fill/fill_final.py``): ``patched_text`` loaded once when the job ends;
its rows confirmed or dropped."""

from __future__ import annotations

import asyncio
from typing import Any

from server.app.fill import fill_final


# The seventh round, item 10 (END8-5): the reviewer's V2 and V9 (``SP/r8audit_END/test_r8_end.py``),
# which kill two mutants every earlier test let live: C1-m4 (the reaper's pre-cancel re-check
# without the activity time) and C3-m5 (``job.final_loads`` never counted).

def test_v9_a_final_load_that_raises_counts_its_load() -> None:
    """``job.final_loads`` feeds the discard record's ``loads`` (FILLEND7-3, via ``provisional``) and
    the generic error path's ``loads``. The builder's FILLEND7-3 test sets ``final_loads`` by hand,
    so a mutant that never counts (C3-m5) passes every test. Here a real final load raises."""
    from tests import test_isolation_round as tir  # pylint: disable=import-outside-toplevel
    from tests import test_round2_fixes6_a3 as a3  # pylint: disable=import-outside-toplevel
    from tests import test_round2_fixes6_c3 as c3  # pylint: disable=import-outside-toplevel

    class Boom(a3.Sess):
        def load_document(self, text: str, *a: Any, **k: Any) -> Any:
            raise RuntimeError("boom: the gateway failed mid-load")

    job, _t, _leaves = c3._split_job()  # pylint: disable=protected-access
    asyncio.run(fill_final.run(tir._FMgr().fill, job, Boom({}, [])))  # pylint: disable=protected-access
    print("\nV9 final_check:", job.final_check, "| final_loads:", job.final_loads)
    assert job.final_check["loads"] == 1  # type: ignore[index]

"""A create cancelled after its prover started leaves no prover running (``docs/MEMORY.md``,
"Admission").

Between the prover's start and the session's registration a create reads the prover's pid, heap
and RSS. A cancel there (a fill job's DELETE, release, close or reap while it creates a helper
session) hands the unregistered session to a closing thread with no await: the cancel returns at
once and is never replaced by the close's own error, the prover is closed, and the backend's tag
stays "a creation in flight" until that close returns, so the orphan reaper leaves it to the
close.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

import pytest

from tests.test_memory_round_admission import LIMIT_MB, _manager, _one


@pytest.mark.parametrize("slow", ["refresh_memory", "read_rss"])
def test_a_create_cancelled_after_its_prover_started_leaves_no_prover(monkeypatch, slow):
    from server.app.services import session_class  # noqa: PLC0415
    from server.app.services import session_manager as smod  # noqa: PLC0415
    exits: List[str] = []

    class _Raw:
        def exit(self) -> None:
            exits.append("exit")

    sm = _manager({"mb": 0.50 * LIMIT_MB})
    sm.gateway.get_repl_backend_tagged = lambda tag, *a: _Raw()  # type: ignore[assignment]

    def slow_fn(*_a: Any, **_k: Any) -> Any:
        time.sleep(0.5)
        return None

    if slow == "refresh_memory":
        monkeypatch.setattr(smod, "refresh_memory", slow_fn)
    else:
        monkeypatch.setattr(session_class.MemoryAwareSession, "read_rss", slow_fn)

    async def go() -> None:
        task = asyncio.create_task(sm._create_session(["Main"], "HOL", lease_id="L"))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.8)

    asyncio.run(go())
    assert len(sm._lru) == 0
    assert exits, "the prover was left running"
    assert not sm._creating_tags, sm._creating_tags


def test_a_cancelled_create_returns_at_once_and_its_prover_is_closed(monkeypatch):
    """The cancel does not wait for the close (a wedged JVM's close takes up to ~125 s)."""
    from server.app.services import session_manager as smod  # noqa: PLC0415
    log: List[str] = []

    class _SlowExit:
        def exit(self) -> None:
            time.sleep(1.0)
            log.append("exit")

    sm = _manager({"mb": 0.50 * LIMIT_MB})
    sm.gateway.get_repl_backend_tagged = lambda tag, *a: _SlowExit()  # type: ignore[assignment]

    def slow(*_a: Any, **_k: Any) -> Any:
        time.sleep(0.5)
        return False

    monkeypatch.setattr(smod, "refresh_memory", slow)

    async def go() -> float:
        a = asyncio.create_task(sm._create_session(["Main"], "HOL", lease_id="A"))
        await asyncio.sleep(0.2)
        a.cancel()
        t0 = time.time()
        with pytest.raises(asyncio.CancelledError):
            await a
        took = time.time() - t0
        await asyncio.sleep(1.6)
        return took

    took = asyncio.run(go())
    assert took < 0.7, took  # the refresh thread ends; the close is not awaited
    assert log == ["exit"] and not sm._creating_tags and not sm._lru, (log, sm._creating_tags)


def test_a_raising_close_keeps_the_cancel(monkeypatch):
    """A close that raises never replaces the ``CancelledError`` (a fill job reads any other
    exception from a helper's create as "no helper" and would go on), and the tag is dropped."""
    from server.app.services import session_class  # noqa: PLC0415
    from server.app.services import session_manager as smod  # noqa: PLC0415

    sm = _manager({"mb": 0.50 * LIMIT_MB})

    def slow(*_a: Any, **_k: Any) -> Any:
        time.sleep(0.5)
        return False

    def bad_close(self: Any) -> None:
        raise RuntimeError("close failed")

    monkeypatch.setattr(smod, "refresh_memory", slow)
    monkeypatch.setattr(session_class.MemoryAwareSession, "close", bad_close)

    async def go() -> Any:
        a = asyncio.create_task(sm._create_session(["Main"], "HOL", lease_id="A"))
        await asyncio.sleep(0.2)
        a.cancel()
        try:
            await a
        except BaseException as exc:  # pylint: disable=broad-exception-caught
            await asyncio.sleep(0.6)
            return exc
        return None

    got = asyncio.run(go())
    assert isinstance(got, asyncio.CancelledError), got
    assert not sm._creating_tags


def test_a_create_whose_reads_succeed_registers_as_before():
    sm = _manager({"mb": 0.50 * LIMIT_MB})
    got = asyncio.run(_one(sm))
    assert type(got).__name__ == "MemoryAwareSession" and len(sm._lru) == 1
    assert not sm._creating_tags

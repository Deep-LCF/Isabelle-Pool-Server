"""Isolation round, Part B (reviewer, 2026-11-20): big-step answers that were wrong.

B3 (P6): the cache key left out ``theory_name`` and had no cap. The tests use a faked
``isabelle build`` (``asyncio.create_subprocess_exec`` patched) and a real ``BuildVerifier``;
Isabelle's global theories come from tests/conftest.py's fixed table."""
from __future__ import annotations

import asyncio
from typing import Any, Dict

import pytest

from server.app.services import build_verify
from server.app.services.build_verify import BuildVerifier


class FakeProc:
    """A fake `isabelle build`: answers after ``delay`` with ``rc``/``out``/``err``."""

    def __init__(self, rc: int, out: bytes, err: bytes, delay: float, tracker: "Tracker") -> None:
        self.returncode, self._out, self._err, self._delay = rc, out, err, delay
        self.pid = 2 ** 22 + 12345  # no such process
        self.tracker = tracker

    async def communicate(self) -> Any:
        self.tracker.enter()
        try:
            if self._delay:
                await asyncio.sleep(self._delay)
        finally:
            self.tracker.leave()
        return self._out, self._err

    def kill(self) -> None:
        return None


class Tracker:
    """Counts the builds that run at once (peak) and in total."""

    def __init__(self) -> None:
        self.now = self.peak = self.total = 0

    def enter(self) -> None:
        self.now += 1
        self.total += 1
        self.peak = max(self.peak, self.now)

    def leave(self) -> None:
        self.now -= 1


@pytest.fixture
def fake_build(monkeypatch):
    """Every build answers per ``spec`` (the test may change it): rc, out, err, and a delay
    (``delays`` is popped per build, else ``delay``)."""
    spec: Dict[str, Any] = {"rc": 0, "out": b"Finished\n", "err": b"", "delay": 0.0,
                            "delays": [], "calls": [], "killed": [], "tracker": Tracker()}

    async def fake(*args: Any, **_: Any) -> FakeProc:
        spec["calls"].append(args)
        delay = spec["delays"].pop(0) if spec["delays"] else spec["delay"]
        return FakeProc(spec["rc"], spec["out"], spec["err"], delay, spec["tracker"])

    async def no_kill(proc: Any, mark: Any = None, reap_timeout: float = 30.0) -> None:
        spec["killed"].append(proc)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    monkeypatch.setattr(build_verify, "kill_build_tree", no_kill)
    return spec


def _text(name: str, i: int = 0) -> str:
    return f"theory {name} imports Main begin\nlemma l{i}: \"True\" by simp\nend\n"


FOO = _text("Foo")


# ------------------------------------------------------------------- B3 (P6): the cache


def test_b3_a_cached_success_is_not_served_under_another_name(fake_build, tmp_path):
    """`theory Foo` verified as Foo, then the same text as Bar: the name-mismatch error, as on a
    fresh server (it was a cached success)."""
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)

    async def run():
        first = await v.verify(theory_name="Foo", theory_text=FOO, field="HOL", timeout=60)
        other = await v.verify(theory_name="Bar", theory_text=FOO, field="HOL", timeout=60)
        again = await v.verify(theory_name="Foo", theory_text=FOO, field="HOL", timeout=60)
        return first, other, again

    first, other, again = asyncio.run(run())
    assert first.success and first.theory_verified
    assert not other.success and not other.theory_verified
    assert "does not match request theory_name 'Bar'" in (other.error or "")
    assert again.success and again.execution_time == 0.0  # the same name still hits
    assert len(fake_build["calls"]) == 1


def test_b3_the_cache_is_keyed_by_field(fake_build, tmp_path):
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)

    async def run():
        await v.verify(theory_name="Foo", theory_text=FOO, field="HOL", timeout=60)
        await v.verify(theory_name="Foo", theory_text=FOO, field="HOL-Library", timeout=60)

    asyncio.run(run())
    assert len(fake_build["calls"]) == 2  # another parent session: another build


def test_b3_cache_and_locks_are_bounded(fake_build, tmp_path, monkeypatch):
    """An LRU cache with a cap (set small here), and no per-text lock left behind a build."""
    monkeypatch.setattr(build_verify, "CACHE_SIZE", 3, raising=False)
    v = BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)

    async def run(ok: bool, first: int, n: int):
        fake_build["rc"] = 0 if ok else 1
        for i in range(first, first + n):
            await v.verify(theory_name="Foo", theory_text=_text("Foo", i), field="HOL", timeout=60)

    asyncio.run(run(True, 0, 3))
    asyncio.run(run(True, 0, 1))      # a hit on the oldest makes it the newest
    asyncio.run(run(True, 3, 2))      # two more: the two least recently used leave
    assert len(v._cache) == 3
    built = len(fake_build["calls"])
    asyncio.run(run(True, 0, 1))      # still cached
    assert len(fake_build["calls"]) == built
    asyncio.run(run(True, 1, 1))      # evicted: built again
    assert len(fake_build["calls"]) == built + 1
    asyncio.run(run(False, 10, 5))    # failures are not cached
    assert len(v._cache) == 3
    assert len(v._locks) == 0         # each lock went with its build

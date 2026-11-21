"""Round 2 fixes, the safety net's host-side parts (brief F3, F6; decision 8, EVAL_D8b §3).

F6: ``GET /api/v1/memory`` lists the safety net's recent actions as facts (``safety_net``).
No Isabelle, no /proc of the host: a fake manager and a fake /proc directory.
"""

from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from server.app.core.config import Memory
from server.app.dependencies import get_session_manager
from server.app.main import app
from server.app.services import safety_net


class _Manager:
    def memory_facts(self, *a, **kw):
        return {"state": "ok", "memory": {"used_mb": 1.0, "limit_mb": 2.0}}

    def list_sessions(self, *a, **kw):
        return []


@pytest.fixture(autouse=True)
def _fresh_net():
    safety_net.reset()
    yield
    safety_net.reset()


@pytest.fixture()
def client():
    app.dependency_overrides[get_session_manager] = lambda: _Manager()
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.pop(get_session_manager, None)


# ------------------------------------------------------------------ F6


def test_f6_memory_endpoint_shows_a_recorded_gc(client):
    entry = safety_net.record("gc", session_id="s-1", freed_mb=812.5, heap_before_mb=1210.0,
                              heap_after_mb=397.5, took_s=1.2)
    body = client.get("/api/v1/memory").json()
    net = body["safety_net"]
    (row,) = [a for a in net["actions"] if a["kind"] == "gc"]
    assert row == entry
    assert row["session_id"] == "s-1" and row["freed_mb"] == 812.5 and row["took_s"] == 1.2
    assert isinstance(row["at"], float) and row["at"] > 0
    assert net["cap"] == safety_net.cap()


def test_f6_memory_endpoint_shows_an_empty_list_before_any_action(client):
    net = client.get("/api/v1/memory").json()["safety_net"]
    assert net["actions"] == []


def test_f6_actions_are_newest_first_and_each_kind_is_capped(monkeypatch):
    monkeypatch.setattr(Memory, "FACTS_LIST_CAP", 3)
    safety_net.record("gc", session_id="old")
    for i in range(10):  # a frequent kind never pushes out a rare one
        safety_net.record("oom_score_adj", pid=100 + i, cls="session_leased_idle", value=500)
    safety_net.record("out_of_store", session_id="s-2", line="Run out of store - interrupting threads")
    rows = safety_net.actions()
    assert [r["kind"] for r in rows] == ["out_of_store", "oom_score_adj", "oom_score_adj",
                                         "oom_score_adj", "gc"]
    assert [r["pid"] for r in rows if r["kind"] == "oom_score_adj"] == [109, 108, 107]
    assert rows[-1]["session_id"] == "old"


def test_f6_record_is_thread_safe():
    def burst(n):
        for i in range(200):
            safety_net.record("oom_score_adj", pid=n * 1000 + i, cls="solver", value=1000)

    threads = [threading.Thread(target=burst, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rows = safety_net.actions()
    assert len(rows) == safety_net.cap()  # one kind: capped, nothing lost to a race
    assert len({r["pid"] for r in rows}) == len(rows)


def test_f6_a_failing_section_reads_null_and_never_raises(client):
    def broken():
        raise RuntimeError("boom")

    safety_net.register("test_broken_section", broken)
    try:
        net = client.get("/api/v1/memory").json()["safety_net"]
        assert net["test_broken_section"] is None
    finally:
        safety_net._sections.pop("test_broken_section", None)  # pylint: disable=protected-access


def test_f6_an_entry_keeps_its_kind_and_time_over_a_fact_of_the_same_name():
    entry = safety_net.record("gc", kind="spoofed", at=-1.0, session_id="s")
    assert entry["kind"] == "gc" and entry["at"] > 0

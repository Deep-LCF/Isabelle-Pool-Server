"""The fill job's queries on its session (``fill/fill_queries.py``): Sledgehammer and the check hosted
on a command by its report index, the replies parsed, a bad reply read as no answer."""

from __future__ import annotations

import concurrent.futures
import json
import uuid

from server.app.fill.fill_queries import FillQueries
from server.app.sessions.session_class import MemoryAwareSession


# fill_sorries stage 1a (plan 2026-10-18 §1.1 / review S1, B1): the sledgehammer
# outcome classifier, the session mixin that hosts sledgehammer on a report index,
# the memory-hooks move, and the `success` semantics of both sledgehammer routes.
# No Isabelle: fake backends and dependency overrides.

# -------------------------------------------------------------- session mixin


class _Raw:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def sledgehammer_at_command(self, index, subgoal, timeout_s, max_proofs, provers):
        self.calls.append((index, subgoal, timeout_s, max_proofs, provers))
        return self.reply

    def ml_heap(self):
        return ""

    def ml_pid(self):
        return ""

    def exit(self):
        return None


class _Backend:
    def __init__(self, reply):
        self.raw = _Raw(reply)

    def submit(self, fn):
        fut = concurrent.futures.Future()
        try:
            fut.set_result(fn())
        except Exception as e:  # noqa: BLE001
            fut.set_exception(e)
        return fut

    def close(self):
        return None


def _session(reply):
    return MemoryAwareSession(
        session_id=uuid.uuid4(),
        session_theories=[],
        loaded_theories=["x"],
        dependency_key="k",
        wrapper_theory=None,
        session_field="HOL",
        backend=_Backend(reply),
        task_group="default",
    )


def test_session_is_fill_capable():
    assert isinstance(_session(json.dumps({})).fill_queries, FillQueries)


def test_sledgehammer_at_command_parses_and_accounts():
    reply = json.dumps(
        {"found": True, "subgoals": 2, "results": ["Try this: by simp (1 ms)"]}
    )
    s = _session(reply)
    out = s.fill_queries.sledgehammer_at_command(
        7, subgoal=2, timeout_s=20, max_proofs=1, provers="e vampire"
    )
    assert out == {
        "found": True,
        "subgoals": 2,
        "results": ["Try this: by simp (1 ms)"],
    }
    assert s.backend.raw.calls == [(7, 2, 20, 1, "e vampire")]
    assert s.in_use is False  # request accounting released


def test_sledgehammer_at_command_bad_reply():
    s = _session("not json")
    out = s.fill_queries.sledgehammer_at_command(0)
    assert (
        out["found"] is False
        and out["subgoals"] == -1
        and "unparseable" in out["error"]
    )
    s2 = _session(json.dumps({"found": False, "error": "no open goal at command 0"}))
    assert s2.fill_queries.sledgehammer_at_command(0)["subgoals"] == -1  # header missing -> -1

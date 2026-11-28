"""A big-step build killed by signal 9 follows the sessions' kill rule (``docs/MEMORY.md`` §7):
the build tool's own exit code says "killed" (no build log database is read), and the container's
OOM-kill count, read at the build's start and at its end, says whether the kill was memory.

- killed while the count rose: 503 ``memory_pressure``, as before;
- killed while it did not rise, or with no count to compare: 503 ``build_killed``,
  ``state: unchanged``, ``retry: unknown``, ``killed_by: signal_9``, ``memory_cause: unknown``,
  in the words of the sessions' kill rule (``prover_judge.kill_words``);
- not killed: the build's own answer, as before.

The builds are faked (``asyncio.create_subprocess_exec`` patched, a real ``BuildVerifier``), and so
are the counts."""

from __future__ import annotations

from typing import Any, Callable, Iterator, List, Optional

import pytest

from server.app.errors import BuildKilled, Retry, State
from server.app.memory import build_memory
from server.app.memory.build_memory import (KILLED_TEXT, NO_OOM_COUNT, NO_OOM_KILL, BuildKill,
                                            build_kill)
from server.app.memory.prover_judge import SENDERS
from server.app.sessions.session_manager import SessionManager
from tests.test_isolation_round2_bigstep import _BigStepManager, _post, api, fake_build  # noqa: F401

SENDER_WORDS = f"so the server cannot tell who sent it ({SENDERS})"


# --- the rule over faked counts ------------------------------------------------------------------
@pytest.mark.parametrize("rc", [137, -9])
def test_a_kill_while_the_count_rose_is_memory(rc: int) -> None:
    assert build_kill(rc, 3, 4) == BuildKill(True, KILLED_TEXT)


@pytest.mark.parametrize("rc", [137, -9])
def test_a_kill_while_the_count_stayed_is_a_kill_whose_sender_is_unknown(rc: int) -> None:
    kill = build_kill(rc, 3, 3)
    assert kill is not None and not kill.memory
    assert kill.text == (f"the build's process was killed by signal 9 (exit {rc}); {NO_OOM_KILL}, "
                         f"{SENDER_WORDS}"), kill.text


@pytest.mark.parametrize("before, after", [(None, 3), (3, None), (None, None)])
def test_a_kill_with_no_count_to_compare_says_so(before: Optional[int],
                                                 after: Optional[int]) -> None:
    kill = build_kill(137, before, after)
    assert kill is not None and not kill.memory
    assert NO_OOM_COUNT in kill.text and SENDER_WORDS in kill.text, kill.text


@pytest.mark.parametrize("rc", [0, 1, 2, 130, 142, None])
def test_a_build_not_killed_by_signal_9_is_no_kill(rc: Optional[int]) -> None:
    assert build_kill(rc, 3, 9) is None  # whatever the count did


def test_no_build_log_database_is_read() -> None:
    assert not hasattr(build_memory, "session_return_code")
    assert not hasattr(build_memory, "SESSION_KILLED_TEXT")


# --- through POST /api/v1/sessions/bigstep -------------------------------------------------------
def _counts(values: List[Optional[int]], order: List[str]) -> Callable[[], Optional[int]]:
    """An OOM-kill count that answers ``values`` in turn, each read noted in ``order``."""
    it: Iterator[Optional[int]] = iter(values)

    def read() -> Optional[int]:
        order.append("count")
        return next(it)

    return read


@pytest.fixture
def counted_build(fake_build: Any, monkeypatch: Any) -> Any:  # noqa: F811
    """``fake_build``, with each build's start noted in ``fake_build["order"]``."""
    import asyncio  # noqa: PLC0415
    faked = asyncio.create_subprocess_exec

    async def noted(*args: Any, **kwargs: Any) -> Any:
        fake_build.setdefault("order", []).append("build")
        return await faked(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", noted)
    return fake_build


def _with_counts(tmp_path: Any, build: Any, values: List[Optional[int]]) -> Any:
    mgr = _BigStepManager(tmp_path)
    mgr.verifier.oom_kills = _counts(values, build.setdefault("order", []))
    return mgr


def test_a_kill_while_the_count_rose_answers_memory_pressure_as_before(api: Any,  # noqa: F811
                                                                       counted_build: Any,
                                                                       tmp_path: Any) -> None:
    counted_build["rc"], counted_build["err"] = 137, b"Foo FAILED\n"
    r = _post(api(_with_counts(tmp_path, counted_build, [5, 6])))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "memory_pressure", body
    assert body["state"] == "unchanged" and body["retry"] == "unknown", body
    assert body["memory_scope"] == "container" and KILLED_TEXT in body["detail"], body
    assert "killed_by" not in body and "memory_cause" not in body, body  # as before
    assert counted_build["order"] == ["count", "build", "count"]  # at the build's start and end


def test_a_kill_while_the_count_stayed_answers_build_killed(api: Any, counted_build: Any,  # noqa: F811
                                                            tmp_path: Any) -> None:
    counted_build["rc"], counted_build["err"] = 137, b"Foo FAILED\n"
    r = _post(api(_with_counts(tmp_path, counted_build, [5, 5])))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "build_killed", body
    assert body["state"] == "unchanged" and body["retry"] == "unknown", body
    assert body["killed_by"] == "signal_9" and body["memory_cause"] == "unknown", body
    assert "Retry-After" not in r.headers and "retry_after_s" not in body, body
    detail = body["detail"]
    assert "killed by signal 9 (exit 137)" in detail and NO_OOM_KILL in detail, detail
    assert SENDER_WORDS in detail and "no verdict on the text" in detail, detail
    assert "memory_scope" not in body and "ran out of memory" not in detail, body
    assert counted_build["order"] == ["count", "build", "count"]


def test_a_kill_with_an_unreadable_count_answers_build_killed(api: Any, counted_build: Any,  # noqa: F811
                                                              tmp_path: Any) -> None:
    counted_build["rc"] = -9
    r = _post(api(_with_counts(tmp_path, counted_build, [None, None])))
    body = r.json()
    assert r.status_code == 503 and body["error"] == "build_killed", body
    assert NO_OOM_COUNT in body["detail"] and "(exit -9)" in body["detail"], body


def test_a_kill_with_no_count_reader_answers_build_killed(api: Any, fake_build: Any,  # noqa: F811
                                                          tmp_path: Any) -> None:
    fake_build["rc"] = 137
    r = _post(api(_BigStepManager(tmp_path)))  # a verifier given no count: none to compare
    assert r.status_code == 503 and r.json()["error"] == "build_killed", r.json()
    assert NO_OOM_COUNT in r.json()["detail"]


def test_a_count_reader_that_raises_is_no_count(api: Any, fake_build: Any,  # noqa: F811
                                                tmp_path: Any) -> None:
    fake_build["rc"] = 137
    mgr = _BigStepManager(tmp_path)

    def broken() -> int:
        raise OSError("memory.events gone")

    mgr.verifier.oom_kills = broken
    r = _post(api(mgr))
    assert r.status_code == 503 and r.json()["error"] == "build_killed", r.json()


@pytest.mark.parametrize("rc, err", [(1, b"*** Failed to finish proof\n"),
                                     (1, b"Run out of store - interrupting threads\n"
                                         b"Failed to recover - exiting\n")],
                         ids=["failed_proof", "own_heap_cap"])
def test_a_build_not_killed_answers_as_before(api: Any, counted_build: Any, tmp_path: Any,  # noqa: F811
                                              rc: int, err: bytes) -> None:
    counted_build["rc"], counted_build["err"] = rc, err
    r = _post(api(_with_counts(tmp_path, counted_build, [5, 9])))  # a count that rose: no matter
    body = r.json()
    assert r.status_code == 200 and body["success"] is False, body
    assert body["state"] == "unchanged" and body["retry"] == "change_input", body
    assert body.get("error_kind") is None and body.get("killed_by") is None, body


def test_a_build_that_succeeds_reads_the_count_once(api: Any, counted_build: Any,  # noqa: F811
                                                    tmp_path: Any) -> None:
    r = _post(api(_with_counts(tmp_path, counted_build, [5])))
    assert r.status_code == 200 and r.json()["theory_verified"] is True, r.json()
    assert counted_build["order"] == ["count", "build"]


# --- the error class and the pool's count --------------------------------------------------------
def test_the_answer_states_its_four_parts_and_the_kill_fields() -> None:
    exc = BuildKilled("why")
    assert (exc.status, exc.error_word, exc.state, exc.retry) == (
        503, "build_killed", State.UNCHANGED, Retry.UNKNOWN)
    assert exc.extra() == {"killed_by": "signal_9", "memory_cause": "unknown"}


def test_the_pools_verifier_reads_the_containers_oom_kill_count() -> None:
    sm = SessionManager()
    sm.memory.oom_kills = lambda: 7  # type: ignore[method-assign]
    assert sm.build_verifier._oom_count() == 7  # pylint: disable=protected-access
    sm.memory.oom_kills = lambda: None  # type: ignore[method-assign]  # cgroup v1, another OS
    assert sm.build_verifier._oom_count() is None  # pylint: disable=protected-access

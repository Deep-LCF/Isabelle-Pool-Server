"""A server-built theory header that failed (``docs/MEMORY.md``, "A memory error"): the theory
entry (``POST …/enter_theory`` with ``imports``) and the document load with ``imports`` answer it
alike, from one function. Poly/ML's out-of-store line since the call began makes it the memory
error (503 ``memory_pressure``); else Isabelle's refusal (422 ``header_failed``, ``change_input``)
or the header step's own timeout (504 ``header_timed_out``, ``larger_timeout``, with the memory
facts every timed-out answer carries); an unreadable record is said so. Only ``state`` differs:
the load reset the document before its header (``reset``), the entry rolled its header back.

Both routes run the session's real code down to ``enter_thy``, whose server-built header step
fails here as the real one raises it (``import_coverage.header_failure``)."""
from __future__ import annotations

import time
from typing import Any

import pytest

from server.app.errors import SessionError
from tests import prover_world as W
from tests.test_memory_api import FACTS, api  # noqa: F401  (fixture)

#: Until the document load's header is answered by the theory entry's function.
ONE_ANSWER = pytest.mark.xfail(strict=True, reason="the load's header has its own answer yet")

TIMED = ("theory header failed: Command timed out after 1000 ms (still running) — rolled back, "
         "the document is unchanged; retry with a larger timeout")
REFUSED = "theory header failed: Bad theory import \"Nope\""
CASES = {  # name: (header text, its own timed_out flag, Poly/ML's line printed, record readable)
    "memory_line": (REFUSED, False, True, True),
    "memory_line_timed_out": (TIMED, True, True, True),
    "refused": (REFUSED, False, False, True),
    "timed_out": (TIMED, True, False, True),
    "unreadable": (REFUSED, False, False, False),
}
WANT = {"memory_line": (503, "memory_pressure", "unknown"),
        "memory_line_timed_out": (503, "memory_pressure", "unknown"),
        "refused": (422, "header_failed", "change_input"),
        "timed_out": (504, "header_timed_out", "larger_timeout"),
        "unreadable": (422, "header_failed", "change_input")}


def _err(text: str, flag: bool) -> SessionError:
    err = SessionError(error=text, execution_time=0.0)  # as import_coverage.header_failure
    err.timed_out = flag
    return err


def _answer(api: Any, monkeypatch: Any, route: str, case: str) -> Any:  # noqa: F811
    from server.app.api.v1.routes import execution  # noqa: PLC0415
    from server.app.smallstep.session import _Isabelle_Session  # noqa: PLC0415
    text, flag, line, readable = CASES[case]
    world = W.World()
    W.install(monkeypatch, world)
    sm = W.make_manager(FACTS)
    s = W.make_session(sm, world)

    def header_step_fails(*_a: Any, **_k: Any) -> Any:
        if line:
            world.cur.lines.append((time.time(), W.ROS))  # Poly/ML's line; the prover lives
        raise _err(text, flag)

    if not readable:
        s.store_lines_since = lambda *_a, **_k: None  # type: ignore[method-assign,assignment]
    s.theories = ["Main"]
    s.enter_thy = header_step_fails  # type: ignore[method-assign]
    monkeypatch.setattr(execution, "uncovered_imports", lambda *_a, **_k: [])
    if route == "entry":
        return api(sm).post(f"{W.U}/enter_theory/T", json={"imports": ["Main"], "timeout": 1},
                            headers=W.LEASE)
    s.load_document = _Isabelle_Session.load_document.__get__(s)  # resets, then enter_thy
    return api(sm).put(f"{W.U}/document", json={"text": "lemma x: True\n  by simp\n",
                                                "thy_name": "T", "imports": ["Main"]},
                       headers=W.LEASE)


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_theory_entrys_header_failure(api: Any, monkeypatch: Any, case: str) -> None:  # noqa: F811
    r = _answer(api, monkeypatch, "entry", case)
    body = r.json()
    assert (r.status_code, body["error"], body["retry"]) == WANT[case], body
    if WANT[case][0] == 503:
        assert body["state"] == "rolled_back", body


@pytest.mark.parametrize("case", ["refused", "timed_out"])
def test_the_document_loads_header_failure(api: Any, monkeypatch: Any, case: str) -> None:  # noqa: F811
    r = _answer(api, monkeypatch, "load", case)
    body = r.json()
    assert (r.status_code, body["error"], body["retry"]) == WANT[case], body
    assert body["state"] == "reset", body
    if case == "timed_out":
        assert {"memory_state", "heap_mb", "probe_age_s"} <= set(body), body


@ONE_ANSWER
@pytest.mark.parametrize("case", ["memory_line", "memory_line_timed_out", "unreadable"])
def test_the_document_loads_header_reads_poly_mls_record(api: Any, monkeypatch: Any,  # noqa: F811
                                                         case: str) -> None:
    """The same table as the theory entry's: the load's header reads Poly/ML's record too."""
    r = _answer(api, monkeypatch, "load", case)
    body = r.json()
    assert (r.status_code, body["error"], body["retry"]) == WANT[case], body
    assert body["state"] == "reset", body
    if case == "unreadable":
        assert "could not read the prover's memory record" in body["detail"], body

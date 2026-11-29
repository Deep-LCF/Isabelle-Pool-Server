"""SRV-26, fixed in S18: two requests on one session never interleave.

Before the fix (`claude-work/2026-11-15-impl-session-op-lock/before.json`, main server, 21
trials each): (i) a `POST …/commands` sent while a reset-path `PUT …/document` ran failed with
"Cannot make edits without entering theory" in 19 trials (it landed between the reset and
`enter_thy`); (ii) a lemma statement and a `by simp` sent together both succeeded with the
lemma showing no subgoal in 17 (the `by simp` ran between the step and its subgoal read).
Runs on a second server, so it checks the code in the working tree without a restart.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, List

from .support import Api, LiveSession

DELAYS_MS = [0, 10, 25, 50, 100]
BODY = "".join(f'lemma body_{i}: "rev (rev [1::nat, {i}]) = [1, {i}]" by simp\n' for i in range(12))


def _fire(fn_a: Callable[[], Any], fn_b: Callable[[], Any], delay_s: float) -> List[Any]:
    out: List[Any] = [None, None]

    def run(i: int, fn: Callable[[], Any], wait: float) -> None:
        time.sleep(wait)
        out[i] = fn()

    threads = [
        threading.Thread(target=run, args=(0, fn_a, 0.0)),
        threading.Thread(target=run, args=(1, fn_b, delay_s)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return out


def _open(api: Api, label: str) -> LiveSession:
    deadline = time.monotonic() + 600  # other work in the container can hold memory
    while True:
        r = api.create(label=label)
        if r.status_code == 200:
            body = r.json()
            return LiveSession(api, body["session_id"], body.get("lease_id"))
        assert r.status_code == 503 and time.monotonic() < deadline, r.text[:300]
        time.sleep(20)


def test_srv26_two_requests_on_one_session_run_one_after_the_other(
    second_server: Callable[..., Api],
) -> None:
    # No sweep during the run: its dead-pid check can discard a session in the middle of a
    # reset (REPL-22's Python half, at the fork merge), which is not what this test is about.
    srv = second_server(ISABELLE_CLEANUP_INTERVAL="3600")
    bad = []
    with _open(srv, "live-srv26-i") as s:
        s.document("theory Race_0 imports Main begin\n", timeout=60, report=False)
        for n, d in enumerate(DELAYS_MS, start=1):
            doc = f"theory Race_{n} imports Main begin\n{BODY}"
            cmd = f'lemma cmd_{n}: "True" by simp'
            load, step = _fire(
                lambda: s.document(doc, timeout=120, report=False),
                lambda: s.post("commands", {"command": cmd, "timeout": 60}),
                d / 1000,
            )
            text = s.get("source").json().get("source") or ""
            pos, last = text.find(f"cmd_{n}"), text.rfind("body_11")
            ok = (
                load.json().get("success") is True
                and step.json().get("success") is True
                and (pos == -1 or pos > last >= 0)
            )
            if not ok:
                bad.append(("i", d, step.json().get("error"), pos, last))
    with _open(srv, "live-srv26-ii") as s:
        for n, d in enumerate(DELAYS_MS, start=1):
            s.document(f"theory Pair_{n} imports Main begin\n", timeout=60, report=False)
            a = f'lemma a_{n}: "(x::nat) + 0 = x"'
            ra, rb = _fire(
                lambda: s.post("commands", {"command": a, "timeout": 60}),
                lambda: s.post("commands", {"command": "by simp", "timeout": 60}),
                d / 1000,
            )
            ja, jb = ra.json(), rb.json()
            if ja.get("success") and jb.get("success") and not ja.get("subgoals"):
                bad.append(("ii", d, ja, jb))
    assert not bad, f"outcomes no serial order gives: {bad}"

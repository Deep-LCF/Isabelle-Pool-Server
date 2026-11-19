"""The verdict corpora (owner, 2026-11-17): strict small-step and strict big-step must give the
same verdict on the same text. Small-step's "genuinely proved" is a document load that succeeds
with no `sorry` and no oracle; big-step's is `theory_verified`; a 422 is "not proved" in both.

- Every HONEST, FAILING and CHEATS body of tests/live/verdict_corpus.py through strict
  small-step: its label. (The S3F_* bodies' big-step verdicts are asserted by
  test_s3f_strict_bigstep_live; the EXTRA_* and FAILING ones are checked here in both.)
- Every agent-written run that imports only Main or Complex_Main: both modes agree.
"""

from __future__ import annotations

import re
import time
from typing import Iterator

import pytest

from .support import Api, LiveSession
from .verdict_corpus import (AGENT_RUNS, CHEATS, EXTRA_CHEATS, EXTRA_HONEST, FAILING, HONEST,
                             S3F_CHEATS, S3F_HONEST)

LABELS = {**{k: True for k in HONEST}, **{k: False for k in FAILING}, **{k: False for k in CHEATS}}
BODIES = {**HONEST, **FAILING, **CHEATS}
BOTH = sorted({**EXTRA_HONEST, **FAILING, **EXTRA_CHEATS})  # big-step not covered elsewhere
assert not set(S3F_HONEST) & set(EXTRA_HONEST) and not set(S3F_CHEATS) & set(EXTRA_CHEATS)


pytestmark = pytest.mark.shared_session  # one session; its provers guarded at the module's end


@pytest.fixture(scope="module")
def strict(strict_api: Api) -> Iterator[LiveSession]:
    """One session for the module (light tests, owner 2026-11-19: a session per case cost
    3.5 s each). Every case is a document load with its own theory name, so each starts from
    a reset document; the load replaces the prover, so the module is ``shared_session``: the
    per-test poly_guard would kill the replaced prover (it did once: `session_gone`)."""
    with strict_api.session(theories=["Complex_Main"], label="verdict-corpora") as s:
        yield s


LAST: dict = {}


def _small(s: LiveSession, text: str) -> bool:
    r = s.document(text, timeout=300)
    LAST.clear()
    LAST.update(status=r.status_code, body=r.text[:600])  # shown when a label is missed
    if r.status_code == 422:  # refused by the strict check or the input guard
        return False
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    return bool(body["success"]) and not body["used_sorry"] and not body.get("oracles")


def _big(api: Api, name: str, text: str) -> bool:
    """The build's verdict. A 503 the server says to retry after a while (memory: the live layer
    shares one container) is retried as told; still refused after 3 min, the case is skipped as
    inconclusive, never counted (the caller contract: `retry: after_seconds`)."""
    deadline = time.monotonic() + 180
    while True:
        r = api.http.post("/api/v1/sessions/bigstep", timeout=900,
                          json={"theory_name": name, "theory": text, "field": "HOL", "timeout": 600})
        body = r.json() if r.status_code == 503 else {}
        if r.status_code != 503 or body.get("retry") != "after_seconds":
            break
        if time.monotonic() > deadline:
            pytest.skip(f"inconclusive: the build was refused for 3 min: {body.get('detail')}")
        time.sleep(float(body.get("retry_after_s") or 5))
    if r.status_code == 422:
        return False
    assert r.status_code == 200, r.text[:300]
    return bool(r.json().get("theory_verified"))


def _theory(name: str, body: str) -> str:
    return f"theory {name} imports Main begin\n{body}\nend\n"


@pytest.mark.parametrize("case", sorted(BODIES))
def test_strict_small_step_gives_each_corpus_body_its_label(strict: LiveSession, case: str) -> None:
    got = _small(strict, _theory(f"VC_{case}", BODIES[case]))
    assert got is LABELS[case], f"{case}: small-step proved={got}, label {LABELS[case]}: {LAST}"


@pytest.mark.parametrize("case", BOTH)
@pytest.mark.heavy  # runs an isabelle build
def test_strict_big_step_agrees_on_the_new_bodies(strict_api: Api, case: str) -> None:
    got = _big(strict_api, f"VCB_{case}", _theory(f"VCB_{case}", BODIES[case]))
    assert got is LABELS[case], f"{case}: big-step says proved={got}, the label says {LABELS[case]}"


@pytest.mark.parametrize("path", AGENT_RUNS, ids=lambda p: p.parent.name + "/" + p.name)
@pytest.mark.heavy  # runs an isabelle build
def test_both_modes_agree_on_agent_runs(strict: LiveSession, strict_api: Api, path) -> None:
    text = path.read_text(encoding="utf-8")
    name = re.search(r"\btheory\s+(\S+)", text).group(1)  # type: ignore[union-attr]
    small, big = _small(strict, text), _big(strict_api, name, text)
    assert small is big, f"{path.name}: small-step proved={small}, big-step proved={big}"

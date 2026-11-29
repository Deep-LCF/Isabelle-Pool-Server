"""REPL-30 (A-13), live: after a trailing `end`, a step and a verify_chunk answer at once
with "theory already ended" instead of waiting out their budgets; a diagnostic still leaves
the source byte-identical."""

from __future__ import annotations

import time

from .support import Api


def test_step_and_verify_chunk_answer_at_once_after_end(api: Api) -> None:
    with api.session(label="live-after-end") as s:
        text = 'theory After_End imports Main begin\nlemma a: "True" by simp\nend\n'
        assert s.document(text).status_code == 200
        t0 = time.monotonic()
        step = s.post("commands", {"command": 'lemma b: "True" by simp', "timeout": 10})
        step_s = time.monotonic() - t0
        t0 = time.monotonic()
        chunk = s.verify_chunk('lemma c: "True" by simp', timeout=10)
        chunk_s = time.monotonic() - t0
        before = s.get("source").text
        diag = s.post("diagnostic", {"command": "thm refl"})
        after = s.get("source").text
    print(
        f"\nstep {step_s:.1f} s: {step.text[:160]}"
        f"\nverify_chunk {chunk_s:.1f} s: {chunk.text[:160]}"
    )
    assert diag.status_code == 200 and before == after
    assert step_s < 3 and "already ended" in step.text, (step_s, step.text[:300])
    assert chunk_s < 3 and "already ended" in chunk.text, (chunk_s, chunk.text[:300])

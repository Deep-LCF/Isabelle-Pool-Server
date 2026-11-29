"""REPL-36 (round 3, U5), live: only the theory's own `end` ends the theory. A block `end`
(context, locale, class, instantiation, bundle, notepad) no longer freezes it. Before the
fix (claude-work/2026-11-15-review-round2-implementation/): after `context begin end`, the
step `lemma b: "True" by simp` answered "theory already ended"."""

from __future__ import annotations

from typing import Dict

import pytest

from .support import Api

ENDED = "theory already ended"

BLOCKS: Dict[str, str] = {
    "context": 'context begin\nlemma in_ctx: "True" by simp\nend',
    "locale": 'locale L = fixes x :: nat\nbegin\nlemma in_loc: "x = x" by simp\nend',
    "instantiation": (
        "datatype ips_col = IpsRed\ninstantiation ips_col :: zero\nbegin\n"
        'definition zero_ips_col :: ips_col where "zero_ips_col = IpsRed"\n'
        "instance ..\nend"
    ),
    "class": (
        "class ips_c = fixes ips_f :: \"'a \\<Rightarrow> 'a\"\nbegin\n"
        'lemma in_cls: "ips_f = ips_f" by simp\nend'
    ),
    "bundle": "bundle ips_b begin\ndeclare refl [simp]\nend",
    "notepad": 'notepad begin\nhave "True" by simp\nend',
}


@pytest.mark.parametrize("kind", sorted(BLOCKS))
def test_a_step_and_a_chunk_succeed_after_a_block_end(api: Api, kind: str) -> None:
    with api.session(label=f"live-r36-{kind}") as s:
        s.enter(f"R36_{kind}")
        block = s.verify_chunk(BLOCKS[kind]).json()
        assert block.get("success") is True, block
        step = s.command(f'lemma after_{kind}: "True" by simp')
        assert step.get("success") is True and ENDED not in str(step), step
        chunk = s.verify_chunk(f'lemma chunk_{kind}: "True" by simp').json()
        assert chunk.get("success") is True, chunk


def test_after_the_theory_end_both_answer_at_once(api: Api) -> None:
    with api.session(label="live-r36-end") as s:
        s.enter("R36_End")
        assert s.verify_chunk(BLOCKS["context"]).json().get("success") is True
        assert s.verify_chunk("end").json().get("success") is True
        step = s.post("commands", {"command": 'lemma z: "True" by simp', "timeout": 30}).json()
        assert ENDED in str(step), step
        chunk = s.verify_chunk('lemma z: "True" by simp').json()
        assert ENDED in str(chunk), chunk


def test_record_a_failed_block_opener(api: Api) -> None:
    """Recorded, not asserted (FIX_PLAN_V4 U5): after a failed `context nonexistent begin`
    Isabelle may end the theory at the next `end` while the syntactic count does not."""
    with api.session(label="live-r36-failed") as s:
        s.enter("R36_Failed")
        opener = s.verify_chunk("context ips_nonexistent begin").json()
        closer = s.verify_chunk("end").json()
        after = s.post("commands", {"command": 'lemma w: "True" by simp', "timeout": 30}).json()
        print(
            "\nfailed opener:",
            opener.get("success"),
            "| end:",
            closer.get("success"),
            "| step after:",
            after.get("success"),
            (after.get("error") or "")[:160],
        )

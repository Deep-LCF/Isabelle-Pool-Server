"""REPL-35 (round 3, U4), live: a step's own commands are the spans its text adds a proper
token to. Text that does not start with a command keyword joins the previous command,
which Isabelle re-parses; that command is now the step's own, so its error fails the step
and a rollback restores it. Before the fix (claude-work/2026-11-15-review-round2-
implementation/): `xyz` after `lemma a: "True" by simp` answered success with no messages
and stayed in the document."""

from __future__ import annotations

from .support import Api

CLOSED = 'lemma a: "True" by simp'


def _source(s) -> str:  # type: ignore[no-untyped-def]
    return s.get("source").json().get("source") or ""


def test_a_glued_step_fails_and_is_rolled_back(api: Api) -> None:
    with api.session(label="live-r35-step") as s:
        s.enter("R35_Step")
        assert s.command(CLOSED).get("success") is True
        r = s.post("commands", {"command": "xyz", "timeout": 30}).json()
        assert r.get("success") is False, r
        assert any(m.get("sev") == "error" for m in r.get("messages") or []), r
        # permissive: a failed step stays until the client rolls it back; strict rolls it
        # back in the same call (owner O15). Either way the merged command is restored.
        if r.get("state") != "rolled_back":
            assert s.post("rollback").status_code == 200
        src = _source(s)
        assert "xyz" not in src and src.rstrip().endswith("by simp"), src[-200:]


def test_a_glued_chunk_fails_and_leaves_the_source_unchanged(api: Api) -> None:
    with api.session(label="live-r35-chunk") as s:
        s.enter("R35_Chunk")
        assert s.verify_chunk(CLOSED).json().get("success") is True
        before = _source(s)
        r = s.verify_chunk('xyz\nlemma c: "True" by simp').json()
        assert r.get("success") is False, r
        assert _source(s) == before


def test_comment_and_multi_command_steps_answer_as_before(api: Api) -> None:
    with api.session(label="live-r35-ok") as s:
        s.enter("R35_Ok")
        assert s.command(CLOSED).get("success") is True
        for text in (
            "(* a note *)",
            "\\<comment> \\<open>a formal note\\<close>",
            '(* lead *) lemma c3: "True" by simp',
            'lemma m1: "True" by simp\nlemma m2: "True" by simp',
        ):
            r = s.post("commands", {"command": text, "timeout": 30}).json()
            assert r.get("success") is True, (text, r)
            assert not [m for m in r.get("messages") or [] if m.get("sev") == "error"], (text, r)

"""REPL-25 (S12, D9), live: a warning then an error in one command fails; a diagnostic after
a warning answers success; rollback with nothing to roll back still answers 409."""

from __future__ import annotations

from .support import Api


def test_warn_then_fail_fails_and_a_diagnostic_after_a_warning_succeeds(api: Api) -> None:
    with api.session(label="live-repl25") as s:
        s.enter("Warn_Fail")
        bad = s.command('lemma bad: "rev xs = (xs::nat list)" by (simp add: rev_rev_ident)')
        sevs = [m["sev"] for m in bad.get("messages", [])]
        print(f"\nwarn-then-fail messages: {sevs}")
        assert bad.get("success") is False, bad
        assert "error" in sevs, bad
        warn = s.command('lemma w: "rev (rev xs) = (xs::nat list)" by (simp add: rev_rev_ident)')
        assert warn.get("success") is True, warn
        diag = s.post("diagnostic", {"command": "thm w"})
        assert diag.status_code == 200 and diag.json().get("success") is True, diag.text[:300]


def test_rollback_with_nothing_to_roll_back_is_409(api: Api) -> None:
    with api.session(label="live-rollback") as s:
        s.enter("Rollback_Empty")
        first = s.post("rollback", {})  # removes the header edit enter_theory made
        assert first.status_code == 200, first.text[:300]
        assert "Rollback_Empty" not in first.json().get("output", "")  # no other command's output
        second = s.post("rollback", {})  # nothing left
        assert second.status_code == 409, second.text[:300]

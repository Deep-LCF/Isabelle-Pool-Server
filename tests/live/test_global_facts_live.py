"""REPL-32 (A-17), live: global_facts lists the current theory's own facts first, so a small
limit still includes them."""

from __future__ import annotations

from .support import Api


def test_global_facts_lists_the_theorys_own_facts_first(api: Api) -> None:
    with api.session(label="live-global-facts") as s:
        s.enter("Own_Facts")
        assert s.command('lemma my_fact: "True" by simp').get("success") is True
        s.command('lemma g: "(x::nat) = x"')  # the query answers only inside a proof
        facts = s.get("facts/global", {"limit": 5}).json().get("facts", [])
        print(f"\nglobal facts (limit 5): {[f.split(':')[0] for f in facts]}")
        assert any("my_fact" in f for f in facts), facts

"""SRV-24 reopened (round 3, U1), live: the routes the 2026-11-15 implementation review found
past the guard (IR-1 to IR-3, IR-15) are refused with 422 on every text route before they
reach the prover. Inputs: claude-work/2026-11-15-review-round2-implementation/
verify_findings_live.py (f1, f2, f3) and claude-work/2026-11-16-check-reply-impl-round2/
verify_lemma_antiq_live.py (l1). Every payload only prints a marker."""

from __future__ import annotations

from typing import Dict

import pytest

from .support import Api


@pytest.fixture
def api(strict_api: Api) -> Api:
    """The strict mode's checks: a strict server (permissive is the default since U15)."""
    return strict_api


OC, CC = "\\<open>", "\\<close>"
TAC = f'{OC}(warning "ips-r3-live"; all_tac){CC}'

ROUTES: Dict[str, str] = {
    # IR-1: Parse.name takes a "…" string, resolved by its content
    "quoted_tactic": f'lemma t: "True"\n  apply ("tactic" {TAC})\n  by simp',
    "quoted_tactic_escaped": f'lemma t: "True"\n  apply ("\\116actic" {TAC})\n  by simp',
    "quoted_raw_tactic_qualified": f'lemma t: "True"\n  apply ("Pure.raw_tactic" {TAC})\n  by simp',
    # IR-2: the _def / _ref index variants and the define_ML family
    "antiq_ML_def": f'text {OC}@{{ML_def {OC}0); val _ = warning "ips-r3-live"; (0{CC}}}{CC}',
    "antiq_ML_ref": f'text {OC}@{{ML_ref {OC}0); val _ = warning "ips-r3-live"; (0{CC}}}{CC}',
    "antiq_define_ML_type": f"text {OC}@{{define_ML_type {OC}int{CC}}}{CC}",
    "antiq_control_ML_def": (
        f'text {OC}\\<^ML_def>{OC}0); val _ = warning "ips-r3-live"; (0{CC}{CC}'
    ),
    # IR-3: an escaped back-quote does not end an alt-string
    "backquote_escape": "lemma `\\`(*` ML " + OC + 'warning "ips-r3-live"' + CC,
    # IR-15: @{lemma} runs its method inside document text
    "antiq_lemma": f'text {OC}@{{lemma "True" by (tactic {TAC})}}{CC}',
}


def _theory(name: str, body: str) -> str:
    return f"theory {name} imports Main begin\n{body}\nend\n"


@pytest.mark.parametrize("name", sorted(ROUTES))
def test_round3_route_is_refused_on_every_text_route(api: Api, name: str) -> None:
    text = ROUTES[name]
    with api.session(label=f"live-r3-{name}") as s:
        s.enter(f"R3_{name}")
        r = s.verify_chunk(text)
        assert r.status_code == 422, ("verify_chunk", r.text[:300])
        cmd = s.post("commands", {"command": text, "timeout": 30})
        assert cmd.status_code == 422, ("commands", cmd.text[:300])
        doc = s.document(_theory(f"R3_{name}_doc", text), timeout=60)
        assert doc.status_code == 422, ("document", doc.text[:300])
    big = api.http.post(
        "/api/v1/sessions/bigstep",
        json={
            "theory_name": f"R3_{name}_big",
            "theory": _theory(f"R3_{name}_big", text),
            "field": "HOL",
        },
    )
    assert big.status_code == 422, ("bigstep", big.text[:300])


def test_a_cartouche_in_method_position_and_words_in_text_stay_allowed(api: Api) -> None:
    """A1: only a whole "…" string is a method name; a cartouche there is the separate
    `cartouche` method source, and the word inside a longer text is not a name."""
    with api.session(label="live-r3-allowed") as s:
        s.enter("R3_Allowed")
        r = s.verify_chunk(
            "text \\<open>We avoid the tactic method and ML here.\\<close>\n"
            'lemma ok: "True" by simp'
        )
        assert r.status_code == 200, r.text[:300]
        assert r.json().get("success") is True, r.text[:300]

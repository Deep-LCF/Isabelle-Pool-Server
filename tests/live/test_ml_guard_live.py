"""SRV-24, live: every census route that ran ML before the fix is now refused with 422
before it reaches the prover (the unit table is tests/test_ml_guard_census.py)."""

from __future__ import annotations

import pytest

from .support import Api


@pytest.fixture
def api(strict_api: Api) -> Api:
    """The strict mode's checks: a strict server (permissive is the default since U15)."""
    return strict_api


# The texts that ran ML on 2026-11-15 before the fix (harmless markers; claude-work round-2
# s3e_census_probe.json), plus the builder's original tactic probe.
ROUTES = {
    "tactic": (
        'lemma t: "True"\n'
        '  apply (tactic \\<open>(warning "ips-live"; all_tac)\\<close>)\n  by simp'
    ),
    "raw_tactic": (
        'lemma c1: "True"\n'
        '  apply (raw_tactic \\<open>(warning "ips-live"; all_tac)\\<close>)\n  by simp'
    ),
    "antiq_ML": 'text \\<open>@{ML \\<open>()); val _ = warning "ips-live"; (()\\<close>}\\<close>',
    "antiq_escaped": (
        'text \\<open>@{"\\077L" \\<open>()); val _ = warning "ips-live"; (()\\<close>}\\<close>'
    ),
    "antiq_string_escape": (
        'text "\\064{ML \\<open>()); val _ = warning \\"ips-live\\"; (()\\<close>}"'
    ),
    "antiq_in_comment": (
        'lemma c2: "True" \\<comment> \\<open>@{ML \\<open>()); val _ = warning "ips-live"; '
        "(()\\<close>}\\<close>\n  by simp"
    ),
    "code_printing": (
        'definition ips_c :: bool where "ips_c = True"\n'
        "code_printing constant ips_c \\<rightharpoonup> (SML) "
        '\\<open>(warning "ips-live"; true)\\<close>\nvalue [code] "ips_c"'
    ),
    "comment_in_string": (
        "lemma \"x = (''(*'')\" by simp\nML \\<open>warning \"ips-live\"\\<close>\n"
        "lemma \"y = (''*)'')\" by simp"
    ),
}


@pytest.mark.parametrize("name", sorted(ROUTES))
def test_census_route_is_refused_before_the_prover(api: Api, name: str) -> None:
    with api.session(label=f"live-guard-{name}") as s:
        s.enter(f"Guard_{name}")
        r = s.verify_chunk(ROUTES[name])
        assert r.status_code == 422, r.text[:300]
        assert "ips-live" not in r.text or "code-executing" in r.text
        cmd = s.post("commands", {"command": ROUTES[name], "timeout": 30})
        assert cmd.status_code == 422, cmd.text[:300]


def test_bigstep_refuses_an_ml_antiquotation(api: Api) -> None:
    text = (
        "theory Guard_Big imports Main begin\n"
        'text \\<open>@{ML \\<open>()); val _ = error "ips-live"; (()\\<close>}\\<close>\n'
        'lemma "True" by simp\nend\n'
    )
    r = api.http.post(
        "/api/v1/sessions/bigstep",
        json={"theory_name": "Guard_Big", "theory": text, "field": "HOL"},
    )
    assert r.status_code == 422, r.text[:300]


def test_diagnostic_refuses_an_antiquotation_in_a_formal_comment(api: Api) -> None:
    with api.session(label="live-guard-diag") as s:
        s.enter("Guard_Diag")
        r = s.post(
            "diagnostic",
            {"command": 'thm refl \\<comment> \\<open>@{"\\077L" \\<open>()\\<close>}\\<close>'},
        )
        assert r.status_code == 422, r.text[:300]
        ok = s.post("diagnostic", {"command": "thm refl"})
        assert ok.status_code == 200, ok.text[:300]

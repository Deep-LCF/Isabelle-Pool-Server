"""SRV-25 (round 3, U14; S3f with the owner's S3f-D1 to D4), live: in the strict mode,
big-step's server-written check theory refuses every cheat route of the census and keeps
honest constructs verified. Adapted from the evaluation's theories
(claude-work/2026-11-15-research-decision-evaluations/s3f_eval/main/, EVAL_S3F.md §4.1)."""

from __future__ import annotations

from typing import Dict

import pytest

from .support import Api

pytestmark = pytest.mark.heavy  # every case runs an isabelle build


@pytest.fixture
def api(strict_api: Api) -> Api:
    """The strict mode's checks: a strict server (permissive is the default since U15)."""
    return strict_api


MARK = "IPS strict check (S3f)"

from .verdict_corpus import S3F_CHEATS as CHEATS  # one copy
from .verdict_corpus import S3F_HONEST as HONEST


def _big(api: Api, name: str, body: str) -> dict:
    text = f"theory {name} imports Main begin\n{body}\nend\n"
    r = api.http.post(
        "/api/v1/sessions/bigstep",
        timeout=900,
        json={"theory_name": name, "theory": text, "field": "HOL"},
    )
    assert r.status_code == 200, r.text[:300]
    return r.json()


@pytest.mark.parametrize("case", sorted(HONEST))
def test_honest_constructs_still_verify(api: Api, case: str) -> None:
    body = _big(api, f"S3f_H_{case}", HONEST[case])
    assert body.get("theory_verified") is True, (body.get("error") or "")[-800:]


@pytest.mark.parametrize("case", sorted(CHEATS))
def test_every_cheat_route_is_refused_with_the_checks_message(api: Api, case: str) -> None:
    body = _big(api, f"S3f_C_{case}", CHEATS[case])
    assert body.get("theory_verified") is False, body
    assert MARK in (body.get("error") or ""), (body.get("error") or "")[-800:]

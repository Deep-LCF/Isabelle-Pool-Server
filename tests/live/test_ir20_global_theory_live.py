"""IR-20 (round 3 review; SRV-27 reopened), live: a big-step `theory_name` that Isabelle
declares global (`Main`, `Complex_Main`, `Pure`) resolved to the library's theory, so the
submitted file was never read and came back verified, in both modes. It is refused with 422.
A theory named like a library theory that is not global (`List`) is the user's own theory:
the permissive build verifies it. The strict check cannot: Isabelle allows one theory of a
base name per ancestry (`Pure/context.ML`, "Duplicate theory name"), so no theory, the check
included, can import it beside `HOL.List`. The answer says so instead of the raw exception
(IR-35)."""

from __future__ import annotations

import pytest

from .support import Api

FALSE = 'theory {n} imports Main begin\nlemma bad: "False" by simp\nend\n'
TRUE = 'theory {n} imports Main begin\nlemma t: "True" by simp\nend\n'


def _big(api: Api, name: str, text: str) -> object:
    return api.http.post(
        "/api/v1/sessions/bigstep",
        timeout=900,
        json={"theory_name": name, "theory": text, "field": "HOL"},
    )


@pytest.mark.parametrize("name", ["Main", "Complex_Main", "Pure"])
def test_a_global_theory_name_gets_422_permissive(api: Api, name: str) -> None:
    r = _big(api, name, FALSE.format(n=name))
    print(f"\npermissive {name} ->", r.status_code, r.text[:300])  # type: ignore[attr-defined]
    assert r.status_code == 422, r.text[:300]  # type: ignore[attr-defined]


@pytest.mark.parametrize("name", ["Main", "Complex_Main", "Pure"])
def test_a_global_theory_name_gets_422_strict(strict_api: Api, name: str) -> None:
    r = _big(strict_api, name, FALSE.format(n=name))
    print(f"\nstrict {name} ->", r.status_code, r.text[:300])  # type: ignore[attr-defined]
    assert r.status_code == 422, r.text[:300]  # type: ignore[attr-defined]


@pytest.mark.heavy  # runs an isabelle build
def test_a_non_global_library_name_builds_permissive(api: Api) -> None:
    r = _big(api, "List", TRUE.format(n="List"))
    print("\npermissive List ->", r.status_code, r.text[-400:])  # type: ignore[attr-defined]
    assert r.json().get("theory_verified") is True, r.text[-500:]  # type: ignore[attr-defined]


@pytest.mark.heavy  # runs an isabelle build
def test_a_library_name_is_refused_plainly_strict(strict_api: Api) -> None:
    r = _big(strict_api, "List", TRUE.format(n="List"))
    body = r.json()  # type: ignore[attr-defined]
    print("\nstrict List ->", r.status_code, (body.get("error") or "")[:400])
    assert body.get("theory_verified") is False
    assert (body.get("error") or "").startswith("IPS strict check (S3f): theory_name 'List'")

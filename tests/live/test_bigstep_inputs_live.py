"""SRV-27 (round 3, U3; EVAL_S3F R0), live: big-step refuses a crafted `field` and a
`theory_name` with a path before it writes anything, an unknown `field` is refused by the
build with Isabelle's own message, and an honest big-step still builds."""

from __future__ import annotations

import glob

import pytest

from .support import Api

TEXT = 'theory {n} imports Main begin\nlemma inj_false: "False" sorry\nend\n'
V4 = (
    'HOL" + options [quick_and_dirty = true] theories "Shared" session "Dummy" in '
    '"/app/examples/heap_demo_project" = "HOL'
)


def _big(api: Api, name: str, text: str, field: str, timeout: float = 600) -> object:
    return api.http.post(
        "/api/v1/sessions/bigstep",
        timeout=timeout,
        json={"theory_name": name, "theory": text, "field": field},
    )


@pytest.mark.parametrize(
    "field",
    [V4, V4.replace("quick_and_dirty", "skip_proofs")],
    ids=["quick_and_dirty", "skip_proofs"],
)
def test_a_crafted_field_gets_422(api: Api, field: str) -> None:
    r = _big(api, "Shared", TEXT.format(n="Shared"), field)
    assert r.status_code == 422, r.text[:300]  # type: ignore[attr-defined]


def test_a_theory_name_with_a_path_gets_422_and_writes_nothing(api: Api) -> None:
    before = set(glob.glob("/tmp/escaped_probe*"))
    r = _big(api, "../escaped_probe", TEXT.format(n="escaped_probe"), "HOL")
    assert r.status_code == 422, r.text[:300]  # type: ignore[attr-defined]
    assert set(glob.glob("/tmp/escaped_probe*")) == before


@pytest.mark.heavy  # runs an isabelle build
def test_an_unknown_field_is_refused_by_the_build(api: Api) -> None:
    r = _big(
        api,
        "Unknown_Field",
        "theory Unknown_Field imports Main begin\nend\n",
        "HOL-Ips_Nonexistent",
    )
    body = r.json()  # type: ignore[attr-defined]
    print(
        "\nunknown field ->",
        r.status_code,  # type: ignore[attr-defined]
        (body.get("error") or body.get("detail") or "")[-300:],
    )
    assert body.get("theory_verified") is not True


@pytest.mark.heavy  # runs an isabelle build
def test_an_honest_bigstep_still_builds(api: Api) -> None:
    r = _big(
        api,
        "Honest_Big",
        'theory Honest_Big imports Main begin\nlemma t: "True" by simp\nend\n',
        "HOL",
    )
    assert r.json().get("theory_verified") is True, r.text[-500:]  # type: ignore[attr-defined]

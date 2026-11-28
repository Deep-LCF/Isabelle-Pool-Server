"""SRV-24 reopened (round 3, FIX_PLAN_V4 U1): the routes the 2026-11-15 implementation
review found past the guard, each refused on every text endpoint, plus the lexing table
the IR-3 fix rests on. Live: ``tests/live/test_guard_round3_live.py``; the lexer is also
compared with Isabelle's own in ``tests/live/test_guard_lexer_differential_live.py``.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.app.strict.diagnostic_guard import find_ml_antiquotation, is_ml_antiquotation
from server.app.strict.input_guards import command_skeleton, find_code_execution

from tests.test_ml_guard_census import MODELS


@pytest.fixture(autouse=True)
def _strict_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """These are the strict mode's tests (ISABELLE_ALLOW_ML_COMMANDS=false); permissive is the
    server default since U15 (owner MD0), so the mode is set here."""
    from server.app.strict import input_guards  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(input_guards.Server, "ALLOW_ML_COMMANDS", False, raising=False)


OC, CC = "\\<open>", "\\<close>"
TAC = f"{OC}all_tac{CC}"

# (route, Isabelle2026 source, text)
ROUND3 = [
    ("IR-1: quoted method name", "Pure/Isar/parse.ML:258-260; method.ML:694",
     f'lemma "True"\n  apply ("tactic" {TAC})\n  by simp'),
    ("IR-1: decimal-escaped method name", "Pure/General/symbol_pos.ML:115-118",
     f'lemma "True"\n  apply ("\\116actic" {TAC})\n  by simp'),
    ("IR-1: quoted qualified raw_tactic", "Pure/Isar/method.ML:819",
     f'lemma "True"\n  apply ("Pure.raw_tactic" {TAC})\n  by simp'),
    ("IR-1: escaped quote inside the name string", "Pure/General/symbol_pos.ML:115-118",
     f'lemma "True"\n  apply ("\\116act\\105c" {TAC})\n  by simp'),
    ("IR-2: @{ML_def}", "Pure/General/latex.ML:230-231",
     f'text {OC}@{{ML_def {OC}0{CC}}}{CC}'),
    ("IR-2: @{ML_ref}", "Pure/General/latex.ML:230-231",
     f'text {OC}@{{ML_ref {OC}0{CC}}}{CC}'),
    ("IR-2: \\<^ML_def> control form", "Pure/General/latex.ML:230-231",
     f'text {OC}\\<^ML_def>{OC}0{CC}{CC}'),
    ("IR-2: @{define_ML_type}", "Pure/Thy/document_antiquotations.ML:402",
     f'text {OC}@{{define_ML_type {OC}int{CC}}}{CC}'),
    ("IR-3: escaped back-quote before ML", "Pure/General/symbol_pos.ML:115-118",
     'lemma `\\`(*` ML ' + OC + '()' + CC),
    ("IR-3: escaped backslash ends the alt-string", "Pure/General/symbol_pos.ML:115-118",
     'lemma `a\\\\` ML ' + OC + '()' + CC),
    ("IR-15: @{lemma … by method}", "Pure/Thy/document_antiquotations.ML:256-264",
     f'text {OC}@{{lemma "True" by (tactic {TAC})}}{CC}'),
]

# Every ML-running antiquotation of Isabelle2026 (document_antiquotations.ML:394-405 with
# latex.ML:230-231): five bases in three index variants, and six define_ML*.
ML_ANTIQUOTATIONS = [base + suffix
                     for base in ("ML", "ML_infix", "ML_type", "ML_structure", "ML_functor")
                     for suffix in ("", "_def", "_ref")] + [
    "define_ML", "define_ML_infix", "define_ML_type", "define_ML_exception",
    "define_ML_structure", "define_ML_functor"]

ALLOWED = [
    f'text {OC}We avoid the tactic method and ML here.{CC}\nlemma "True" by simp',
    'lemma "\'\'tactic\'\' = \'\'tactic\'\'" by simp',
    'lemma "tactics = tactic_list" by simp',
    f'lemma "True"\n  apply {OC}simp{CC}\n  done',  # a cartouche in method position
    'lemma "True" by (simp add: "refl")',
    f'text {OC}@{{ML_text {OC}fn x => x{CC}}} and \\<^ML_text>{OC}y{CC}{CC}',
    f'text {OC}\\<^lemma>{OC}True{CC}{CC}',  # the control form cannot carry `by`
    'lemma `\\`tactic\\`` "True" by simp',
]

# (text, expected skeleton): Isabelle's escapes in strings and alt-strings
LEXING = [
    ('a "b\\"c" d', 'a "" d'),
    ('a `b\\`c` d', 'a `` d'),
    ('a `b\\\\` ML', 'a `` ML'),
    ('a "x\\\\" ML', 'a "" ML'),
    ('a "\\065\\066" b', 'a "" b'),
    ('a "(*" ML "*)"', 'a "" ML ""'),
    (f'a {OC}"{CC} ML', f'a {OC}› ML'),  # the skeleton closes every cartouche as ›
    ('a (* `x *) ML', 'a  ML'),
    ('a "line1\nline2" b', 'a "\n" b'),
]


@pytest.mark.parametrize("route,source,text", ROUND3, ids=[r[0] for r in ROUND3])
def test_round3_route_is_found(route: str, source: str, text: str) -> None:
    assert find_code_execution(text) is not None, (route, source)


@pytest.mark.parametrize("endpoint", sorted(MODELS))
@pytest.mark.parametrize("route,source,text", ROUND3, ids=[r[0] for r in ROUND3])
def test_round3_route_is_refused_on_every_text_endpoint(endpoint: str, route: str,
                                                        source: str, text: str) -> None:
    with pytest.raises(ValidationError, match="code-executing"):
        MODELS[endpoint](text)


@pytest.mark.parametrize("name", ML_ANTIQUOTATIONS)
def test_every_ml_antiquotation_is_refused_in_both_forms(name: str) -> None:
    assert is_ml_antiquotation(name) and is_ml_antiquotation(f"Pure.{name}")
    assert find_ml_antiquotation(f"text {OC}@{{{name} {OC}x{CC}}}{CC}") == "@{" + name
    assert find_ml_antiquotation(f"text {OC}\\<^{name}>{OC}x{CC}{CC}") == f"\\<^{name}>"


def test_ml_text_and_other_antiquotations_stay_allowed() -> None:
    for name in ("ML_text", "term", "thm", "const", "typ", "text", "file"):
        assert not is_ml_antiquotation(name), name


@pytest.mark.parametrize("text", ALLOWED)
def test_allowed_text_passes(text: str) -> None:
    assert find_code_execution(text) is None
    for build in MODELS.values():
        build(text)


@pytest.mark.parametrize("text,skeleton", LEXING)
def test_literals_are_lexed_as_isabelle_does(text: str, skeleton: str) -> None:
    assert command_skeleton(text) == skeleton


def test_documented_false_positives_are_refused() -> None:
    """A string whose whole content is a refused method name, and any @{lemma}."""
    assert find_code_execution('term "tactic"') == '"tactic"'
    assert find_code_execution(f'text {OC}@{{lemma "True" by simp}}{CC}') == "@{lemma"

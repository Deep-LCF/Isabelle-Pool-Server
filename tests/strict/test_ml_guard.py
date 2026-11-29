"""The ML-execution guard of the strict mode (``strict/input_guards.py``): every route and text
endpoint refuses ML, its antiquotations and the census's commands, lexed as Isabelle lexes literals
and comments; the documented false positives are refused too."""

from __future__ import annotations

from typing import Any, Callable, Dict

import pytest
from pydantic import ValidationError

from server.app.api.v1.schemas.execution_models import (
    BigStepTheoryRequest,
    ChunkVerifyRequest,
    CommandRequest,
    DocumentLoadRequest,
)
from server.app.api.v1.schemas.fill_models import FillSorriesRequest
from server.app.api.v1.schemas.inspection_models import DiagnosticRequest
from server.app.strict.diagnostic_guard import find_ml_antiquotation, is_ml_antiquotation
from server.app.strict.input_guards import command_skeleton, find_code_execution

# SRV-24: the ML-execution guard after the 2026-11-15 census of Isabelle2026.
#
# The census table below is the record of every route from submitted text into ML that
# the census found, with where Isabelle defines it and how the guard handles it. Each
# refused route must give 422 on every text endpoint's request model; the false-positive
# fixtures must still pass. Live evidence: ``tests/live/test_ml_guard_live.py``.


@pytest.fixture(autouse=True)
def _strict_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """These are the strict mode's tests (ISABELLE_ALLOW_ML_COMMANDS=false); permissive is the
    server default since U15 (owner MD0), so the mode is set here."""
    from server.app.strict import input_guards  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(input_guards.Server, "ALLOW_ML_COMMANDS", False, raising=False)


# (route, Isabelle2026 source, guard layer, example text); "open" means ML ran live on
# 2026-11-15 before this change (claude-work round-2 s3e_census_probe.json).
CENSUS = [
    (
        "method tactic",
        "Pure/Isar/method.ML:817",
        "keyword",
        'lemma "True"\n  apply (tactic \\<open>all_tac\\<close>)\n  by simp',
    ),
    (
        "method tactic, qualified",
        "Pure/Isar/method.ML:817",
        "keyword",
        'lemma "True"\n  apply (Pure.tactic \\<open>all_tac\\<close>)\n  by simp',
    ),
    (
        "method raw_tactic",
        "Pure/Isar/method.ML:819",
        "keyword",
        'lemma "True"\n  apply (raw_tactic \\<open>all_tac\\<close>)\n  by simp',
    ),
    (
        "code_printing target text",
        "Tools/Code/code_target.ML:784",
        "keyword",
        "code_printing constant c \\<rightharpoonup> (SML) \\<open>true\\<close>",
    ),
    (
        "@{ML} antiquotation",
        "Pure/Thy/document_antiquotations.ML:393",
        "antiquotation",
        "text \\<open>@{ML \\<open>()\\<close>}\\<close>",
    ),
    (
        "@{ML} with a space",
        "Pure/Thy/document_antiquotations.ML:393",
        "antiquotation",
        "text \\<open>@{ ML \\<open>()\\<close>}\\<close>",
    ),
    (
        '@{"ML"} quoted name',
        "Pure/Thy/document_antiquotations.ML:393",
        "antiquotation",
        'text \\<open>@{"ML" \\<open>()\\<close>}\\<close>',
    ),
    (
        '@{"\\077L"} escaped name',
        "Pure/Thy/document_antiquotations.ML:393",
        "antiquotation",
        'text \\<open>@{"\\077L" \\<open>()\\<close>}\\<close>',
    ),
    (
        "@{(* c *) ML} comment before the name",
        "Pure/Thy/document_antiquotations.ML:393",
        "antiquotation",
        "text \\<open>@{(* c *) ML \\<open>()\\<close>}\\<close>",
    ),
    (
        "\\064{ML} in the string form of text",
        "Pure/Thy/document_antiquotations.ML:393",
        "antiquotation",
        'text "\\064{ML \\<open>()\\<close>}"',
    ),
    (
        "\\<^ML> control antiquotation",
        "Pure/Thy/document_antiquotations.ML:393",
        "antiquotation",
        "text \\<open>\\<^ML>\\<open>()\\<close>\\<close>",
    ),
    (
        "@{ML_type}",
        "Pure/Thy/document_antiquotations.ML:395",
        "antiquotation",
        "text \\<open>@{ML_type \\<open>unit\\<close>}\\<close>",
    ),
    (
        "@{ML_infix}",
        "Pure/Thy/document_antiquotations.ML:394",
        "antiquotation",
        "text \\<open>@{ML_infix \\<open>+\\<close>}\\<close>",
    ),
    (
        "@{ML_structure}",
        "Pure/Thy/document_antiquotations.ML:396",
        "antiquotation",
        "text \\<open>@{ML_structure \\<open>List\\<close>}\\<close>",
    ),
    (
        "@{ML_functor}",
        "Pure/Thy/document_antiquotations.ML:397",
        "antiquotation",
        "text \\<open>@{ML_functor \\<open>Table\\<close>}\\<close>",
    ),
    (
        "@{define_ML}",
        "Pure/Thy/document_antiquotations.ML:399",
        "antiquotation",
        "text \\<open>@{define_ML \\<open>x\\<close>}\\<close>",
    ),
    (
        "antiquotation in a formal comment",
        "Pure/Thy/document_antiquotations.ML:393",
        "antiquotation",
        'lemma "True" \\<comment> \\<open>@{ML \\<open>()\\<close>}\\<close>\n  by simp',
    ),
    (
        'ML command hidden by "(*" in a string',
        "the guard's own comment pass (SRV-24)",
        "keyword",
        "lemma \"x = (''(*'')\" by simp\nML \\<open>()\\<close>\nlemma \"y = (''*)'')\" by simp",
    ),
    # commands listed before the census: one representative each
    ("ML command", "Pure/ML/ml_file.ML, Pure/Pure.thy", "keyword", "ML \\<open>()\\<close>"),
    (
        "method_setup",
        "Pure/Pure.thy:321",
        "keyword",
        "method_setup m = \\<open>Scan.succeed (K all_tac)\\<close>",
    ),
    (
        "compile_generated_files",
        "Pure/Pure.thy:184",
        "keyword",
        'compile_generated_files "x" where \\<open>fn _ => ()\\<close>',
    ),
]


FALSE_POSITIVES = [
    'lemma tactic_lemma: "True" by simp',
    "lemma \"''tactic'' = ''tactic''\" by simp",
    '(* tactic, raw_tactic, code_printing *) lemma "True" by simp',
    '(* a quote " inside a comment *) lemma "True" by simp',
    'text \\<open>tactics are applied with apply; see @{thm refl} and @{term "x"}\\<close>',
    (
        "text \\<open>@{ML_text \\<open>fn x => x\\<close>} and "
        "\\<^ML_text>\\<open>y\\<close>\\<close>"
    ),
    "text \\<open>\\<^term>\\<open>x\\<close> and \\<^const>\\<open>True\\<close>\\<close>",
    'lemma "x = x" by (simp add: refl)',
]


MODELS: Dict[str, Callable[[str], Any]] = {
    "commands": lambda t: CommandRequest(command=t),
    "document": lambda t: DocumentLoadRequest(text=t),
    "bigstep": lambda t: BigStepTheoryRequest(theory_name="T", theory=t),
    "verify_chunk": lambda t: ChunkVerifyRequest(chunk=t),
    "fill": lambda t: FillSorriesRequest(text=t),
}


@pytest.mark.parametrize("route,source,layer,text", CENSUS, ids=[c[0] for c in CENSUS])
def test_census_route_is_found(route: str, source: str, layer: str, text: str) -> None:
    found = find_code_execution(text)
    assert found is not None, (route, source)
    if layer == "antiquotation":
        assert found.startswith(("@{", "\\<^")), found


@pytest.mark.parametrize("endpoint", sorted(MODELS))
@pytest.mark.parametrize("route,source,layer,text", CENSUS, ids=[c[0] for c in CENSUS])
def test_census_route_is_refused_on_every_text_endpoint(
    endpoint: str, route: str, source: str, layer: str, text: str
) -> None:
    with pytest.raises(ValidationError, match="code-executing"):
        MODELS[endpoint](text)


@pytest.mark.parametrize("text", FALSE_POSITIVES)
def test_ordinary_text_passes(text: str) -> None:
    assert find_code_execution(text) is None
    for build in MODELS.values():
        build(text)


def test_documented_false_positives_are_refused() -> None:
    """A fact named `tactic` (the class of a fact named `setup`), and `@{ML …}` inside a
    plain comment, which Isabelle never evaluates: the antiquotation scan reads raw text."""
    assert find_code_execution('lemma tactic: "True" by simp') == "tactic"
    assert find_code_execution('(* @{ML x} *) lemma "True" by simp') == "@{ML"


def test_diagnostic_refuses_an_antiquotation_in_a_formal_comment() -> None:
    DiagnosticRequest(command="thm refl")
    with pytest.raises(ValidationError, match="disallowed keyword 'ML'"):
        DiagnosticRequest(command="thm refl \\<comment> \\<open>@{ML \\<open>()\\<close>}\\<close>")
    with pytest.raises(ValidationError, match="antiquotation"):  # the escaped name: new path
        DiagnosticRequest(
            command='thm refl \\<comment> \\<open>@{"\\077L" \\<open>()\\<close>}\\<close>'
        )
    with pytest.raises(ValidationError, match="tactic"):
        DiagnosticRequest(command="print_methods tactic")


def test_the_switch_still_allows_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    from server.app.strict import input_guards  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(input_guards.Server, "ALLOW_ML_COMMANDS", True, raising=False)
    for _, _, _, text in CENSUS:
        assert input_guards.reject_code_execution(text) == text


# SRV-24 reopened (round 3, FIX_PLAN_V4 U1): the routes the 2026-11-15 implementation
# review found past the guard, each refused on every text endpoint, plus the lexing table
# the IR-3 fix rests on. Live: ``tests/live/test_guard_round3_live.py``; the lexer is also
# compared with Isabelle's own in ``tests/live/test_guard_lexer_differential_live.py``.

OC, CC = "\\<open>", "\\<close>"


TAC = f"{OC}all_tac{CC}"


# (route, Isabelle2026 source, text)
ROUND3 = [
    (
        "IR-1: quoted method name",
        "Pure/Isar/parse.ML:258-260; method.ML:694",
        f'lemma "True"\n  apply ("tactic" {TAC})\n  by simp',
    ),
    (
        "IR-1: decimal-escaped method name",
        "Pure/General/symbol_pos.ML:115-118",
        f'lemma "True"\n  apply ("\\116actic" {TAC})\n  by simp',
    ),
    (
        "IR-1: quoted qualified raw_tactic",
        "Pure/Isar/method.ML:819",
        f'lemma "True"\n  apply ("Pure.raw_tactic" {TAC})\n  by simp',
    ),
    (
        "IR-1: escaped quote inside the name string",
        "Pure/General/symbol_pos.ML:115-118",
        f'lemma "True"\n  apply ("\\116act\\105c" {TAC})\n  by simp',
    ),
    ("IR-2: @{ML_def}", "Pure/General/latex.ML:230-231", f"text {OC}@{{ML_def {OC}0{CC}}}{CC}"),
    ("IR-2: @{ML_ref}", "Pure/General/latex.ML:230-231", f"text {OC}@{{ML_ref {OC}0{CC}}}{CC}"),
    (
        "IR-2: \\<^ML_def> control form",
        "Pure/General/latex.ML:230-231",
        f"text {OC}\\<^ML_def>{OC}0{CC}{CC}",
    ),
    (
        "IR-2: @{define_ML_type}",
        "Pure/Thy/document_antiquotations.ML:402",
        f"text {OC}@{{define_ML_type {OC}int{CC}}}{CC}",
    ),
    (
        "IR-3: escaped back-quote before ML",
        "Pure/General/symbol_pos.ML:115-118",
        "lemma `\\`(*` ML " + OC + "()" + CC,
    ),
    (
        "IR-3: escaped backslash ends the alt-string",
        "Pure/General/symbol_pos.ML:115-118",
        "lemma `a\\\\` ML " + OC + "()" + CC,
    ),
    (
        "IR-15: @{lemma … by method}",
        "Pure/Thy/document_antiquotations.ML:256-264",
        f'text {OC}@{{lemma "True" by (tactic {TAC})}}{CC}',
    ),
]


# Every ML-running antiquotation of Isabelle2026 (document_antiquotations.ML:394-405 with
# latex.ML:230-231): five bases in three index variants, and six define_ML*.
ML_ANTIQUOTATIONS = [
    base + suffix
    for base in ("ML", "ML_infix", "ML_type", "ML_structure", "ML_functor")
    for suffix in ("", "_def", "_ref")
] + [
    "define_ML",
    "define_ML_infix",
    "define_ML_type",
    "define_ML_exception",
    "define_ML_structure",
    "define_ML_functor",
]


ALLOWED = [
    f'text {OC}We avoid the tactic method and ML here.{CC}\nlemma "True" by simp',
    "lemma \"''tactic'' = ''tactic''\" by simp",
    'lemma "tactics = tactic_list" by simp',
    f'lemma "True"\n  apply {OC}simp{CC}\n  done',  # a cartouche in method position
    'lemma "True" by (simp add: "refl")',
    f"text {OC}@{{ML_text {OC}fn x => x{CC}}} and \\<^ML_text>{OC}y{CC}{CC}",
    f"text {OC}\\<^lemma>{OC}True{CC}{CC}",  # the control form cannot carry `by`
    'lemma `\\`tactic\\`` "True" by simp',
]


# (text, expected skeleton): Isabelle's escapes in strings and alt-strings
LEXING = [
    ('a "b\\"c" d', 'a "" d'),
    ("a `b\\`c` d", "a `` d"),
    ("a `b\\\\` ML", "a `` ML"),
    ('a "x\\\\" ML', 'a "" ML'),
    ('a "\\065\\066" b', 'a "" b'),
    ('a "(*" ML "*)"', 'a "" ML ""'),
    (f'a {OC}"{CC} ML', f"a {OC}› ML"),  # the skeleton closes every cartouche as ›
    ("a (* `x *) ML", "a  ML"),
    ('a "line1\nline2" b', 'a "\n" b'),
]


@pytest.mark.parametrize("route,source,text", ROUND3, ids=[r[0] for r in ROUND3])
def test_round3_route_is_found(route: str, source: str, text: str) -> None:
    assert find_code_execution(text) is not None, (route, source)


@pytest.mark.parametrize("endpoint", sorted(MODELS))
@pytest.mark.parametrize("route,source,text", ROUND3, ids=[r[0] for r in ROUND3])
def test_round3_route_is_refused_on_every_text_endpoint(
    endpoint: str, route: str, source: str, text: str
) -> None:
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


def test_documented_false_positives_of_strings_and_lemmas_are_refused() -> None:
    """A string whose whole content is a refused method name, and any @{lemma}."""
    assert find_code_execution('term "tactic"') == '"tactic"'
    assert find_code_execution(f'text {OC}@{{lemma "True" by simp}}{CC}') == "@{lemma"

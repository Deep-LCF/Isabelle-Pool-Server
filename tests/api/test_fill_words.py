"""The fill job's words in its response models (``api/v1/schemas/fill_models.py``) are the words
the fill code writes.

Each ``Literal`` list is tied to the code twice:

- to the words the code defines: its constants (``SH_*`` of ``automation/sledgehammer_results``,
  ``OUTCOME_*`` and ``STAGE_*`` of ``fill/``, the verdict words of ``sorry_check/fill_lemmas``) and
  its enums (``StoppedBy``, ``CheckCause`` of ``fill/fill_ends``);
- to what the code writes, read from its syntax tree (``ast``): every value the fill code
  (``server/app/fill/``, ``server/app/sorry_check/``) assigns to the field, as an attribute, a
  dataclass default, a keyword argument or a dict key, with each constant and enum member resolved
  to its word. A write that copies the field from elsewhere (``row.outcome``) is listed below as a
  pass-through; a new kind of write fails the test until it is read and listed.

A field typed by an enum (``stopped_by``, ``final_check.cause``) takes every word of the enum.
"""

from __future__ import annotations

import ast
import importlib
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Set, Tuple, get_args

import pytest

from server.app.api.v1.schemas import fill_models as fm
from server.app.automation import sledgehammer_results
from server.app.fill import fill_model, fill_rows, fill_splits
from server.app.fill.fill_ends import CheckCause, StoppedBy
from server.app.sorry_check import fill_checks, fill_lemmas

ROOT = Path(__file__).resolve().parents[2]
CODE = [
    *sorted((ROOT / "server/app/fill").glob("*.py")),
    *sorted((ROOT / "server/app/sorry_check").glob("*.py")),
]


def _module(path: Path) -> Any:
    return importlib.import_module(".".join(path.relative_to(ROOT).with_suffix("").parts))


def _trees() -> Iterator[Tuple[Any, ast.Module]]:
    for path in CODE:
        yield _module(path), ast.parse(path.read_text(encoding="utf-8"))


def _name(target: ast.expr) -> Optional[str]:
    if isinstance(target, ast.Attribute):
        return target.attr
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant):
        return str(target.slice.value)
    return None


def _writes(tree: ast.Module, field: str) -> Iterator[Tuple[str, ast.expr, ast.AST]]:
    """Every value written to ``field``: ``x.field = v`` (also in a tuple), ``x["field"] = v``,
    a class field's default, ``f(field=v)``, ``{"field": v}``; with the target or the dict
    display it is written into. A bare local name is not the field (``_lemma_writes`` reads
    those)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                elts = tgt.elts if isinstance(tgt, ast.Tuple) else [tgt]
                vals = (
                    node.value.elts
                    if isinstance(tgt, ast.Tuple)
                    and isinstance(node.value, ast.Tuple)
                    and len(node.value.elts) == len(elts)
                    else None
                )
                for i, e in enumerate(elts):
                    if not isinstance(e, ast.Name) and _name(e) == field:
                        yield "assign", vals[i] if vals else node.value, e
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if _name(node.target) == field:
                yield "default", node.value, node.target
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg == field:
                    yield "keyword", kw.value, node
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == field:
                    yield "dict", v, node


_UNRESOLVED = object()


def _lookup(expr: ast.expr, ns: Any) -> Any:
    """A module-level name or a dotted attribute of one (``STAGE_SPLIT``,
    ``fill_splits.STAGE_ISAR``, ``CheckCause.MAX_TOTAL_S``), else _UNRESOLVED."""
    if isinstance(expr, ast.Name):
        return getattr(ns, expr.id, _UNRESOLVED)
    if isinstance(expr, ast.Attribute):
        base = _lookup(expr.value, ns)
        return _UNRESOLVED if base is _UNRESOLVED else getattr(base, expr.attr, _UNRESOLVED)
    return _UNRESOLVED


def _resolve(expr: ast.expr, ns: Any) -> Tuple[Set[Optional[str]], Set[str]]:
    """The words ``expr`` can give (its constants and enum members), and the parts of it that copy
    a value from elsewhere (their source text)."""
    if isinstance(expr, ast.Constant) and (expr.value is None or isinstance(expr.value, str)):
        return {expr.value}, set()
    if isinstance(expr, ast.IfExp):
        a, b = _resolve(expr.body, ns), _resolve(expr.orelse, ns)
        return a[0] | b[0], a[1] | b[1]
    if isinstance(expr, ast.BoolOp):
        words: Set[Optional[str]] = set()
        copies: Set[str] = set()
        for v in expr.values:
            w, c = _resolve(v, ns)
            words, copies = words | w, copies | c
        return words, copies
    if (
        isinstance(expr, ast.Call)
        and ast.unparse(expr.func) in ("fill_ends.word", "word")
        and len(expr.args) == 1
    ):
        return _resolve(expr.args[0], ns)
    value = _lookup(expr, ns)
    if isinstance(value, Enum):
        return {str(value.value)}, set()
    if value is None or isinstance(value, str):
        return {value}, set()
    return set(), {ast.unparse(expr)}


def _field(field: str, keep: Any = None) -> Tuple[Set[Optional[str]], Set[str]]:
    """Every word the fill code writes to ``field`` and the pass-throughs; ``keep(how, value,
    where)`` picks the writes of one field where two share a name."""
    words: Set[Optional[str]] = set()
    copies: Set[str] = set()
    for module, tree in _trees():
        for how, value, where in _writes(tree, field):
            if keep is None or keep(how, value, where):
                w, c = _resolve(value, module)
                words, copies = words | w, copies | c
    return words, copies


def _calls(name: str) -> Iterator[Tuple[Any, ast.Call]]:
    for module, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == name:
                yield module, node


def _arg(call: ast.Call, index: int, keyword: str) -> Optional[ast.expr]:
    if len(call.args) > index:
        return call.args[index]
    return next((kw.value for kw in call.keywords if kw.arg == keyword), None)


def _words(*constants: Any) -> Set[str]:
    return {str(c) for c in constants}


def _prefixed(module: Any, prefix: str) -> Set[str]:
    return {v for k, v in vars(module).items() if k.startswith(prefix) and isinstance(v, str)}


def _literal(alias: Any) -> Set[str]:
    return set(get_args(alias))


SH = _prefixed(sledgehammer_results, "SH_")


# ------------------------------------------------------------------ the lists are the code's words


def test_the_outcome_lists_are_the_codes_outcome_words() -> None:
    fill_words = (
        _prefixed(fill_model, "OUTCOME_")
        | _prefixed(fill_splits, "OUTCOME_")
        | _prefixed(fill_checks, "OUTCOME_")
    )
    assert _literal(fm.FillOutcome) == SH | fill_words
    assert _literal(fm.FillStepOutcome) == SH | {fill_model.OUTCOME_SKIPPED}


def test_the_stage_list_is_the_codes_stage_words() -> None:
    written, copies = _field("stage")
    assert _literal(fm.FillStage) == _prefixed(fill_splits, "STAGE_") | (written - {None})
    assert copies == {"row.stage"}  # the status row copies the row's stage


def test_the_lemma_lists_are_fill_lemmas_words() -> None:
    assert _literal(fm.FillLemmaVerdict) == _words(
        fill_lemmas.PROVED, fill_lemmas.RESTS, fill_lemmas.UNREADABLE
    )
    assert _literal(fm.FillLemmaCause) == _words(
        fill_lemmas.FAILED_PROOF, fill_lemmas.UNNAMED, fill_lemmas.READ_FAILED
    )


def test_the_enum_fields_take_the_enums() -> None:
    assert fm.FillJobBody.model_fields["stopped_by"].annotation == Optional[StoppedBy]
    assert fm.FillFinalCheck.model_fields["cause"].annotation == Optional[CheckCause]


@pytest.mark.parametrize(
    ("model", "field", "alias"),
    [
        (fm.FillRow, "outcome", fm.FillOutcome),
        (fm.FillLeaf, "outcome", fm.FillOutcome),
        (fm.FillStep, "outcome", fm.FillStepOutcome),
        (fm.FillRow, "stage", Optional[fm.FillStage]),
        (fm.FillLeaf, "stage", Optional[fm.FillStage]),
        (fm.FillRow, "cut_by", Optional[fm.FillCutBy]),
        (fm.FillLeaf, "cut_by", Optional[fm.FillCutBy]),
        (fm.FillJobBody, "status", Optional[fm.FillJobStatus]),
        (fm.FillStatusResponse, "status", Optional[fm.FillJobStatus]),
        (fm.FillStartResponse, "status", Optional[fm.FillJobStatus]),
        (fm.FillFinalCheck, "status", fm.FillCheckStatus),
        (fm.FillLemma, "verdict", fm.FillLemmaVerdict),
        (fm.FillLemma, "cause", Optional[fm.FillLemmaCause]),
    ],
)
def test_each_model_field_takes_its_list(model: Any, field: str, alias: Any) -> None:
    assert model.model_fields[field].annotation == alias


def test_a_cancel_without_a_job_answers_status_none() -> None:
    annotation = fm.FillCancelResponse.model_fields["status"].annotation
    assert set(get_args(get_args(annotation)[0])) == _literal(fm.FillJobStatus) | {"none"}


# ------------------------------------------------------------- every word the code writes is listed

#: Writes that copy an outcome from elsewhere: a step's or a row's own (``step.outcome``,
#: ``row.outcome``, ``s.outcome``, ``body['outcome']``) and a step's verdict (``step_verdict``,
#: checked below).
OUTCOME_COPIES = {
    "row.outcome",
    "s.outcome",
    "body['outcome']",
    "step.outcome",
    "step_verdict(check).outcome",
}


def test_every_outcome_the_fill_code_writes_is_listed() -> None:
    written, copies = _field("outcome")
    assert written - {None} <= _literal(fm.FillOutcome), written
    assert None not in written
    assert copies == OUTCOME_COPIES


def test_a_steps_outcome_is_sledgehammers_word_or_skipped() -> None:
    """A step (``StepResult``) takes its outcome where it is built, from Sledgehammer's classified
    answer, from its check's verdict (``StepVerdict``) or from a masked row's outcome."""
    steps = _literal(fm.FillStepOutcome)
    for module, call in _calls("StepResult"):
        value = _arg(call, 1, "outcome")
        assert value is not None, ast.unparse(call)
        words, copies = _resolve(value, module)
        assert words <= steps, ast.unparse(call)
        assert copies <= {"outcome"}, ast.unparse(call)  # _classify_step: classify_sledgehammer's
    for module, call in _calls("StepVerdict"):
        words, copies = _resolve(call.args[1], module)
        assert words <= steps and not copies, ast.unparse(call)
    for module, tree in _trees():  # a step's outcome changed after it was built
        for _how, value, where in _writes(tree, "outcome"):
            base = getattr(where, "value", None)
            if isinstance(base, ast.Name) and base.id in ("step", "st"):
                words, copies = _resolve(value, module)
                assert words <= steps, ast.unparse(value)
                assert copies <= {"step_verdict(check).outcome"}, ast.unparse(value)
    assert set(fill_rows.MASKED) <= steps  # a masked step shows its row's outcome
    tree = ast.parse(Path(sledgehammer_results.__file__).read_text(encoding="utf-8"))
    classify = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "classify_sledgehammer"
    )
    for ret in (n for n in ast.walk(classify) if isinstance(n, ast.Return) and n.value):
        for first in _firsts(ret.value):
            words, copies = _resolve(first, sledgehammer_results)
            assert words <= SH and not copies, ast.unparse(ret)


def _firsts(expr: ast.expr) -> Iterator[ast.expr]:
    """The first element of each tuple ``expr`` can return (``(a, b) if c else (d, e)``)."""
    if isinstance(expr, ast.IfExp):
        yield from _firsts(expr.body)
        yield from _firsts(expr.orelse)
    elif isinstance(expr, ast.Tuple):
        yield expr.elts[0]
    else:
        yield expr


def _cut_functions() -> Dict[str, int]:
    """The fill functions whose parameter ``by`` becomes a row's ``cut_by``: it is assigned to a
    ``cut_by`` or passed on to such a function (``close_rows``, ``unsplit``, …); name → index."""
    defs: Dict[str, ast.FunctionDef] = {}
    for _module, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and "by" in [a.arg for a in node.args.args]:
                defs[node.name] = node
    found: Dict[str, int] = {}
    while True:
        more = {
            name: [a.arg for a in fn.args.args].index("by")
            for name, fn in defs.items()
            if name not in found and _passes_by(fn, found)
        }
        if not more:
            return found
        found.update(more)


def _passes_by(fn: ast.FunctionDef, found: Dict[str, int]) -> bool:
    for _how, value, _where in _writes(ast.Module(body=[fn], type_ignores=[]), "cut_by"):
        if any(isinstance(n, ast.Name) and n.id == "by" for n in ast.walk(value)):
            return True
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] in found:
            index = found[ast.unparse(node.func).split(".")[-1]]
            arg = _arg(node, index, "by")
            if isinstance(arg, ast.Name) and arg.id == "by":
                return True
    return False


#: Writes of a cut_by that copy one from elsewhere: the ``by`` of the functions above, a
#: step's own (``step.cut_by``, ``cut_word``: the isar retry's ``retry.cut_by``), a row's own
#: (``getattr(row, 'cut_by', None)``, ``getattr(r, 'cut_by', None)``), ``fill_cuts.cut_by``
#: (its returns, checked below), and ``by.value`` of ``fill_rows.ended_record`` (a ``StoppedBy``).
CUT_COPIES = {
    "by",
    "by.value",
    "step.cut_by",
    "cut_word",
    "getattr(row, 'cut_by', None)",
    "getattr(r, 'cut_by', None)",
    "fill_cuts.cut_by(job)",
    "cut_by(job)",
}


def test_every_cut_by_the_fill_code_writes_is_listed() -> None:
    written, copies = _field("cut_by")
    cut = _cut_functions()
    assert set(cut) == {"close_rows", "unsplit", "close_split", "reclose", "_end_split_pass"}
    for name, index in cut.items():
        for module, call in _calls(name):
            arg = _arg(call, index, "by")
            if arg is not None:
                w, c = _resolve(arg, module)
                written, copies = written | w, copies | c
    for module, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in cut:  # a default `by`
                params = node.args.args
                defaults = dict(
                    zip([a.arg for a in params[-len(node.args.defaults) :]], node.args.defaults)
                )
                if "by" in defaults:
                    w, c = _resolve(defaults["by"], module)
                    written, copies = written | w, copies | c
            if isinstance(node, ast.FunctionDef) and node.name == "cut_by":  # fill_cuts.cut_by
                for ret in (n for n in ast.walk(node) if isinstance(n, ast.Return) and n.value):
                    w, c = _resolve(ret.value, module)
                    written, copies = written | w, copies | {x for x in c if x != "by"}
    # fill_cuts.cut_by returns the job's stopped_by too, so every StoppedBy word is a cut
    stopped = {s.value for s in StoppedBy}
    assert _literal(fm.FillCutBy) == stopped | (written - {None})
    assert copies == CUT_COPIES


def _final_check_dict(how: str, value: ast.expr, where: ast.AST) -> bool:
    """A dict display of a final check (it has ``loads``)."""
    return (
        how == "dict"
        and isinstance(where, ast.Dict)
        and any(isinstance(k, ast.Constant) and k.value == "loads" for k in where.keys)
    )


def test_every_job_status_the_fill_code_writes_is_listed() -> None:
    written, copies = _field("status", lambda *w: not _final_check_dict(*w))
    assert written == _literal(fm.FillJobStatus)
    assert copies == {"job.status"}  # the status body copies the job's


def test_every_final_check_status_the_fill_code_writes_is_listed() -> None:
    written, copies = _field("status", _final_check_dict)
    for module, call in _calls("_set"):  # fill_final._set(job, status, ...)
        w, c = _resolve(call.args[1], module)
        written, copies = written | w, copies | c
    assert written == _literal(fm.FillCheckStatus)
    assert copies == {"status"}  # _set's parameter


def _lemma_writes(name: str) -> Tuple[Set[Optional[str]], Set[str]]:
    """What ``fill_lemmas`` gives a lemma's ``verdict`` or ``cause``: its local names of that name
    and, for the cause, ``_no_fact``'s first return value."""
    tree = ast.parse(Path(fill_lemmas.__file__).read_text(encoding="utf-8"))
    words: Set[Optional[str]] = set()
    copies: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Tuple):
            names = [_name(e) for e in node.targets[0].elts]
            if name in names and isinstance(node.value, ast.Tuple):
                w, c = _resolve(node.value.elts[names.index(name)], fill_lemmas)
                words, copies = words | w, copies | c
            elif name in names:  # a call's tuple: its function's returns are read below
                copies.add(ast.unparse(node.value))
        elif (
            isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
        ):
            w, c = _resolve(node.value, fill_lemmas)
            words, copies = words | w, copies | c
        if name == "cause" and isinstance(node, ast.FunctionDef) and node.name == "_no_fact":
            for ret in (n for n in ast.walk(node) if isinstance(n, ast.Return) and n.value):
                assert isinstance(ret.value, ast.Tuple)
                w, c = _resolve(ret.value.elts[0], fill_lemmas)
                words, copies = words | w, copies | c
    return words, copies


def test_every_lemma_word_fill_lemmas_writes_is_listed() -> None:
    verdicts, v_copies = _lemma_writes("verdict")
    assert verdicts == _literal(fm.FillLemmaVerdict) and v_copies == set()
    causes, c_copies = _lemma_writes("cause")
    assert causes == _literal(fm.FillLemmaCause) | {None}
    assert c_copies == {"_no_fact(s, names, records)"}  # its returns are read above


def test_the_scan_reads_the_fill_code() -> None:
    """The scan reads real writes: a list a broken scan would leave empty is not."""
    assert {p.name for p in CODE} >= {"fill_results.py", "fill_final.py", "fill_lemmas.py"}
    assert len(_field("outcome")[0]) >= 8 and len(_field("stage")[0]) >= 5

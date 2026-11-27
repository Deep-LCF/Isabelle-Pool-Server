"""SRV-27 (round 3, U3 = S3f's first commit; EVAL_S3F R0): big-step validates `field` and
`theory_name` before it writes the ROOT. Live, before: two crafted `field` values made
`ips_build` exit 0 on `lemma "False"` (an injected `quick_and_dirty` with `sorry`, an
injected `skip_proofs` with `by simp`), and `theory_name="../escaped_probe"` wrote outside
the temporary directory (EVAL_S3F.md §4.4-4.5)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from server.app.api.v1.schemas.execution_models import BigStepTheoryRequest
from server.app.bigstep.build_verify import write_root

TEXT = 'theory Shared imports Main begin\nlemma inj_false: "False" sorry\nend\n'
V4 = ('HOL" + options [quick_and_dirty = true] theories "Shared" session "Dummy" in '
      '"/app/examples/heap_demo_project" = "HOL')
V5 = V4.replace("quick_and_dirty", "skip_proofs")


@pytest.mark.parametrize("field", [V4, V5, 'HOL"', "HOL\nsession X", "HOL Analysis", "../HOL"])
def test_a_crafted_field_is_refused(field: str) -> None:
    with pytest.raises(ValidationError, match="field"):
        BigStepTheoryRequest(theory_name="Shared", theory=TEXT, field=field)


@pytest.mark.parametrize("name", ["../escaped_probe", "a/b", "~x", "$X", "x.y", 'x"', "1abc", ""])
def test_a_theory_name_with_a_path_or_a_quote_is_refused(name: str) -> None:
    with pytest.raises(ValidationError, match="theory_name"):
        BigStepTheoryRequest(theory_name=name, theory=TEXT, field="HOL")


@pytest.mark.parametrize("field", [None, "HOL", "HOL-Library", "HOL-Analysis", "Pure", "my_heap_1"])
def test_honest_fields_and_names_pass(field: str) -> None:
    req = BigStepTheoryRequest(theory_name="Shared_x'", theory=TEXT, field=field)
    assert req.field == field and req.theory_name == "Shared_x'"


def test_write_root_refuses_a_quote_as_a_second_line(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="quote"):
        write_root(tmp_path / "ROOT", session_name="S", parent_session=V4, theory_name="T")
    write_root(tmp_path / "ROOT", session_name="S", parent_session="HOL", theory_name="T")
    assert 'session "S" = "HOL"' in (tmp_path / "ROOT").read_text(encoding="utf-8")

"""The request models refuse what they cannot run (``api/v1/schemas``): an empty chunk, a timeout out
of bounds, a crafted field or theory name."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.app.api.v1.schemas.execution_models import (
    BigStepTheoryRequest,
    ChunkVerifyRequest,
    CommandRequest,
)


# Tests for the Phase 2/3 audit fixes (server code audit, internal working notes).
#
# Covers the pieces testable without a running Isabelle backend:
# - A3: base SessionError handler preserves the error detail (HTTP 500 + message)
# - A6: MemoryMonitor subtracts reclaimable inactive_file page cache
# - A7: a concurrently-closed backend surfaces as SessionNotFound (404), not a 500
# - A8: empty verify_chunk chunks are rejected at the schema (422)
# - B2: MCP pool keys connection state by the session object, weakly

# ------------------------------------------------------ A8: empty chunk -> 422


def test_chunk_verify_request_rejects_empty_chunk():
    from pydantic import ValidationError

    from server.app.api.v1.schemas.execution_models import ChunkVerifyRequest

    with pytest.raises(ValidationError):
        ChunkVerifyRequest(chunk="   \n  ")
    assert ChunkVerifyRequest(chunk="lemma x: True").chunk


# The caller-reporting audit's round C2 (AUDIT.md): an ended session says why (G22), a creation
# failure says nothing was created and whether a retry helps (G23, G24), a bad session id is a 404
# (G27), a load's rejected header says the document was reset (G13), a timeout must be positive
# (G36), a Java error keeps only Isabelle's line (G25), and every step, chunk and document outcome
# has its state and retry (outcomes.py).


def test_g36_a_timeout_must_be_positive() -> None:
    for model, key in ((CommandRequest, "command"), (ChunkVerifyRequest, "chunk")):
        with pytest.raises(ValidationError):
            model(**{key: 'lemma "True" by simp', "timeout": -1})


# SRV-27 (round 3, U3 = S3f's first commit; EVAL_S3F R0): big-step validates `field` and
# `theory_name` before it writes anything (no ROOT since round 7b: each is one argument of
# Isabelle's process_theories, tests/test_build_tools.py). Live, before: two crafted `field` values made
# `ips_build` exit 0 on `lemma "False"` (an injected `quick_and_dirty` with `sorry`, an
# injected `skip_proofs` with `by simp`), and `theory_name="../escaped_probe"` wrote outside
# the temporary directory (EVAL_S3F.md §4.4-4.5).

TEXT = 'theory Shared imports Main begin\nlemma inj_false: "False" sorry\nend\n'


V4 = (
    'HOL" + options [quick_and_dirty = true] theories "Shared" session "Dummy" in '
    '"/app/examples/heap_demo_project" = "HOL'
)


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

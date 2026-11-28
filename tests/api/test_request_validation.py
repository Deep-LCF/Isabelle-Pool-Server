"""The request models refuse what they cannot run (``api/v1/schemas``): an empty chunk, a timeout out
of bounds, a crafted field or theory name."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.app.api.v1.schemas.execution_models import ChunkVerifyRequest, CommandRequest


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

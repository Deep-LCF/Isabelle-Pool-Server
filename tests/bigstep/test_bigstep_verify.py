"""Big-step verification by an Isabelle build (``bigstep/build_verify.py``): the answer's mode, the
cache keyed by everything the build reads, the bounded timeout and its waits, the walk fields left
null."""

from __future__ import annotations

import asyncio

import pytest

from tests.test_isolation_round_bigstep import (  # noqa: E402,F401  pylint: disable=unused-import,wrong-import-position
    fake_build,
)


# The pre-merge round after the re-audit (REVIEW_FULL_OPERATION_ROUND2.md §2, G1–G6), host side:
# one section per item, each failing before its fix. Agent F's scenario tests and the missing
# tests of G5 are in tests/test_full_operation_fixes.py; the arbiter's tests (G1's other half, G2)
# are in the evaluation repository.

@pytest.mark.parametrize("allow_ml, mode", [(True, "build_permissive"), (False, "build_strict")])
def test_g6_big_step_s_mode_names_the_server_s_mode(fake_build, monkeypatch, tmp_path,  # noqa: F811
                                                    allow_ml: bool, mode: str) -> None:
    """Big-step's `mode` read `build_strict` in both modes (re-audit §3 G6)."""
    from server.app.core.config import Server  # pylint: disable=import-outside-toplevel
    from server.app.bigstep import build_verify  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(Server, "ALLOW_ML_COMMANDS", allow_ml)
    monkeypatch.setattr(build_verify, "_GLOBAL_THEORIES", frozenset({"Main"}))
    fake_build.update(rc=1, out=b"", err=b'*** Bad theory name "U" for file "T.thy"\n')
    v = build_verify.BuildVerifier(isabelle_bin="isabelle", temp_parent=tmp_path)
    r = asyncio.run(v.verify(theory_name="T", theory_text="theory U imports Main begin\nend\n",
                             dependencies=["Main"], field="HOL", timeout=60))  # Isabelle refuses it
    assert r.mode == mode and r.theory_verified is False, r

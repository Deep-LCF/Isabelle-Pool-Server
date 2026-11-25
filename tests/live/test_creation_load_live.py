"""REPL-18 (c), live: a creation whose initial theory loads with use_theories ok = false
(a failing proof, no exception) fails, names the theory and its error, and leaves no
prover behind."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Set

import pytest

from .support import poly_pids, wait_for_new_polys_to_exit


def test_an_initial_theory_with_an_error_fails_the_creation(
        own_gateway: Callable[..., Any], tmp_path: Path, poly_guard: Set[int]) -> None:
    thy = tmp_path / "Bad_Init.thy"
    thy.write_text('theory Bad_Init imports Main begin\nlemma bad: "False" by simp\nend\n',
                   encoding="utf-8")
    gw = own_gateway()
    before = poly_pids()
    jl = gw.gateway.jvm.java.util.ArrayList()
    jl.add(str(tmp_path / "Bad_Init"))
    with pytest.raises(Exception) as failed:
        gw.get_repl_backend_tagged("live-bad-init", False, False, 1, jl, "HOL",
                                   gw.gateway.jvm.java.util.ArrayList())
    text = str(failed.value)
    at = text.find("initial theory")
    print("\ncreation error:", text[at:at + 300])
    assert "Bad_Init did not load: " in text, text[:600]  # the theory and its first error
    left = wait_for_new_polys_to_exit(before, 90.0)
    assert not left, f"poly processes left after the failed creation: {sorted(left)}"

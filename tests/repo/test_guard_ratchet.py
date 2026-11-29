"""The remaining ``getattr``/``hasattr`` guards on a pool, a session or a component receiver in
``server/app`` (CLAUDE.md, "Code organisation": typed interfaces and full test fakes instead of
product code guarding with ``getattr`` defaults): a ratchet. A guard of that kind is one of
``baseline_guards.txt``, which may only shrink (a new one fails; one gone from the code fails
until it is dropped from the baseline). Sites are compared without their line numbers.

Residual: a guard on another receiver name, or with a computed name, is not seen."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Set

ROOT = Path(__file__).resolve().parents[2]
RECEIVERS = {
    "self",
    "session",
    "sess",
    "held",
    "s",
    "manager",
    "session_manager",
    "sm",
    "host",
    "self.host",
    "self.pool",
    "self.session",
    "self._manager",
    "self.manager",
    "pool",
    "sib",
    "job.session",
}
BASELINE = set(
    (Path(__file__).parent / "baseline_guards.txt").read_text(encoding="utf-8").splitlines()
) - {""}


def guards() -> Set[str]:
    out: Set[str] = set()
    for path in sorted((ROOT / "server" / "app").rglob("*.py")):
        src = path.read_text(encoding="utf-8")
        for n in ast.walk(ast.parse(src)):
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id in ("getattr", "hasattr")
                and len(n.args) >= 2
                and isinstance(n.args[1], ast.Constant)
                and isinstance(n.args[1].value, str)
            ):
                recv = ast.get_source_segment(src, n.args[0])
                if recv in RECEIVERS:
                    out.add(f"{path.relative_to(ROOT)}: {n.func.id}({recv}, {n.args[1].value!r})")
    return out


def test_no_new_guard_on_a_pool_or_a_session() -> None:
    now = guards()
    assert now <= BASELINE, ("a new guard", sorted(now - BASELINE))
    assert now == BASELINE, (
        "gone from the code: drop it from the baseline",
        sorted(BASELINE - now),
    )

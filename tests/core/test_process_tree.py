"""The process trees through psutil (``server/app/core/process_tree.py``) on a fake process table
(``tests/fakes/processes.py``): the zombie rule, the environment marker, the parent chain, and the
kill loop (SIGTERM, the grace, SIGKILL to what stays; never a signal to a reused pid). The pids
are above every system's pid limit and the group calls are recorded, so no real process is
signalled. The same code on real processes: ``tests/test_prover_reaping.py``."""

from __future__ import annotations

import os
import signal
from typing import Dict, List, Tuple

import pytest

from server.app.core import process_tree
from tests.fakes.processes import Proc, install

P = 9_000_000  # fake pids: no system lists a pid this large
ROOT, CHILD, GRANDCHILD, ABOVE = P + 1, P + 2, P + 3, P + 9
TERM, KILL = signal.SIGTERM, signal.SIGKILL


@pytest.fixture()
def groups(monkeypatch: pytest.MonkeyPatch) -> List[Tuple[int, int]]:
    """Each fake pid's process group, and every group signal sent (``os.killpg``)."""
    sent: List[Tuple[int, int]] = []
    pgids: Dict[int, int] = {ROOT: ROOT, CHILD: ROOT, GRANDCHILD: ROOT, ABOVE: ABOVE}
    monkeypatch.setattr(process_tree, "pgid_of", pgids.get)
    monkeypatch.setattr(os, "killpg", lambda g, sig: sent.append((g, sig)))
    return sent


def _tree(child_ends_on=frozenset({TERM, KILL})) -> Dict[int, Proc]:
    """``ABOVE -> ROOT -> CHILD -> GRANDCHILD``: ROOT leads its group, ABOVE is outside it."""
    return {
        1: Proc(0, "init"),
        ABOVE: Proc(1, "bash_process"),
        ROOT: Proc(ABOVE, "bash"),
        CHILD: Proc(ROOT, "poly", ends_on=child_ends_on),
        GRANDCHILD: Proc(CHILD, "z3"),
    }


def test_a_zombie_or_a_missing_pid_is_not_running(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, {ROOT: Proc(1, "poly"), CHILD: Proc(1, "poly", status="zombie")})
    assert process_tree.running(ROOT)
    assert not process_tree.running(CHILD) and not process_tree.running(GRANDCHILD)


def test_the_marker_names_the_running_processes_that_carry_it(
        monkeypatch: pytest.MonkeyPatch) -> None:
    mark = {"IPS_BUILD_MARK": "m1"}
    install(monkeypatch, {
        ROOT: Proc(1, "bash", environ=dict(mark, HOME="/h")),
        CHILD: Proc(ROOT, "poly", environ={"IPS_BUILD_MARK": "other"}),
        GRANDCHILD: Proc(CHILD, "z3", environ=None),  # unreadable: another user's
        ABOVE: Proc(1, "poly", environ=dict(mark), status="zombie"),  # ended
        os.getpid(): Proc(1, "python", environ=dict(mark)),  # the server itself
    })
    assert process_tree.marked("IPS_BUILD_MARK", "m1") == [ROOT]


def test_the_parent_chain_and_the_ancestors_below_pid_1(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, _tree())
    assert process_tree.parents(GRANDCHILD) == [CHILD, ROOT, ABOVE, 1]
    assert process_tree.ancestors(GRANDCHILD) == [CHILD, ROOT, ABOVE]
    assert process_tree.parents(P + 99) == [] and process_tree.ancestors(P + 99) == []


def test_the_tree_root_is_the_group_leader_above(monkeypatch: pytest.MonkeyPatch,
                                                 groups: List[Tuple[int, int]]) -> None:
    install(monkeypatch, _tree())
    assert process_tree.tree_root(CHILD) == ROOT
    process_tree.protect_group(ROOT)
    try:
        assert process_tree.tree_root(CHILD) == CHILD  # a protected group is never a tree
    finally:
        process_tree.unprotect_group(ROOT)


def test_sigterm_then_sigkill_for_what_stays(monkeypatch: pytest.MonkeyPatch,
                                            groups: List[Tuple[int, int]]) -> None:
    table = _tree(child_ends_on=frozenset({KILL}))  # the prover ignores SIGTERM
    install(monkeypatch, table)
    ended = process_tree.kill_trees([ROOT], grace=0.05, poll=0.01)
    assert ended == [ROOT, CHILD, GRANDCHILD]  # parents before children
    assert table[ROOT].signals == [TERM]
    assert table[CHILD].signals == [TERM, KILL]
    # still listed under the prover that stays (a zombie its parent has not collected): it is
    # one of the survivor's descendants and takes the SIGKILL too, a no-op on a zombie
    assert table[GRANDCHILD].signals == [TERM, KILL]
    assert table[ABOVE].signals == [] and table[1].signals == []  # outside the tree
    assert groups == [(ROOT, TERM), (ROOT, KILL)]  # the tree's group; never ABOVE's


def test_a_pid_reused_during_the_kill_is_never_signalled(monkeypatch: pytest.MonkeyPatch,
                                                         groups: List[Tuple[int, int]]) -> None:
    table = _tree()

    def reuse(_pid: int, _sig: int) -> None:  # CHILD ends and its pid goes to a new process
        table[CHILD] = Proc(1, "sshd", start=99, ends_on=frozenset())

    table[ROOT].on_signal = reuse
    install(monkeypatch, table)
    process_tree.kill_trees([ROOT], grace=0.05, poll=0.01)
    assert table[CHILD].signals == []  # the new process got no SIGTERM and no SIGKILL
    assert table[GRANDCHILD].signals == [TERM]


def test_nothing_to_end(monkeypatch: pytest.MonkeyPatch,
                        groups: List[Tuple[int, int]]) -> None:
    table = _tree()
    table[ROOT].status = "zombie"  # an ended root is no tree to end
    install(monkeypatch, table)
    assert process_tree.kill_trees([ROOT, P + 99, 0, 1, os.getpid()], grace=0.05) == []
    assert groups == [] and not any(row.signals for row in table.values())

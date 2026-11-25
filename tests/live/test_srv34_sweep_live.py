"""SRV-34 (PENDING §2 6b), live: document loads that restart the prover, with the memory
sweep running every second on a second server. Before the fix the sweep took the session
mid-reset for dead (its old pid was gone), closed it under the in-flight PUT, and the PUT
hung past its timeout."""

from __future__ import annotations

from typing import Callable

import httpx

from .support import Api

LOADS = 6


def test_the_sweep_leaves_a_session_alone_while_its_document_reloads(
        second_server: Callable[..., Api]) -> None:
    api = second_server(ISABELLE_CLEANUP_INTERVAL="1")
    with api.session(label="srv34") as s:
        for k in range(LOADS):  # a new theory name each time: the load resets the prover
            text = f'theory Srv34_{k} imports Main begin\nlemma t{k}: "True" by simp\nend\n'
            try:
                r = s.document(text, timeout=60)
            except httpx.ReadTimeout as exc:
                raise AssertionError(f"load {k} hung (the sweep closed the session?)") from exc
            assert r.status_code == 200 and r.json()["success"] is True, (k, r.text[:300])
        assert s.info().status_code == 200  # still in the pool

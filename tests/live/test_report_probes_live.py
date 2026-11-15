"""REPL-11 (S7), live on the main server at the default probe budget: the shared post-report
probes still answer as before for the three kept shapes."""

from __future__ import annotations

from .support import Api


def test_kept_chunks_report_proof_open_and_pending_qed(api: Api) -> None:
    with api.session(label="live-probes") as s:
        s.enter("Live_Probes")
        closed = s.verify_chunk('lemma c1: "True" by simp').json()
        assert closed["success"] is True and closed["proof_open"] is False, closed
        open_ = s.verify_chunk('theorem t1: assumes "A" shows "A \\<and> A"\n  using assms').json()
        assert open_["success"] is True and open_["proof_open"] is True, open_
        assert open_["pending_qed"] is False, open_
        done = s.verify_chunk("proof -\n  show ?thesis using assms by simp").json()
        assert done["success"] is True and done["pending_qed"] is True, done

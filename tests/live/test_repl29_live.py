"""REPL-29 (S13), live: a found proof answers outcome proved with a pasteable method from
Sledgehammer's own sendback text; a goal with no proof answers none. The structured lines
never reach `suggestions`."""

from __future__ import annotations

from .support import Api


def test_sledgehammer_outcome_and_method(api: Api) -> None:
    with api.session(label="live-repl29") as s:
        s.enter("Sh_Outcome")
        s.command('lemma ok: "rev (rev xs) = (xs::nat list)"')
        found = s.sledgehammer(timeout_s=10).json()
        print(
            f"\nfound: outcome={found.get('outcome')} method={found.get('method')!r} "
            f"preplay={found.get('preplay')}"
        )
        assert found["success"] is True and found["outcome"] == "proved", found
        assert (
            found["method"]
            and "(" not in found["method"].split()[-1]
            or "timed out" not in found["method"]
        )
        assert not any(
            str(x).startswith(("outcome=", "method=", "preplay=")) for x in found["suggestions"]
        )
        assert s.command(found["method"]).get("success") is True  # pasteable
        s.command("oops")
        s.command('lemma no: "rev xs = (xs::nat list)"')
        none = s.sledgehammer(timeout_s=5).json()
        assert none["success"] is False and none["outcome"] in {"none", "timeout"}, none

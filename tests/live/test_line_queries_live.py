"""Results round B1 (verify M14), live and light: a line query on an indented line names the
command that starts on that line, not the one before. Column 0 of an indented line lies in the
whitespace span before its command, and the lookup used to start there. One session, no ATP."""

from __future__ import annotations

from .support import Api

TEXT = """theory Line_Queries imports Main begin
lemma l: "x + (0::nat) = x"
proof -
    fix y :: nat
    show "x + 0 = x" by simp
qed
end
"""


def test_an_indented_line_names_its_own_command(api: Api) -> None:
    with api.session(label="live-line-queries") as s:
        assert s.document(TEXT).status_code == 200
        at = s.get("command_at_line", {"line": 5}).json()  # `    show …`
        goals = s.get("goals", {"line": 5}).json()
        fix = s.get("command_at_line", {"line": 4}).json()  # `    fix …`
        unindented = s.get("command_at_line", {"line": 3}).json()  # `proof -`
    print(f"\nline 5: {at}\nline 4: {fix}")
    assert at["found"] and at["kind"] == "show", at
    assert goals["found"] and goals["command"]["kind"] == "show", goals
    assert fix["kind"] == "fix" and unindented["kind"] == "proof", (fix, unindented)

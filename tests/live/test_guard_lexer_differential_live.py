"""SRV-24 (round 3, U1, A3): the guard's literal and comment boundaries agree with
Isabelle's own outer lexer.

The guard lexes in Python, so that it runs without the JVM. Three of its bypasses came from
that second implementation (the census's `"(*"` string, IR-3's back-quote escape). This test
runs Isabelle's `Token.explode` (I26 `Pure/Isar/token.scala:128`) through a standalone
`isabelle scala` script, rebuilds the skeleton the guard should produce from Isabelle's
tokens, and compares it with `command_skeleton` on the unit tables and a corpus of Isabelle's own
theories (`src/HOL/Analysis` of the Isabelle under test).

Its limits:
- the Scala lexer is Isabelle's second implementation; the ML lexer decides what runs. They
  agree by design (Scala's `quoted_body`, `scan.scala:89-92`, takes the same escapes as
  `symbol_pos.ML:115-118`), so this is a strong check, not a proof;
- it compares outer tokens only. The antiquotation layer inside cartouches (IR-2, IR-15)
  keeps its unit table (`tests/test_guard_round3.py`).
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import List, Tuple

from server.app.strict.input_guards import command_skeleton

SCRIPT = Path(__file__).with_name("lexer_diff.scala")
ISABELLE_HOME = Path(os.environ.get("ISABELLE_HOME", "/opt/isabelle"))
ISABELLE = ISABELLE_HOME / "bin" / "isabelle"
CORPUS = ISABELLE_HOME / "src" / "HOL" / "Analysis"
OPENERS = ("‹", "\\<open>")
LITERAL_OPENERS = ('"', "`", "(*", "‹", "\\<open>", "\\<comment>", "\\<^")


def _cartouche(src: str) -> str:
    """The guard's skeleton of a cartouche: the opener as written, newlines, and `›`."""
    opener = next(o for o in OPENERS if src.startswith(o))
    return opener + "\n" * src.count("\n") + "›"


def expected_skeleton(tokens: List[Tuple[str, str]]) -> str:
    """What `command_skeleton` should give, rebuilt from Isabelle's tokens."""
    out: List[str] = []
    for kind, src in tokens:
        if kind in ("string", "back-quoted string"):
            out.append(src[0] + "\n" * src.count("\n") + src[-1])
        elif kind == "informal comment":
            out.append("\n" * src.count("\n"))
        elif kind in ("text cartouche", "control cartouche", "formal comment"):
            cut = min(i for i in (src.find(o) for o in OPENERS) if i >= 0)
            out.append(src[:cut] + _cartouche(src[cut:]))
        else:
            out.append(src)
    return "".join(out)


def _texts() -> List[str]:
    from tests.strict import test_ml_guard as r3  # pylint: disable=import-outside-toplevel
    from tests.strict import test_ml_guard as census  # pylint: disable=import-outside-toplevel

    table = (
        [t for t, _ in r3.LEXING]
        + [t for _, _, t in r3.ROUND3]
        + list(r3.ALLOWED)
        + [c[3] for c in census.CENSUS]
        + list(census.FALSE_POSITIVES)
    )
    corpus = [p.read_text(encoding="utf-8") for p in sorted(CORPUS.rglob("*.thy"))]
    assert corpus, f"no corpus under {CORPUS}"
    return table + corpus


def test_the_guard_lexes_literals_and_comments_as_isabelle_does() -> None:
    texts = _texts()
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp, "in.json"), Path(tmp, "out.json")
        src.write_text(json.dumps(texts), encoding="utf-8")
        env = {**os.environ, "LEXDIFF_IN": str(src), "LEXDIFF_OUT": str(dst)}
        run = subprocess.run(
            [str(ISABELLE), "scala", str(SCRIPT)],
            env=env,
            cwd=tmp,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        assert dst.exists(), run.stdout[-2000:] + run.stderr[-2000:]
        tokens = json.loads(dst.read_text(encoding="utf-8"))
    assert len(tokens) == len(texts)
    unlexable, diffs = [], []
    for i, (text, toks) in enumerate(zip(texts, tokens)):
        pairs = [(k, s) for k, s in toks]
        # With no keywords, delimiters such as `(` or `:` are "bad input"; for literal and
        # comment boundaries they are plain text. Only a bad token that opens a literal or a
        # comment (an unclosed one) makes the text unusable here.
        if any(
            k in ("bad input", "unparsed input") and s.startswith(LITERAL_OPENERS) for k, s in pairs
        ):
            unlexable.append(i)
            continue
        want, got = expected_skeleton(pairs), command_skeleton(text)
        if want != got:
            at = next(
                (j for j, (a, b) in enumerate(zip(want, got)) if a != b), min(len(want), len(got))
            )
            diffs.append((i, at, want[max(0, at - 40) : at + 40], got[max(0, at - 40) : at + 40]))
    assert not diffs, f"{len(diffs)} texts lex differently; first: {diffs[:3]}"
    assert not unlexable, f"texts with an unclosed literal or comment: {unlexable}"

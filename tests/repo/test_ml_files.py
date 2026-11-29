"""The IPS ML files (restructure step 13, owner 1a = M1): one file per function of the system,
loaded by every session in ``init.thy``'s order, each query's registration beside the code it
calls, at the top level, outside any structure.

What the prover must still see: every query Scala calls is registered once, by a file a session
loads; the protocol command Heap_Watch sends is defined; ``IPS_Strict.ML`` (which big-step embeds
in its check theory) registers nothing; each file's structure is named after the file, with its
signature beside it.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.ml_harness.ml_template import ml_files

ROOT = Path(__file__).resolve().parents[2]
SCALA = ROOT / "server/repl/src/main/scala"
_REGISTERED = re.compile(r'Query_Operation\.register \{name = "(isabelle_pool_server_[a-z_]+)"')


def _scala_queries() -> set:
    text = "\n".join(p.read_text(encoding="utf-8") for p in SCALA.rglob("*.scala"))
    return set(re.findall(r'"(isabelle_pool_server_[a-z_]+)_query"', text))


def test_every_query_scala_calls_is_registered_once_by_a_loaded_file():
    registered = [
        name for f in ml_files() for name in _REGISTERED.findall(f.read_text(encoding="utf-8"))
    ]
    assert len(registered) == len(set(registered))
    assert set(registered) == _scala_queries()
    assert len(registered) == 10


def test_the_pid_command_is_defined_by_a_loaded_file():
    text = "\n".join(f.read_text(encoding="utf-8") for f in ml_files())
    assert text.count('Protocol_Command.define "isabelle_pool_server.ml_pid"') == 1


def test_big_steps_check_file_registers_nothing():
    strict = ROOT / "server/repl/src/ml/IPS_Strict.ML"
    assert strict in ml_files()
    text = strict.read_text(encoding="utf-8")
    assert "Query_Operation.register" not in text and "Protocol_Command.define" not in text


def test_registrations_are_at_the_top_level_after_the_structure():
    for f in ml_files():
        text = f.read_text(encoding="utf-8")
        structures = re.findall(r"^structure (\w+)\s*:\s*(\w+) =\nstruct\n", text, re.MULTILINE)
        if not structures:  # a file of registrations only
            assert f.name == "IPS_Strict_Queries.ML", f.name
            continue
        assert structures == [(f.stem, f.stem.upper())], (f.name, structures)
        assert re.search(rf"^signature {f.stem.upper()} =\nsig\n", text, re.MULTILINE), f.name
        body_end = text.index("\nend;\n", text.index("\nstruct\n"))
        assert "Query_Operation.register" not in text[:body_end], f.name
        assert "Protocol_Command.define" not in text[:body_end], f.name


def test_no_file_is_left_behind():
    names = sorted(p.name for p in (ROOT / "server/repl/src/ml").iterdir())
    assert names == sorted(f.name for f in ml_files())  # every ML file is loaded, none else there
    assert "REPL.ML" not in names

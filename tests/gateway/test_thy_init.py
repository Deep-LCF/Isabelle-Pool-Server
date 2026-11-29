"""The default theory and the wrapper files, all made from ``server/repl/thys/init.thy``
(restructure step 13, owner 1b = (c)).

A session created with no imports starts on the default theory: ``init.thy`` filled with
``DEFAULT_THEORY`` and ``DEFAULT_IMPORTS``, written by ``ThyInit`` under the name and path the
tracked ``IsabelleREPL.thy`` had, and kept at shutdown; the session's ``loaded_theories`` names that
path and its ``wrapper_theory`` stays ``None``. A wrapper file is written only when its text
differs from the file on disk, and then whole (a temporary file and ``os.replace``), so a create
never rewrites a file another create's prover may be reading.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from server.app.gateway import thy_init
from server.app.gateway.thy_init import DEFAULT_IMPORTS, DEFAULT_THEORY, Success, ThyInit
from server.app.sessions.session_manager import SessionManager
from tests.ml_harness.ml_template import ml_files, ml_paths

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "server/repl/thys/init.thy"


@pytest.fixture
def pool_dir(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(thy_init, "thys_pool_dir", tmp_path)
    return tmp_path


def test_the_default_theory_is_init_thy_filled_with_its_name_and_imports(pool_dir):
    init = ThyInit()
    assert isinstance(init.gen_default(), Success)
    text = (pool_dir / "IsabelleREPL.thy").read_text(encoding="utf-8")
    template = TEMPLATE.read_text(encoding="utf-8")
    assert text == template.replace("[thys]", '"HOL.Main"').replace("[filename]", "IsabelleREPL")
    lines = text.splitlines()
    assert lines[:3] == ["theory IsabelleREPL", '  imports "HOL.Sledgehammer" "HOL.Main"', "begin"]
    assert lines[-1] == "end"
    assert (DEFAULT_THEORY, DEFAULT_IMPORTS) == ("IsabelleREPL", ("HOL.Main",))
    assert init.created_files == set()  # kept at shutdown: every default session names this path


def test_the_default_theory_is_ignored_like_the_wrappers():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert (
        "server/repl/thys/IsabelleREPL.thy" in ignored and "server/repl/thys/wrap_*.thy" in ignored
    )


def test_init_thy_is_the_one_list_of_the_ml_files():
    """Every theory a session starts on is made from init.thy, so its ML_file lines are the ML
    files every session loads; IPS_Strict.ML comes first (the others call it)."""
    paths = ml_paths(TEMPLATE.read_text(encoding="utf-8"))
    assert paths[0] == "../src/ml/IPS_Strict.ML"
    assert all(f.is_file() and f.parent == ROOT / "server/repl/src/ml" for f in ml_files())
    assert len(set(paths)) == len(paths)
    thys = sorted(
        p.name
        for p in (ROOT / "server/repl/thys").glob("*.thy")
        if not p.name.startswith("wrap_") and p.name != "IsabelleREPL.thy"
    )
    assert thys == ["init.thy"]  # no other theory lists ML files


def test_a_second_write_of_the_same_text_does_not_write(pool_dir):
    init = ThyInit()
    assert isinstance(init.gen_file("wrap_x", ["Main"]), Success)
    path = pool_dir / "wrap_x.thy"
    before = path.stat()
    assert isinstance(init.gen_file("wrap_x", ["Main"]), Success)
    after = path.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert not thy_init.write_if_different(path, path.read_text(encoding="utf-8"))
    assert init.created_files == {"wrap_x"}


def test_a_different_text_replaces_the_file_whole(pool_dir):
    path = pool_dir / "wrap_y.thy"
    path.write_text("theory wrap_y imports Old begin end", encoding="utf-8")
    with open(path, encoding="utf-8") as reader:  # a prover reading the old file meanwhile
        assert isinstance(ThyInit().gen_file("wrap_y", ["Main"]), Success)
        assert reader.read() == "theory wrap_y imports Old begin end"  # old text, whole
    assert path.read_text(encoding="utf-8") == ThyInit().generate_thy_file(["Main"], "wrap_y")
    assert sorted(p.name for p in pool_dir.iterdir()) == ["wrap_y.thy"]  # no temporary file left


def test_a_failed_write_leaves_no_temporary_file(pool_dir, monkeypatch):
    def refuse(src, dst):
        raise OSError("refused")

    monkeypatch.setattr(thy_init.os, "replace", refuse)
    result = ThyInit().gen_file("wrap_z", ["Main"])
    assert not isinstance(result, Success) and "refused" in result.err
    assert list(pool_dir.iterdir()) == []


class _Lists:
    class jvm:  # noqa: N801
        class java:  # noqa: N801
            class util:  # noqa: N801
                @staticmethod
                def ArrayList():  # noqa: N802
                    class _L(list):
                        def add(self, x):
                            self.append(x)

                    return _L()


class _Gateway:
    """Records the theories each backend is started on."""

    def __init__(self) -> None:
        self.gateway = _Lists()
        self.theories: list = []

    def get_repl_backend_tagged(self, tag, show_states, cache, cache_size, theories, field, dirs):
        self.theories.append(list(theories))
        return type("Raw", (), {"exit": lambda self: None})()

    def close_backend(self, tag):
        return True

    def is_alive(self):
        return True


def _manager(gateway: _Gateway) -> SessionManager:
    sm = SessionManager()
    sm.memory_management_enabled = False
    sm.gateway = gateway  # type: ignore[assignment]
    sm.gateway_life.ensure = lambda: None  # type: ignore[method-assign]
    return sm


def test_a_session_with_no_imports_starts_on_the_default_theory(pool_dir):
    gw = _Gateway()
    sm = _manager(gw)
    session = asyncio.run(sm._create_session([], "HOL"))  # pylint: disable=protected-access
    assert gw.theories == [["$ISABELLE_REPL_HOME/thys/IsabelleREPL"]]
    assert session.loaded_theories == ["$ISABELLE_REPL_HOME/thys/IsabelleREPL"]
    assert session.wrapper_theory is None
    assert (pool_dir / "IsabelleREPL.thy").read_text(
        encoding="utf-8"
    ) == ThyInit().generate_thy_file(["HOL.Main"], "IsabelleREPL")
    assert sm.thy_init is not None and sm.thy_init.created_files == set()


def test_a_session_with_imports_starts_on_its_wrapper(pool_dir):
    gw = _Gateway()
    sm = _manager(gw)
    session = asyncio.run(sm._create_session(["Main"], "HOL"))  # pylint: disable=protected-access
    (wrapper,) = gw.theories[0]
    name = wrapper.rsplit("/", 1)[1]
    assert name.startswith("wrap_") and session.wrapper_theory == wrapper
    assert session.loaded_theories == [wrapper]
    text = (pool_dir / f"{name}.thy").read_text(encoding="utf-8")
    assert text.splitlines()[1] == '  imports "HOL.Sledgehammer" "Main"'
    assert sm.thy_init is not None and sm.thy_init.created_files == {name}

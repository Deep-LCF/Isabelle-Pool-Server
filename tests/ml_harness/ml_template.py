"""The ML files a session loads, read from the one list of them, ``server/repl/thys/init.thy``.

``init.thy`` is the template of every theory a session starts on (``ThyInit``): its ``ML_file``
lines, in their order, are the ML files every session loads. The sorry check's harness
(``run_in_container.sh``) stages its base theory from it as the server writes the default theory
(``ThyInit.generate_thy_file`` with ``DEFAULT_THEORY`` and ``DEFAULT_IMPORTS``), and the record's
pin (``tests/test_sorry_check_record.py``) covers that theory and the same ML files, in the same order.

    python3 tests/ml_harness/ml_template.py stage DIR

writes ``DIR/thys/<DEFAULT_THEORY>.thy`` and each ML file at the place its ``ML_file`` line names
(``DIR/src/ml/`` for ``../src/ml/``), and prints the theory's name;

    python3 tests/ml_harness/ml_template.py pin

prints the record's pin, the first line of ``tests/fixtures/sorry_check_record.txt``.
``thy_init`` imports only the standard library, so this runs outside the project's environment, with
the host's ``python3`` (3.9, macOS's own, included).
"""

from __future__ import annotations

import hashlib
import re
import shutil
import sys
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.app.gateway import thy_init  # noqa: E402  pylint: disable=wrong-import-position

#: one ``ML_file`` line of the template: its path, relative to the template's folder
_ML_FILE = re.compile(r"^ML_file \\<open>([^\\]+)\\<close>$", re.MULTILINE)


def ml_paths(template: str) -> List[str]:
    """The paths of the template's ``ML_file`` lines, in order, as written (relative to the
    template's folder). Every ``ML_file`` of the template must be of the one form read here."""
    paths = _ML_FILE.findall(template)
    assert paths and len(paths) == template.count("ML_file"), template
    return paths


def ml_files() -> List[Path]:
    """The ML files every session loads, in their order."""
    template = thy_init.default_filepath.read_text(encoding="utf-8")
    return [(thy_init.default_filepath.parent / rel).resolve() for rel in ml_paths(template)]


def pin() -> str:
    """The record's pin: the sha256 of the default theory the harness stages (``init.thy`` filled as
    the server fills it, so a change to the template's imports counts) and of every ML file a
    session loads, in their order."""
    base = thy_init.ThyInit().generate_thy_file(
        list(thy_init.DEFAULT_IMPORTS), thy_init.DEFAULT_THEORY
    )
    return "# sha256 " + " ".join(
        [f"{thy_init.DEFAULT_THEORY}.thy={hashlib.sha256(base.encode('utf-8')).hexdigest()}"]
        + [f"{f.name}={hashlib.sha256(f.read_bytes()).hexdigest()}" for f in ml_files()]
    )


def stage(out: Path) -> str:
    """The default theory and its ML files under ``out``, laid out as in ``server/repl``."""
    init = thy_init.ThyInit()
    thys = out / "thys"
    thys.mkdir(parents=True, exist_ok=True)
    text = init.generate_thy_file(list(thy_init.DEFAULT_IMPORTS), thy_init.DEFAULT_THEORY)
    (thys / f"{thy_init.DEFAULT_THEORY}.thy").write_bytes(text.encode("utf-8"))
    for rel in ml_paths(init.template):
        target = thys / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(thy_init.default_filepath.parent / rel, target)
    return thy_init.DEFAULT_THEORY


if __name__ == "__main__":
    if sys.argv[1:2] == ["pin"]:
        print(pin())
    else:
        assert sys.argv[1:2] == ["stage"] and len(sys.argv) == 3, sys.argv
        print(stage(Path(sys.argv[2])))

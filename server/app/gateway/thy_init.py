from __future__ import annotations

import os
import sys
import uuid
from typing import List, Optional
from pathlib import Path


class Success:
    msg: str
    data: str | dict | None = None

    def __init__(self, msg: str, data: str | dict | None = None) -> None:
        self.msg = msg
        self.data = data


class Failure:
    err: str

    def __init__(self, err: str) -> None:
        self.err = err


DIR_ROOT = (
    Path(__file__).resolve().parents[2] / "repl"
).resolve()  # the Isabelle component, server/repl
thys_pool_dir = DIR_ROOT / "thys"
default_filepath = thys_pool_dir / "init.thy"

#: The default theory: a session created with no imports starts on init.thy filled with this name
#: and these imports (the template puts "HOL.Sledgehammer" first).
DEFAULT_THEORY = "IsabelleREPL"
DEFAULT_IMPORTS = ("HOL.Main",)


def write_if_different(path: Path, content: str) -> bool:
    """Write ``content`` to ``path`` only when the file does not hold it already, and then whole:
    through a temporary file in the same folder and ``os.replace``, so a prover that reads the
    file meanwhile reads the old text or the new one, never a cut one. True when it wrote."""
    data = content.encode("utf-8")
    try:
        if path.read_bytes() == data:
            return False
    except FileNotFoundError:
        pass
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "xb") as out:
            out.write(data)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return True


class ThyInit:
    def __init__(self, init_filepath: Path = default_filepath) -> None:
        self.filepath = init_filepath
        try:
            self.template = self.filepath.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise RuntimeError(f"init.thy file not found at {self.filepath}")
        except OSError as e:
            raise RuntimeError(f"Error reading init.thy file at {self.filepath}: {e}")

        self.created_files: set[str] = set()

    def format_thys(self, thys: List[str]) -> str:
        if not thys:
            return ""
        return " ".join(f'"{theory}"' for theory in thys)

    def generate_thy_file(self, thys: List[str], filename: str) -> str:
        imports_str = self.format_thys(thys)
        content = self.template.replace("[thys]", imports_str)
        content = content.replace("[filename]", filename)
        return content

    def _write(self, filename: str, thys: List[str]) -> Success | Failure:
        output_filepath = thys_pool_dir / f"{filename}.thy"
        content = self.generate_thy_file(thys, filename)

        try:
            write_if_different(output_filepath, content)
        except OSError as e:
            return Failure(err=f"Failed to write to {output_filepath}: {e}")

        return Success(msg=f"Generated {output_filepath}.", data=filename)

    def gen_file(self, filename: str, thys: List[str]) -> Success | Failure:
        """A wrapper theory for the imports ``thys``, removed by ``cleanup``."""
        result = self._write(filename, thys)
        if isinstance(result, Success):
            self.created_files.add(filename)
        return result

    def gen_default(self) -> Success | Failure:
        """The default theory (``DEFAULT_THEORY``). Not in ``created_files``: every default
        session names its one path, so it stays at shutdown."""
        return self._write(DEFAULT_THEORY, list(DEFAULT_IMPORTS))

    def cleanup(self, filename: str) -> Success | Failure:
        if filename not in self.created_files:
            return Failure(err="No cleanup needed for untracked files.")

        output_filepath = thys_pool_dir / f"{filename}.thy"
        try:
            if output_filepath.exists():
                output_filepath.unlink()
        except OSError as e:
            print(f"Error deleting {output_filepath}: {e}", file=sys.stderr)
            return Failure(err=f"Failed to delete {output_filepath}.")

        self.created_files.discard(filename)
        return Success(msg=f"Deleted {output_filepath}.")

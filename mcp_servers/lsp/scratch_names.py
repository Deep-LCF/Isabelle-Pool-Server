"""Theory names of scratch sessions when the server runs one prover per task group.

With ISABELLE_SHARED_PROVER_PER_GROUP on the server, every session of a task group (the
open files and the scratch sessions of every agent of a run) is a document node of ONE
prover, and no two of them may use the same theory name: the server refuses the second
(repl_session.scala, claim_shared). The scratch sessions would collide: the
multi_attempt fallback loads the file's own text (the file's theory name, in the file's
directory) and isabelle_run_code uses ``Scratch``. With ``ISABELLE_MCP_LSP_SHARED_PROVER``
on, a scratch use renames its theory after its session: ``<name>_s<8 hex of the session
id>``. Off (the default), the texts are sent unchanged."""

from __future__ import annotations

import re

from .config import Config

# `theory <name> imports`, searched in the text with its comments blanked out
_HEADER = re.compile(r"\btheory\s+(\"?)([^\s\"]+)\1\s+imports\b")


def _blank_comments(text: str) -> str:
    """``text`` with every (nested) ``(* ... *)`` comment replaced by spaces."""
    out = list(text)
    depth, i = 0, 0
    while i < len(text):
        two = text[i:i + 2]
        if two == "(*":
            depth += 1
        if depth:
            out[i] = " "
            if two in ("(*", "*)"):
                out[i + 1] = " "
            if two == "*)":
                depth -= 1
            if two in ("(*", "*)"):
                i += 2
                continue
        i += 1
    return "".join(out)


def suffix(session_id: str) -> str:
    return "_s" + "".join(ch for ch in session_id if ch.isalnum())[:8]


def scratch_name(base: str, session_id: str) -> str:
    """The theory name a scratch use of ``base`` gets on session ``session_id``."""
    return base + suffix(session_id) if Config.SHARED_PROVER else base


def rename_header(text: str, session_id: str) -> str:
    """``text`` with the theory name of its header made unique for the session."""
    if not Config.SHARED_PROVER:
        return text
    m = _HEADER.search(_blank_comments(text))
    if m is None:
        return text
    return text[:m.end(2)] + suffix(session_id) + text[m.end(2):]

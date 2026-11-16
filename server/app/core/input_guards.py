"""Input guards shared by every text- and path-accepting API surface.

Three guards, one module, so the policy has a single source of truth:

1. ``reject_code_execution(text)`` — refuse Isar text that could execute ML,
   touch the filesystem, or install ML-level hooks. **What it is for** (owner's ML-ban
   decision C, 2026-11-15/16): it is a *verdict-integrity filter for the strict mode*
   (``ISABELLE_ALLOW_ML_COMMANDS=false``, used for training and evaluation), so that a
   submitted text cannot defeat the server's verdict checks with ML. It is NOT a security
   boundary: a denylist over Isabelle's open syntax cannot be one. Security comes from
   isolation in both modes (no secrets in a prover's environment; an API limited to its
   users). Before this guard existed
   only ``POST /diagnostic`` was protected (``diagnostic_guard``); ``commands``,
   ``verify_chunk``, ``PUT /document`` and the lease-free ``bigstep`` accepted
   ``ML ‹OS.Process.system "..."›`` verbatim, and the heap pool ran
   ``isabelle build`` on caller-chosen directories. The denylist is reused from
   ``diagnostic_guard`` so a new dangerous keyword is a one-line edit there.

   To avoid false positives on ordinary proofs, the text is first reduced to its
   *command skeleton*: nested ``(* *)`` comments are removed and the bodies of
   string literals (``"…"``), cartouches (``‹…›`` / ``\\<open>…\\<close>``) and
   alt-strings (``` `…` ```) are blanked. Isar command keywords always sit
   OUTSIDE those literals (``ML ‹…›``, ``ML_file "…"``, ``setup ‹…›``), so the
   keyword survives the reduction while a comment such as ``(* no ML here *)``
   or a lemma about a constant named ``setup`` inside a string does not.

   What the guard covers, after the 2026-11-15 census of Isabelle2026 (SRV-24):
   - commands that evaluate ML or touch files (``ML``, ``setup``, ``method_setup``,
     ``ML_file``, ``generate_file``, ``compile_generated_files``, the translations, ...);
   - the proof methods ``tactic`` and ``raw_tactic``, whose argument is ML text, also in
     the qualified form ``Pure.tactic``;
   - ``code_printing``, whose target-language text ``value`` / ``eval`` / ``quickcheck`` /
     ``code_reflect`` compile and run;
   - ML-evaluating document antiquotations (``@{ML …}``, ``@{ML_type …}``,
     ``@{define_ML …}``, ``\\<^ML>‹…›``, …) inside document text and formal comments. The
     skeleton blanks those, so ``diagnostic_guard.find_ml_antiquotation`` scans the raw
     text, with decimal escapes decoded and any non-identifier antiquotation name refused.
   ``axiomatization`` is refused as well (a candidate proof has no business adding axioms).
   Round 3 (2026-11-16, SRV-24 reopened) closed four more routes the implementation review
   found live: a method name given as a ``"…"`` string, compared by its whole decoded content
   (``("tactic" ‹…›)``, ``"\\116actic"``, ``"Pure.raw_tactic"``; IR-1); every ``ML*`` /
   ``define_ML*`` antiquotation by pattern, the ``_def`` / ``_ref`` variants included (IR-2);
   Isabelle's escapes inside alt-strings, so an escaped back-quote no longer ends one early
   (IR-3); and ``@{lemma … by method}``, which runs its method inside document text (IR-15).
   Known false positives: a fact or constant named ``tactic``, ``raw_tactic`` or
   ``code_printing`` outside a literal, as one named ``setup`` or ``oracle`` already is; a
   string whose whole content is ``tactic`` or ``raw_tactic`` (``term "tactic"``); an
   ``@{lemma …}`` in document text; and an ``@{`` that only looks like an antiquotation, e.g.
   inside an inner-syntax string.

   Gated by ``Server.ALLOW_ML_COMMANDS`` (env ``ISABELLE_ALLOW_ML_COMMANDS``): with it true
   (the permissive mode, the server default since round 3's U15, owner MD0) nothing is
   refused, as in Isabelle itself.

2. ``validate_safe_name(value, what)`` — identifiers that become path segments
   or CLI arguments (``task_group``, ``session_name``, heap image ``session`` /
   ``platform``): ``^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$``, and never ``.``/``..``.
   Closes the ``task_group="../../tmp/x"`` manifest write and the
   ``DELETE /heaps/images/..%2F..`` glob-into-rmtree paths.

3. ``validate_project_path(path)`` — heap ``project`` directories must be
   absolute and resolve under one of ``Heap.ALLOWED_ROOTS`` (env
   ``ISABELLE_HEAP_POOL_ALLOWED_ROOTS``, colon-separated, default
   ``/app:/root/.isabelle``). ``isabelle build -d <project>`` executes whatever
   theories (and ROOT) live there, so the directory set must be operator-chosen.

All three raise ``ValueError`` with a client-readable message; the Pydantic
models surface that as HTTP 422, the router as ``HTTPException(422)``.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, Optional

from server.app.core.config import Heap, Server
from server.app.core.diagnostic_guard import _DANGEROUS_RE, find_ml_antiquotation

# --------------------------------------------------------------------------
# 1. Code-execution guard

_CARTOUCHE_OPEN = "‹"   # ‹
_CARTOUCHE_CLOSE = "›"  # ›
_ASCII_OPEN = "\\<open>"
_ASCII_CLOSE = "\\<close>"


def _decode_escape(text: str, i: int, quote: str) -> tuple[str, int]:
    """Read the escape at ``text[i] == "\\"`` inside a quoted literal as Isabelle's
    ``Symbol_Pos.scan_str`` does (I26 ``Pure/General/symbol_pos.ML:115-118``): the quote,
    a backslash, or three decimal digits. Returns (decoded text, index after the escape).
    Anything else is a lexical error in Isabelle; the guard consumes two characters, which
    keeps the literal open (the conservative direction)."""
    nxt = text[i + 1] if i + 1 < len(text) else ""
    if nxt in (quote, "\\"):
        return nxt, i + 2
    digits = text[i + 1:i + 4]
    if len(digits) == 3 and digits.isdigit() and int(digits) <= 255:
        return chr(int(digits)), i + 4
    return "\\" + nxt, i + 2


def _lex_literals(text: str, drop_comments: bool) -> tuple[str, list[str]]:
    """One pass over ``text`` as Isabelle's outer lexer reads it. Returns the text with
    literal bodies blanked (delimiters and newlines kept; comments dropped when asked) and
    the decoded contents of every ``"…"`` string found outside comments and cartouches."""
    out: list[str] = []
    strings: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if drop_comments and text.startswith("(*", i):
            depth = 1
            i += 2
            while i < n and depth > 0:
                if text.startswith("(*", i):
                    depth += 1
                    i += 2
                elif text.startswith("*)", i):
                    depth -= 1
                    i += 2
                else:
                    if text[i] == "\n":
                        out.append("\n")
                    i += 1
            continue
        if ch in ('"', "`"):  # a string or an alt-string: the same escapes (IR-3)
            out.append(ch)
            i += 1
            content: list[str] = []
            while i < n and text[i] != ch:
                if text[i] == "\\" and i + 1 < n:
                    piece, j = _decode_escape(text, i, ch)
                    out.extend("\n" for c in text[i:j] if c == "\n")
                    content.append(piece)
                    i = j
                    continue
                if text[i] == "\n":
                    out.append("\n")
                content.append(text[i])
                i += 1
            if i < n:
                out.append(ch)
                i += 1
            if ch == '"':
                strings.append("".join(content))
            continue
        if ch == _CARTOUCHE_OPEN or text.startswith(_ASCII_OPEN, i):
            if ch == _CARTOUCHE_OPEN:
                out.append(_CARTOUCHE_OPEN)
                i += 1
            else:
                out.append(_ASCII_OPEN)
                i += len(_ASCII_OPEN)
            depth = 1
            while i < n and depth > 0:
                if text[i] == _CARTOUCHE_OPEN:
                    depth += 1
                    i += 1
                elif text.startswith(_ASCII_OPEN, i):
                    depth += 1
                    i += len(_ASCII_OPEN)
                elif text[i] == _CARTOUCHE_CLOSE:
                    depth -= 1
                    i += 1
                elif text.startswith(_ASCII_CLOSE, i):
                    depth -= 1
                    i += len(_ASCII_CLOSE)
                else:
                    if text[i] == "\n":
                        out.append("\n")
                    i += 1
            if depth == 0:
                out.append(_CARTOUCHE_CLOSE)
            continue
        out.append(ch)
        i += 1
    return "".join(out), strings


def strip_isar_literals(text: str, *, drop_comments: bool = False) -> str:
    """Blank the *contents* of Isar literals, keeping the delimiters and every
    newline (so any line-based reporting stays aligned).

    Handles: ``"…"`` and alt-strings ``` `…` ``` with Isabelle's escapes (the quote, a
    backslash, ``\\ddd``; an escaped back-quote does not end an alt-string, IR-3), and
    nested cartouches in both the Unicode (``‹ ›``) and ASCII (``\\<open> \\<close>``)
    spellings. An unterminated literal blanks to end of text — the conservative
    direction (nothing after it can be a hidden command).

    With ``drop_comments``, nested ``(* … *)`` comments are removed in the SAME
    pass, as Isabelle's lexer reads them: a ``(*`` inside a literal is literal
    text, and quotes or cartouches inside a comment are comment text. Two
    separate passes disagree with Isabelle: comments first let a ``"(*"`` string
    swallow a real command up to a later ``"*)"`` (SRV-24, found by the census).
    """
    return _lex_literals(text, drop_comments)[0]


def command_skeleton(text: str) -> str:
    """Comments removed, literal bodies blanked — what is left is the sequence
    of Isar keywords, names and symbols that the outer syntax will dispatch on.
    One pass, so comments and literals are read as Isabelle reads them."""
    return strip_isar_literals(text, drop_comments=True)


# A method name given as a "…" string (IR-1): Isabelle's `Parse.name` accepts a string and
# resolves it by its content (I26 Pure/Isar/parse.ML:258-260, Pure/Isar/method.ML:694-699),
# so `apply ("tactic" ‹…›)` runs ML. The WHOLE decoded content is compared, never a word
# inside it; an alt-string or a cartouche is not a name there (a cartouche in method
# position is the separate `cartouche` method source).
_QUOTED_METHOD_RE = re.compile(r"(?:[A-Za-z][A-Za-z0-9_']*\.)*(?:tactic|raw_tactic)")


def find_code_execution(text: str) -> Optional[str]:
    """Return the first denylisted keyword that appears as a standalone token in
    the command skeleton of ``text``, else the first ``"…"`` string that names a refused
    method, else the first ML-evaluating or method-running document antiquotation in the
    raw text; None when there is none. Does NOT consult the policy switch — callers that
    want the switch use ``reject_code_execution``."""
    if not isinstance(text, str) or not text:
        return None
    skeleton, strings = _lex_literals(text, drop_comments=True)
    m = _DANGEROUS_RE.search(skeleton)
    if m:
        return m.group(0)
    for content in strings:
        if _QUOTED_METHOD_RE.fullmatch(content):
            return f'"{content}"'
    return find_ml_antiquotation(text)


def ml_mode() -> str:
    """The server's code-execution mode, as responses report it (owner MD2): ``"strict"``
    (``ISABELLE_ALLOW_ML_COMMANDS=false``; training and evaluation) or ``"permissive"``."""
    return "permissive" if Server.ALLOW_ML_COMMANDS else "strict"


def reject_code_execution(text: str, *, what: str = "text") -> str:
    """Raise ``ValueError`` if ``text`` contains a code-executing / IO Isar
    command and the server policy forbids them; otherwise return ``text``
    unchanged. See the module docstring for the exact rule."""
    if Server.ALLOW_ML_COMMANDS:
        return text
    kw = find_code_execution(text)
    if kw is not None:
        raise ValueError(
            f"{what} contains the code-executing construct '{kw}', which this server "
            "rejects (ML commands, ML tactics, code_printing, ML antiquotations and "
            "file-IO commands are disabled; set ISABELLE_ALLOW_ML_COMMANDS=true to "
            "permit them)"
        )
    return text


# --------------------------------------------------------------------------
# 2. Safe identifiers used as path segments / CLI arguments

SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def validate_safe_name(value: str, what: str = "name") -> str:
    """A single path-segment-safe identifier (no slashes, no whitespace, no
    leading dot, max 64 chars, never ``.`` or ``..``)."""
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a string")
    # fullmatch: `$` alone would accept a trailing newline.
    if value in {".", ".."} or not SAFE_NAME_RE.fullmatch(value):
        raise ValueError(
            f"invalid {what} {value!r}: use letters, digits, '_', '-', '.', "
            "starting with a letter or digit (max 64 chars)"
        )
    return value


# Theory / import names that get quoted into a generated `theory … imports …`
# header (session.py::_build_theory_header, thy_init wrappers). The builder
# wraps non-identifier names in double quotes WITHOUT escaping, so a name
# containing `"` could close the quote and inject further commands. Allow the
# characters real Isabelle theory names use — identifiers, session-qualified
# `HOL-Analysis.Derivative`, path-like `~~/src/HOL/Foo`, `$AFP/thys/X` — and
# nothing that can break out of a string or span whitespace.
IMPORT_NAME_RE = re.compile(r"^[A-Za-z0-9_'.\-/~$]{1,200}$")


def validate_import_name(value: str) -> str:
    if not isinstance(value, str) or not IMPORT_NAME_RE.fullmatch(value):
        raise ValueError(
            f"invalid theory/import name {value!r}: quotes, whitespace and control "
            "characters are not allowed"
        )
    return value


def validate_import_names(values: Iterable[str]) -> list[str]:
    return [validate_import_name(v) for v in values]


# Big-step writes these two into its generated ROOT and file name (SRV-27, EVAL_S3F R0). A
# `field` holding a quote added session options (`quick_and_dirty`, `skip_proofs`) and a
# second session, and `lemma "False"` built (live); a `theory_name` with `../` wrote the
# file outside the temporary directory. A session name is letters, digits, `_` and `-`
# (HOL-Analysis, the heap pool's names); an unknown one is left to the build, which refuses
# it with Isabelle's own error. A theory name here is a short identifier.
SESSION_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")
SHORT_THEORY_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_']{0,99}")


def validate_session_name(value: str, what: str = "field") -> str:
    if not isinstance(value, str) or not SESSION_NAME_RE.fullmatch(value):
        raise ValueError(f"invalid {what} {value!r}: a session name has letters, digits, '_' "
                         "and '-' only")
    return value


def validate_short_theory_name(value: str, what: str = "theory_name") -> str:
    if not isinstance(value, str) or not SHORT_THEORY_NAME_RE.fullmatch(value):
        raise ValueError(f"invalid {what} {value!r}: a theory name starts with a letter and has "
                         "letters, digits, '_' and quote marks only (no path)")
    return value


# --------------------------------------------------------------------------
# 3. Heap project directories

def _allowed_roots(roots: Optional[Iterable[str]] = None) -> list[Path]:
    raw = list(roots) if roots is not None else Heap.ALLOWED_ROOTS
    return [Path(r).resolve() for r in raw if r]


def is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def validate_project_path(project: str, roots: Optional[Iterable[str]] = None) -> str:
    """``project`` must be an absolute path whose resolved form lies under one
    of the allowed roots (``Heap.ALLOWED_ROOTS`` unless ``roots`` is given).
    Existence is NOT checked here (the pool does that with a 404); this is the
    authorization check only. Returns ``project`` unchanged."""
    if not isinstance(project, str) or not project.strip():
        raise ValueError("project must be a non-empty absolute path")
    p = Path(project)
    # The server runs in a Linux container, so "/app/x" is the real shape;
    # accept POSIX-absolute on any host (Windows dev/test) as well.
    if not (p.is_absolute() or project.startswith("/")):
        raise ValueError(f"project must be an absolute path, got {project!r}")
    resolved = p.resolve()
    allowed = _allowed_roots(roots)
    if not any(is_under(resolved, r) for r in allowed):
        raise ValueError(
            f"project {project!r} is outside the allowed heap roots "
            f"({':'.join(str(r) for r in allowed) or '<none>'}); set "
            "ISABELLE_HEAP_POOL_ALLOWED_ROOTS to widen"
        )
    return project


def assert_within(path: Path, root: Path, what: str = "path") -> Path:
    """Defensive containment check for paths the server is about to write or
    delete. Raises ``ValueError`` if ``path`` resolves outside ``root``."""
    rp, rr = path.resolve(), root.resolve()
    if not is_under(rp, rr):
        raise ValueError(f"{what} {path} escapes {root}")
    return rp

"""Regex gatekeeping for the diagnostic-command passthrough endpoint.

`POST /sessions/{id}/diagnostic` runs an ARBITRARY Isar command transiently
(insert edit -> read its writeln/state output -> discard the edit). Because the
string is processed by the prover, we must refuse anything that could execute
code, touch the filesystem, or smuggle a second (non-diagnostic) command past
the transient contract. Two layers:

  1. Allowlist (positive): the LEADING command keyword must be a known read-only
     diagnostic -- the ``print_*`` / ``find_*`` families (Isabelle's naming
     convention for ``Toplevel.keep`` inspectors) plus an explicit set of
     non-prefixed ones (``thm``, ``term``, ``prop``, ``typ``, ``prf``, ...).
  2. Denylist (defense in depth): NO ML-evaluating / IO / setup keyword may
     appear anywhere as a standalone token. This blocks ``thm foo\\nML ‹...›``
     style injection where a second command would still execute BEFORE the edit
     is discarded -- the only genuine code-execution risk left once the first
     keyword is allowlisted.

Both sets live here so a new Isabelle version / new diagnostic is a one-line
edit. ``validate_diagnostic_command`` raises ``ValueError`` on rejection; the
Pydantic request model surfaces that as HTTP 422.

Trade-off: the denylist is intentionally conservative and token-based, so a
legitimate but unusual query such as ``find_theorems name: ML`` is also refused.
Safety is preferred over that rare convenience; loosen the denylist here if it
proves too aggressive.
"""

from __future__ import annotations

import re
from typing import Final, Optional

from server.app.core.config import Server

# Leading-keyword allowlist ---------------------------------------------------
# print_*/find_* are, by Isabelle convention, read-only inspectors. This prefix
# rule covers the whole family across Pure, HOL and the AFP without enumerating
# every command (print_theorems, find_theorems, print_induct_rules, ...).
_ALLOWED_PREFIX_RE: Final = re.compile(r"^(?:print|find)_[A-Za-z0-9_]+$")

# Non-prefixed diagnostics from Pure.thy section "Diagnostic commands" and
# section "Dependencies", plus the common HOL search command unused_thms.
_ALLOWED_EXPLICIT: Final = frozenset(
    {
        "thm",
        "prf",
        "full_prf",
        "prop",
        "term",
        "typ",
        "help",
        "welcome",
        "thy_deps",
        "class_deps",
        "locale_deps",
        "thm_deps",
        "thm_oracles",
        "unused_thms",
    }
)

# Denylist: code-execution / filesystem / setup keywords, and `axiomatization`
# (a chunk that postulates an axiom and uses it is "proved" in-session and
# accepted by a cold build alike; a candidate proof has no business adding
# axioms). Rejected if they occur ANYWHERE as a standalone
# token. Word boundaries use Isar identifier chars (letters, digits,
# underscore, prime) so "ML" inside "print_ML_antiquotations" does NOT match
# (it is preceded by '_').
# It also holds two proof METHODS whose argument is ML text, `tactic` and
# `raw_tactic` (Isabelle2026 Pure/Isar/method.ML:817,819), and
# `code_printing`, whose target-language text is spliced into generated code that
# `value`, `eval`, `quickcheck` or `code_reflect` then compile and run.
_DANGEROUS_RE: Final = re.compile(
    r"(?<![A-Za-z0-9_'])(?:"
    r"axiomatization|tactic|raw_tactic|code_printing|"
    r"ML|ML_val|ML_command|ML_prf|ML_file(?:_debug|_no_debug)?|ML_export|"
    r"SML_file(?:_debug|_no_debug)?|SML_export|SML_import|"
    r"setup|local_setup|declaration|syntax_declaration|"
    r"attribute_setup|method_setup|simproc_setup|oracle|"
    r"parse_translation|print_translation|typed_print_translation|"
    r"parse_ast_translation|print_ast_translation|"
    r"external_file|generate_file|compile_generated_files|"
    r"export_generated_files|scala_build_generated_files"
    r")(?![A-Za-z0-9_'])"
)

# ML-evaluating document antiquotations.
# `@{ML …}`, `@{ML_type …}`, `@{define_ML …}` and the others join the user's tokens into an ML
# program and evaluate it, so closing the wrapper's parenthesis runs arbitrary ML. Isabelle2026
# registers 21 of them: `ML`, `ML_infix`, `ML_type`, `ML_structure`, `ML_functor`, each also
# as `_def` and `_ref` (Pure/Thy/document_antiquotations.ML:394-398 through
# `Latex.index_variants`, Pure/General/latex.ML:230-231), and six `define_ML*` (:400-405).
# They are matched by pattern, so a variant a later Isabelle adds is refused too; `ML_text`
# (:399) only prints its argument and stays allowed. `@{lemma prop by method}` runs its method
# (:256-264, `Proof.global_terminal_proof`), which the command skeleton cannot see inside
# document text, so `lemma` is refused in the `@{…}` form (its control form `\<^lemma>‹…›`
# takes one cartouche and cannot carry `by`).
# They live inside document text (`text ‹…›`, formal comments), which the command skeleton
# blanks, so they are found on the RAW text. Isabelle accepts the name as an identifier, a
# quoted string with decimal escapes, after a comment, and `@{` itself written as `\064{` in
# the string form of `text "…"` (all seen live), so: decimal escapes are decoded first, any
# antiquotation whose name is not a plain identifier is refused, and the ML names are refused
# in both the `@{…}` and `\<^…>` forms. A qualifier is cut before matching (`Pure.ML`).
_ML_ANTIQ_RE: Final = re.compile(r"(?:define_)?ML(?:_[A-Za-z]+)*")
_ML_ANTIQ_ALLOWED: Final = frozenset({"ML_text"})
_METHOD_ANTIQ_NAMES: Final = frozenset({"lemma"})  # @{…} form only, see above
_ML_CONTROL_RE: Final = re.compile(r"\\<\^((?:[A-Za-z][A-Za-z0-9_']*\.)*[A-Za-z][A-Za-z0-9_]*)>")
_ANTIQ_OPEN_RE: Final = re.compile(r"@\{\s*")
_ANTIQ_NAME_RE: Final = re.compile(r"[A-Za-z][A-Za-z0-9_'.]*")
_DECIMAL_ESCAPE_RE: Final = re.compile(r"\\(\d{3})")


def is_ml_antiquotation(name: str) -> bool:
    """An antiquotation name (qualifier cut) that evaluates ML: the `ML*` / `define_ML*`
    family by pattern, except `ML_text`."""
    base = name.rsplit(".", 1)[-1]
    return bool(_ML_ANTIQ_RE.fullmatch(base)) and base not in _ML_ANTIQ_ALLOWED


def find_ml_antiquotation(text: str) -> Optional[str]:
    """Return the first ML-evaluating, method-running (`@{lemma}`) or unreadable document
    antiquotation in ``text``, as it would be shown to the client, else None. Scans the raw
    text after decoding Isabelle's ``\\ddd`` decimal escapes, as the outer lexer does for
    strings."""
    decoded = _DECIMAL_ESCAPE_RE.sub(lambda m: chr(int(m.group(1))), text)
    for control in _ML_CONTROL_RE.finditer(decoded):
        if is_ml_antiquotation(control.group(1)):
            return control.group(0)
    for opener in _ANTIQ_OPEN_RE.finditer(decoded):
        rest = decoded[opener.end() :]
        name = _ANTIQ_NAME_RE.match(rest)
        if name is None:
            return "@{" + rest[:12]  # quoted, escaped, cartouche or comment-led name
        base = name.group(0).rsplit(".", 1)[-1]
        if is_ml_antiquotation(base) or base in _METHOD_ANTIQ_NAMES:
            return "@{" + name.group(0)
    return None


# First run of command-name characters (the outer-syntax keyword).
_HEAD_RE: Final = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_]*)")

# The diagnostics Isabelle2026 also offers as query operations of the same name
# (Pure/Tools/find_theorems.ML, Pure/Tools/find_consts.ML): they run as an overlay on the
# current state, so they edit no document (Scala `Find_Query`); every other diagnostic is
# inserted, read and removed again.
QUERY_OPERATIONS: Final = frozenset({"find_theorems", "find_consts"})


def is_query_operation(command: str) -> bool:
    """The command's head is one of Isabelle's query operations (``QUERY_OPERATIONS``)."""
    head = _HEAD_RE.match(command)
    return head is not None and head.group(1) in QUERY_OPERATIONS


# Control characters other than tab/newline are never valid in a command.
_CONTROL_RE: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def validate_diagnostic_command(command: str) -> str:
    """Return the stripped command if it is a safe read-only diagnostic, else
    raise ``ValueError``. See the module docstring for the policy."""
    if not isinstance(command, str):
        raise ValueError("command must be a string")
    cmd = command.strip()
    if not cmd:
        raise ValueError("command must not be empty")
    if len(cmd) > Server.DIAGNOSTIC_MAX_LEN:
        raise ValueError(f"command too long (> {Server.DIAGNOSTIC_MAX_LEN} chars)")
    if _CONTROL_RE.search(cmd):
        raise ValueError("command contains disallowed control characters")

    head_match = _HEAD_RE.match(cmd)
    if not head_match:
        raise ValueError("command must start with a diagnostic keyword")
    head = head_match.group(1)
    if not (head in _ALLOWED_EXPLICIT or _ALLOWED_PREFIX_RE.match(head)):
        raise ValueError(
            f"'{head}' is not an allowed diagnostic command "
            "(expected thm/term/prop/typ/prf, or a print_*/find_* inspector)"
        )

    danger = _DANGEROUS_RE.search(cmd)
    if danger:
        raise ValueError(
            f"command contains a disallowed keyword '{danger.group(0)}' "
            "(code-execution / IO commands are not permitted)"
        )
    antiq = find_ml_antiquotation(cmd)  # e.g. in a formal comment after an allowed head
    if antiq:
        raise ValueError(
            f"command contains a disallowed antiquotation '{antiq}' "
            "(ML-evaluating antiquotations are not permitted)"
        )
    return cmd

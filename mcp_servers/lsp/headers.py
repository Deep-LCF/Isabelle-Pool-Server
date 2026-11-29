"""Theory-header and text helpers of the LSP MCP server: a source's imports and session image
as the server parses them, and the text a scratch attempt runs. Split out of pool.py at the
source-size gate (pool.py re-exports every name here)."""

from __future__ import annotations

from typing import List, Optional, Tuple

from client._base import ServerError
from client.async_client import PoolAsyncClient

from .config import Config


async def header_fields(
    client: PoolAsyncClient,
    text: str,
) -> Tuple[List[str], Optional[str]]:
    """(imports, suggested_field) of a full .thy source's header.

    Asks the server's header read (`POST /api/v1/parse_theory_header`: Isabelle's own
    `Thy_Header`, which skips a leading `(* TASK: ... *)` comment). Going through
    the endpoint keeps the MCP free of server code and guarantees it reads
    headers, and picks the session image for them, exactly as the server it
    talks to does (`suggested_field`: by Isabelle's session graph). A header Isabelle
    cannot read (`header_unreadable`) names no import: the file's load then answers
    Isabelle's error."""
    try:
        resp = await client.parse_theory_header(text)
    except ServerError as e:
        if e.error != "header_unreadable":
            raise
        return [], None
    return list(resp.get("imports") or []), resp.get("suggested_field") or None


async def header_imports(client: PoolAsyncClient, text: str) -> List[str]:
    """Import names from a full .thy source's header (quotes stripped)."""
    imports, _ = await header_fields(client, text)
    return imports


def header_text(imports: List[str]) -> str:
    """A one-line header naming `imports`, for the server's header read when a tool
    gets an import list instead of a source (isabelle_run_code)."""
    return "theory Scratch imports " + " ".join(f'"{i}"' for i in imports) + " begin"


def field_for(suggested: Optional[str]) -> str:
    """The field a binding or scratch session starts on: the server's
    suggestion when Config.FIELD_FROM_IMPORTS is on and the header named a
    session image, else Config.DEFAULT_FIELD (ISABELLE_MCP_LSP_FIELD, "HOL":
    what the client sent on its own before the knob existed). An image the
    server lacks is built on first use, inside the acquire."""
    if Config.FIELD_FROM_IMPORTS and suggested:
        return suggested
    return Config.DEFAULT_FIELD


def attempt_prefix(text: str, line: int) -> str:
    """The file's text BEFORE 1-based `line` (multi_attempt prefix truncation)."""
    lines = text.splitlines()
    return "\n".join(lines[: line - 1]) + "\n"

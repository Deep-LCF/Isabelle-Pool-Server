"""Response model of the symbol table endpoint (``routes/symbols.py``)."""

from typing import Dict

from pydantic import BaseModel, Field


class SymbolsResponse(BaseModel):
    symbols: Dict[str, str] = Field(
        description='Isabelle\'s symbols, keyed by name: {"\\<le>": "≤", ...}, from '
        "$ISABELLE_HOME/etc/symbols of the running server; empty without an Isabelle install."
    )
    count: int
    available: bool = Field(description="False when the server runs without an Isabelle install.")
    ascii_output: bool = Field(
        description="Whether rendered output and fill methods come back in \\<name> notation."
    )

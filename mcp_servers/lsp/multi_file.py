"""MULTI_FILE: an open file and the files it imports are one document that the server reads from
disk; the header is part of it."""
from __future__ import annotations

import re

from .header_context import file_context


def header_of(text: str) -> str:
    """The text up to the header's `begin` (a longer piece when a comment contains the word)."""
    return re.split(r"\bbegin\b", text, maxsplit=1)[0]


async def text_changed(pool, binding, text: str) -> bool:
    """Whether the file's own text is new since the last check (a changed header is followed). The
    file is checked again either way: the server compares the imported files too."""
    changed = text != binding.cached_text
    if changed and binding.cached_text is not None:
        await follow_header(pool, binding, text)
    return changed


async def follow_header(pool, binding, text: str) -> None:
    """MULTI_FILE: a changed header is part of the synced text, except when its imports need
    another image or other session directories than the session has: then a new session."""
    if binding.heap_session or header_of(text) == header_of(binding.cached_text or ""):
        return
    _, field_, dirs = await file_context(await pool.client(), text, binding.file_path, None)
    if (field_, tuple(dirs)) == binding.context:
        return
    fresh = await pool._create_binding(
        binding.file_path, binding.task_group, None, None, release_old=False)
    await pool._safe_destroy(binding)
    for name in ("session_id", "lease_id", "context"):
        setattr(binding, name, getattr(fresh, name))
    binding.running_since = {}
    async with pool._bindings_lock:
        pool._bindings[binding.file_path] = binding

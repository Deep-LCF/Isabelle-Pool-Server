"""A heap session's pool key holds the heap's build time: after a rebuild, an idle session started on the old
image (the old code) never matches, so an acquire starts a new one (tracker SRV-129)."""

from __future__ import annotations

import asyncio
from typing import Any, Dict

from server.app.api.v1.routes import sessions as session_routes


class _Pool:
    def __init__(self, entry: Dict[str, Any]) -> None:
        self.entry = entry

    async def resolve_for_session(
        self, task_group: str, heap_session: Any, project: Any
    ) -> Dict[str, Any]:
        return dict(self.entry)


def _entry(built_at: Any) -> Dict[str, Any]:
    return {
        "session_name": "Proj",
        "theory_files": [{"path": "/p/Top.thy"}],
        "root_dir": "/p",
        "fingerprint": "f1",
        "built_at": built_at,
    }


def _key(entry: Dict[str, Any]) -> str:
    return asyncio.run(
        session_routes._resolve_heap_for_session(  # pylint: disable=protected-access
            _Pool(entry), "g", None, "/p"
        )
    )[3]


def test_a_rebuild_changes_the_key_and_the_same_build_keeps_it() -> None:
    first, rebuilt = _key(_entry(1000.5)), _key(_entry(2000.25))
    assert first != rebuilt  # same fingerprint, new build: no old session matches
    assert first == _key(_entry(1000.5))  # the same build: its idle sessions are reused
    assert first.startswith("g:f1:")


def test_the_rest_of_the_answer_is_unchanged() -> None:
    theories, field, dirs, _ = asyncio.run(
        session_routes._resolve_heap_for_session(  # pylint: disable=protected-access
            _Pool(_entry(1.0)), "g", None, "/p"
        )
    )
    assert (theories, field, dirs) == (["Proj.Top"], "Proj", ["/p"])

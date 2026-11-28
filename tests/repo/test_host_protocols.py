"""Every host Protocol a component reads (CLAUDE.md, "Code organisation": composition, typed
interfaces, fakes that implement them in full): the pool implements each one, the LSP pool its
scratch pool's, the gateway's life the reaper's factory call. ``runtime_checkable``: the presence of
every member; mypy checks their types where the host is passed."""
from __future__ import annotations

import pytest

from server.app.automation.sledgehammer_slots import SlotHost
from server.app.fill.fill_sorries import FillHost
from server.app.gateway.backend_reaper import BackendFactory, ReaperHost
from server.app.memory.memory_host import AtpHost, HookHost, MemoryHost, MonitorHost, RankHost
from server.app.sessions.session_manager import SessionManager

POOL_HOSTS = (ReaperHost, AtpHost, MonitorHost, RankHost, HookHost, MemoryHost, SlotHost, FillHost)


@pytest.mark.parametrize("proto", POOL_HOSTS, ids=lambda p: p.__name__)
def test_the_pool_implements_its_components_hosts(proto: type) -> None:
    sm = SessionManager()
    assert isinstance(sm, proto), proto.__name__


def test_the_gateways_life_is_the_reapers_factory() -> None:
    assert isinstance(SessionManager().gateway_life, BackendFactory)


def test_the_lsp_pool_hosts_its_scratch_pool() -> None:
    pytest.importorskip("mcp")
    from mcp_servers.lsp.pool import LspPool  # noqa: PLC0415
    from mcp_servers.lsp.scratch import ScratchHost  # noqa: PLC0415

    assert isinstance(LspPool(), ScratchHost)

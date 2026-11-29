"""Every host Protocol a component reads (CLAUDE.md, "Code organisation": composition, typed
interfaces, fakes that implement them in full): the pool implements each one, the LSP pool its
scratch pool's, the gateway's life the reaper's factory call. ``runtime_checkable``: the presence of
every member; mypy checks their types where the host is passed. The shared fakes of
``tests/fakes/hosts.py`` implement the same Protocols, every member and every method's
parameters."""

from __future__ import annotations

import importlib.util
import inspect
import typing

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


def _members(proto: type) -> dict:
    """Every member a Protocol declares, its bases' included: name -> the declared object (a
    function, a property, or None for an annotation only)."""
    out: dict = {}
    for klass in reversed(proto.__mro__):
        if not getattr(klass, "_is_protocol", False) or klass is typing.Protocol:
            continue
        for name in getattr(klass, "__annotations__", {}):
            if not name.startswith("_"):
                out.setdefault(name, None)
        for name, value in vars(klass).items():
            if not name.startswith("_"):
                out[name] = value
    return out


def _fakes() -> list:
    from tests.fakes.hosts import FakeBackendFactory, FakePool  # noqa: PLC0415

    cases = [(proto, FakePool) for proto in POOL_HOSTS] + [(BackendFactory, FakeBackendFactory)]
    if importlib.util.find_spec("mcp") is not None:
        from mcp_servers.lsp.scratch import ScratchHost  # noqa: PLC0415
        from tests.fakes.hosts import FakeScratchHost  # noqa: PLC0415

        cases.append((ScratchHost, FakeScratchHost))
    return cases


@pytest.mark.parametrize("proto, fake", _fakes(), ids=lambda c: c.__name__)
def test_each_shared_fake_implements_its_host_in_full(proto: type, fake: type) -> None:
    """The fakes of ``tests/fakes/hosts.py`` have every member of their Protocols, and each method
    takes the Protocol's parameters, as a coroutine where the Protocol's is one."""
    instance = fake()
    assert isinstance(instance, proto), proto.__name__
    for name, declared in _members(proto).items():
        assert hasattr(instance, name), f"{fake.__name__} lacks {proto.__name__}.{name}"
        if inspect.isfunction(declared):
            mine = getattr(fake, name)
            want = list(inspect.signature(declared).parameters)[1:]
            got = list(inspect.signature(mine).parameters)[1:]
            assert got == want, f"{fake.__name__}.{name}{got} vs {proto.__name__}.{name}{want}"
            assert inspect.iscoroutinefunction(mine) == inspect.iscoroutinefunction(declared), name

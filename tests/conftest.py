"""Shared pytest fixtures.

The server's base logger (``isabelle_pool_server``, server/app/core/logging.py) has
``propagate = False`` so its records are not emitted twice via the root
fallback handlers. pytest's ``caplog`` only listens on the root logger, so
without help no assertion on ``caplog.records`` can ever see a server log line
(2026-10-05: test_cleanup_offloop / test_gateway_resilience had been failing
since they were written). This fixture attaches caplog's handler to the base
logger for the duration of every test.
"""
from __future__ import annotations

import logging

import pytest

from server.app.core.logging import BASE_LOGGER_NAME
from server.app.services import build_verify
from tests.fixes5_row_fields import _c3_row_fields  # noqa: F401  (fixture c3_row_fields)

#: What the unit tests take Isabelle's global theories to be (IR-20): the real table comes
#: from `isabelle ips_global_theories`, which the host has not got.
GLOBAL_THEORIES = frozenset({"Main", "Complex_Main", "Pure", "ML_Bootstrap"})


@pytest.fixture(autouse=True)
def _global_theories(monkeypatch):
    monkeypatch.setattr(build_verify, "_GLOBAL_THEORIES", GLOBAL_THEORIES)


@pytest.fixture(autouse=True)
def _capture_server_logs(caplog):
    base = logging.getLogger(BASE_LOGGER_NAME)
    base.addHandler(caplog.handler)
    try:
        yield
    finally:
        base.removeHandler(caplog.handler)

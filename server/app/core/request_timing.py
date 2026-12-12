"""Per-request timing and the request log (one JSON line per HTTP request).

The request-logging middleware (main.py) opens a :class:`RequestTiming` for every request; parts of
the server add the time they spend to it:

- ``worker_wait_ms`` / ``worker_ms`` / ``worker_sum_ms`` / ``worker_calls``: the event loop's
  default executor is a :class:`TimedExecutor` (installed at startup). Every ``asyncio.to_thread``
  call of a request -- the Py4J calls into the Isabelle backend -- records when it waited for a
  free worker thread and when it ran (wall-time unions; see :class:`RequestTiming`).
- ``slot_wait_ms``: time a sledgehammer waited for a slot (api/v1/deps.py).
- ``session_id``: set by the ``LeasedSession`` dependency.

The middleware then writes the record (see :func:`write`) to ``ISABELLE_SERVER_REQUEST_LOG``
(default ``<log dir>/requests.jsonl``; empty = off) and returns the total as the response header
``X-Server-Duration-Ms``. Clients that send ``X-Client-Id`` / ``X-Call-Id`` (the MCP servers: one
id per agent, one per tool call) find them in the record, so requests can be grouped by agent and
by tool call even when many agents share the server.

The record is a shared mutable object in a ``ContextVar``: the handler runs in a task (and worker
threads run in a copy of its context) that see the same object, so their additions reach the
middleware.
"""
from __future__ import annotations

import concurrent.futures
import contextvars
import json
import logging
import os
import threading
import time
from logging.handlers import RotatingFileHandler
from typing import Any, Callable, Dict, Optional

from server.app.core.config import Logging

CLIENT_ID_HEADER = "X-Client-Id"
CALL_ID_HEADER = "X-Call-Id"
TOOL_HEADER = "X-Tool"
DURATION_HEADER = "X-Server-Duration-Ms"


class RequestTiming:
    """The timing record of one request; thread-safe additions.

    Worker jobs of one request can overlap (e.g. a memory sampler beside a sledgehammer), so
    their waits and runs are kept as intervals: ``worker_ms`` / ``worker_wait_ms`` are the wall
    time covered by at least one job (never more than the request's total), ``worker_sum_ms``
    the plain sum."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.values: Dict[str, Any] = {}
        self._runs: list[tuple[float, float]] = []
        self._waits: list[tuple[float, float]] = []

    def add(self, key: str, amount: float) -> None:
        with self._lock:
            self.values[key] = self.values.get(key, 0) + amount

    def set(self, **values: Any) -> None:
        with self._lock:
            self.values.update({k: v for k, v in values.items() if v is not None})

    def job(self, queued: float, started: float, ended: float) -> None:
        """One worker job (perf_counter seconds): waited queued..started, ran started..ended."""
        with self._lock:
            self._waits.append((queued, started))
            self._runs.append((started, ended))

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            out = dict(self.values)
            runs, waits = list(self._runs), list(self._waits)
        if runs:
            out["worker_calls"] = len(runs)
            out["worker_ms"] = round(_union_s(runs) * 1000, 2)
            out["worker_sum_ms"] = round(sum(e - s for s, e in runs) * 1000, 2)
            out["worker_wait_ms"] = round(_union_s(waits) * 1000, 2)
        if "slot_wait_ms" in out:
            out["slot_wait_ms"] = round(out["slot_wait_ms"], 2)
        return out


def _union_s(intervals: list[tuple[float, float]]) -> float:
    """Total length of the union of closed intervals."""
    total, end = 0.0, float("-inf")
    for start, stop in sorted(intervals):
        if stop <= end:
            continue
        total += stop - max(start, end)
        end = stop
    return total


_CURRENT: contextvars.ContextVar[Optional[RequestTiming]] = contextvars.ContextVar(
    "ips_request_timing", default=None
)


def begin() -> tuple[RequestTiming, contextvars.Token]:
    timing = RequestTiming()
    return timing, _CURRENT.set(timing)


def end(token: contextvars.Token) -> None:
    _CURRENT.reset(token)


def current() -> Optional[RequestTiming]:
    return _CURRENT.get()


def note(**values: Any) -> None:
    """Set fields (e.g. session_id) on the current request's record, if any."""
    timing = _CURRENT.get()
    if timing is not None:
        timing.set(**values)


def add(key: str, amount: float) -> None:
    timing = _CURRENT.get()
    if timing is not None:
        timing.add(key, amount)


class TimedExecutor(concurrent.futures.ThreadPoolExecutor):
    """The loop's default executor, timing each job for the request that submitted it.
    ``run_in_executor`` (and so ``asyncio.to_thread``) calls ``submit`` from the request's task,
    so the record is looked up here, not in the worker thread."""

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any):  # type: ignore[override]
        timing = _CURRENT.get()
        if timing is None:
            return super().submit(fn, *args, **kwargs)
        queued = time.perf_counter()

        def timed() -> Any:
            started = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                timing.job(queued, started, time.perf_counter())

        return super().submit(timed)


_LOGGER_NAME = "ips_request_log"  # not under the base logger: JSON lines only, own file


def _request_logger() -> Optional[logging.Logger]:
    """The JSON-lines logger, (re)configured when the configured path changes."""
    path = Logging.REQUEST_LOG
    if not path:
        return None
    if not os.path.isabs(path):
        path = os.path.join(Logging.LOG_DIR, path)
    log = logging.getLogger(_LOGGER_NAME)
    if getattr(log, "_ips_path", None) != path:
        for old in list(log.handlers):
            log.removeHandler(old)
            old.close()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        handler = RotatingFileHandler(
            path, maxBytes=Logging.REQUEST_LOG_MAX_BYTES,
            backupCount=Logging.REQUEST_LOG_BACKUP_COUNT, encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        log.propagate = False
        log._ips_path = path  # type: ignore[attr-defined]
    return log


def write(record: Dict[str, Any]) -> None:
    """Append one record to the request log (no-op when it is off; never raises)."""
    try:
        log = _request_logger()
        if log is not None:
            log.info(json.dumps(record, default=str))
    except Exception:  # pylint: disable=broad-exception-caught
        logging.getLogger(__name__).warning("request log not written", exc_info=True)

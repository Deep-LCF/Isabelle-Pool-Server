"""One folder per run, with a manifest (owner, 2026-11-21, decision 9: the reviewer's 9e;
re-audit EVAL2-3, EVAL2-5).

Each run of a runner writes into ``runs/<system>[/<variant>]/<run_id>/``:

- ``manifest.json``: the run id, its status (``running``, ``complete``, ``stopped``,
  ``interrupted``, ``crashed``), start and end, the stop's reason, the arbiter server's facts
  (``GET /``, with its ``ml_mode``), the arbiter's rule, and the config with its hash;
- ``results.jsonl``: one row per attempt, each with the run id, the time it was written and
  the arbiter's rule;
- the attempts' final ``.thy`` files and ``logs/`` (and the LSP runner's ``work/``).

The agents' own work folders stay where they are (the I/Q jEdit buffers under
``runs/autocorrode/work``, the Isabelle-MCP mirror under ``runs/isabelle_mcp/work``): jEdit and
the container hold them open. A new run's folder starts empty, so no earlier file can be
scored for it, and a stopped run is marked, so ``analyze.py`` can refuse it."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import socket
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from .arbiter import RULE, ArbiterStop, PoolAsyncClient
from .metrics import MANIFEST, read_manifest  # noqa: F401  (read_manifest: rundir's API too)

RESULTS = "results.jsonl"
STATUSES = ("running", "complete", "stopped", "interrupted", "crashed")
#: The ``GET /`` keys that name the arbiter server and its mode; the rest (sessions, memory,
#: time) change from call to call and are kept for the record only.
STABLE_FACTS = ("service", "version", "ml_mode")


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def new_run_id() -> str:
    """A sortable, unique run id: UTC start time and six random hex digits."""
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(3)


def run_base(runs_dir: Path, system: str, variant: str | None) -> Path:
    """Where a system's (and variant's) runs live: ``runs/<system>[/<variant>]``."""
    return Path(runs_dir) / system / variant if variant else Path(runs_dir) / system


def config_facts(cfg: Any, *, system: str, variant: str | None, prompt: str | None,
                 problems: list[Any], repeats: int) -> dict[str, Any]:
    """What makes two runs comparable: the model, the budgets, the prompt, the problems (their
    names and text), the repeats, the arbiter. ``config_hash`` hashes it."""
    model = cfg.model
    return {
        "system": system,
        "variant": variant,
        "prompt": prompt,
        "model": {"provider": model.provider, "base_url": model.base_url,
                  "model_id": model.model_id, "temperature": model.temperature,
                  "max_tokens": model.max_tokens},
        "system_prompt_sha256": hashlib.sha256(
            (cfg.system_prompt or "").encode("utf-8")).hexdigest(),
        "budgets": {"max_rounds": cfg.budgets.max_rounds,
                    "problem_wall_cap_seconds": cfg.budgets.problem_wall_cap_seconds,
                    "tool_timeout_seconds": cfg.budgets.tool_timeout_seconds},
        "repeats": repeats,
        "problems": [{"name": p.name, "sha256": hashlib.sha256(
            p.full_text.encode("utf-8")).hexdigest()} for p in problems],
        "arbiter": {"gym_url": cfg.arbiter_gym_url,
                    "build_timeout_s": float(os.environ.get("ARBITER_BUILD_TIMEOUT_S", "900"))},
    }


def config_hash(facts: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(facts, sort_keys=True, default=str).encode("utf-8")).hexdigest()


async def read_server_facts(gym_url: str, timeout_s: float = 30.0) -> dict[str, Any]:
    """The arbiter server's ``GET /``, once (a read, not a retry of anything): ``ok``, the
    ``stable`` facts (service, version, ``ml_mode``), the whole ``root`` answer, or the
    ``error`` that kept it from answering."""
    out: dict[str, Any] = {"url": gym_url, "read_at": now_iso(), "ok": False, "stable": None,
                           "root": None, "error": None}
    try:
        async with PoolAsyncClient(base_url=gym_url, timeout=timeout_s) as client:
            body = await client.health()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]  # not JSON, an error status, no answer
        return out
    if not isinstance(body, dict):
        out["error"] = f"GET / is not a JSON object: {str(body)[:200]!r}"
        return out
    out.update(ok=True, root=body, stable={k: body.get(k) for k in STABLE_FACTS})
    return out


@dataclass
class Run:
    """A run's folder and its manifest (saved on every change)."""

    dir: Path
    manifest: dict[str, Any]

    @property
    def run_id(self) -> str:
        return str(self.manifest["run_id"])

    @property
    def results_path(self) -> Path:
        return self.dir / RESULTS

    def save(self) -> None:
        tmp = self.dir / (MANIFEST + ".tmp")
        tmp.write_text(json.dumps(self.manifest, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, self.dir / MANIFEST)

    def finish(self, status: str, reason: str | None = None) -> None:
        assert status in STATUSES, status
        self.manifest.update(status=status, ended_at=now_iso(), stop_reason=reason)
        self.save()


def create_run(base: Path, *, system: str, variant: str | None, config: dict[str, Any],
               server: dict[str, Any], argv: list[str]) -> Run:
    """A new run folder (never an existing one) with its manifest, status ``running``."""
    base.mkdir(parents=True, exist_ok=True)
    while True:
        run_id = new_run_id()
        folder = base / run_id
        try:
            folder.mkdir()
            break
        except FileExistsError:
            continue
    run = Run(folder, {
        "run_id": run_id, "system": system, "variant": variant, "status": "running",
        "started_at": now_iso(), "ended_at": None, "stop_reason": None,
        "host": socket.gethostname(), "pid": os.getpid(), "argv": list(argv),
        "arbiter_rule": RULE, "server": server,
        "ml_mode": (server.get("stable") or {}).get("ml_mode"),
        "config": config, "config_hash": config_hash(config),
    })
    run.save()
    return run


@contextmanager
def recording(run: Run) -> Iterator[Run]:
    """Write the run's status on every exit: ``complete``; ``stopped`` (an ``ArbiterStop``,
    with its reason); ``interrupted`` (Ctrl-C, a cancel); ``crashed`` (anything else)."""
    try:
        yield run
    except ArbiterStop as stop:
        run.finish("stopped", str(stop))
        raise
    except (KeyboardInterrupt, asyncio.CancelledError, SystemExit) as exc:
        run.finish("interrupted", type(exc).__name__)
        raise
    except BaseException as exc:
        run.finish("crashed", f"{type(exc).__name__}: {exc}"[:500])
        raise
    run.finish("complete")

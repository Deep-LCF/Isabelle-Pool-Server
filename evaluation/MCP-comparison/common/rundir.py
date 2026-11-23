"""One folder per run, with a manifest (owner, 2026-11-21, decision 9: the reviewer's 9e;
re-audit EVAL2-3, EVAL2-5).

Each run of a runner writes into ``runs/<system>[/<variant>]/<run_id>/``:

- ``manifest.json``: the run id, its status (``running``, ``complete``, ``stopped``,
  ``interrupted``, ``crashed``), start and end, the stop's reason, the arbiter server's facts
  (``GET /``, with its ``ml_mode``), the arbiter's rule, and the config with its hash;
- ``results.jsonl``: one row per attempt, each with the run id, the time it was written and
  the arbiter's rule;
- the attempts' final ``.thy`` files and ``logs/`` (and the LSP runner's ``work/``);
- ``pending.jsonl``: an attempt a stop left unscored, its final file kept (``--resume <run_id>``
  scores it, then runs only the attempts not yet run; ``reopen_run``).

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

from .arbiter import RULE, ArbiterStop, PoolAsyncClient, PreflightRefused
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


def _sha256(text: str | None) -> str | None:
    return None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def launch_sha256(launch: Any) -> str | None:
    """The hash of an MCP server's launch config (command and env); the env can hold expanded
    secrets, so only the hash is kept (re-audit EVAL3-6)."""
    if launch is None:
        return None
    body = {"command": list(getattr(launch, "command", []) or []),
            "env": dict(getattr(launch, "env", {}) or {})}
    return _sha256(json.dumps(body, sort_keys=True))


def config_facts(cfg: Any, *, system: str, variant: str | None, prompt: str | None,
                 problems: list[Any], repeats: int, prompt_text: str | None = None,
                 mcp_launch: Any = None) -> dict[str, Any]:
    """What makes two runs comparable: the model, the budgets, the prompt (its name, and the
    hash of a variant's text from the config: ``prompt_text``), the MCP server's launch config
    (``mcp_launch``, else ``cfg.mcp_servers[system]``; hashed, never stored), the problems
    (their names and text), the repeats, the arbiter. ``config_hash`` hashes it."""
    model = cfg.model
    if mcp_launch is None:
        mcp_launch = (getattr(cfg, "mcp_servers", None) or {}).get(system)
    return {
        "system": system,
        "variant": variant,
        "prompt": prompt,
        "prompt_text_sha256": _sha256(prompt_text),
        "mcp_launch_sha256": launch_sha256(mcp_launch),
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


def _alive_elsewhere(manifest: dict[str, Any]) -> bool:
    """The run's manifest says ``running`` and its process still lives on this host."""
    pid = manifest.get("pid")
    if manifest.get("status") != "running" or manifest.get("host") != socket.gethostname():
        return False
    if not isinstance(pid, int) or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def changes(manifest: dict[str, Any], *, config: dict[str, Any],
            server: dict[str, Any]) -> list[str]:
    """What differs between a run's manifest and now: the arbiter server's URL and stable facts
    (service, version, ``ml_mode``), and the config's hash."""
    out = []
    then = manifest.get("server") or {}
    if then.get("url") != server.get("url"):
        out.append(f"arbiter URL {then.get('url')!r} -> {server.get('url')!r}")
    for key in STABLE_FACTS:
        a, b = (then.get("stable") or {}).get(key), (server.get("stable") or {}).get(key)
        if a != b:
            out.append(f"server {key} {a!r} -> {b!r}")
    if manifest.get("config_hash") != config_hash(config):
        before = manifest.get("config") if isinstance(manifest.get("config"), dict) else {}
        keys = sorted(k for k in {*before, *config} if before.get(k) != config.get(k))
        what = ", ".join(keys) if before else ("model, budgets, prompt, its text, the MCP "
                                               "launch, problems, repeats or arbiter budget")
        older = (" (the run's manifest predates the hash of the prompt text and the MCP launch "
                 "config, re-audit EVAL3-6)" if before and "mcp_launch_sha256" not in before
                 else "")
        out.append(f"the config ({what}){older}")
    return out


def reopen_run(base: Path, run_id: str, *, config: dict[str, Any], server: dict[str, Any],
               allow_changed: bool, argv: list[str]) -> Run:
    """An earlier run's folder, to resume (decision 9). Refused (``PreflightRefused``) when no
    such run exists, when its process still runs, or when the server's facts or the config
    differ from the manifest's and ``allow_changed`` is not given. The manifest records each
    resume with what changed."""
    folder = Path(base) / run_id
    manifest = read_manifest(folder)
    if manifest is None or manifest.get("status") == "unreadable":
        raise PreflightRefused(f"resume: no readable run {run_id!r} under {base}")
    if _alive_elsewhere(manifest):
        raise PreflightRefused(f"resume: run {run_id} is still running (pid {manifest['pid']} "
                               f"on this host)")
    changed = changes(manifest, config=config, server=server)
    if changed and not allow_changed:
        raise PreflightRefused(
            f"resume: run {run_id} was made under other conditions ({'; '.join(changed)}); its "
            f"rows and the new ones would not compare. Start a new run, or pass --allow-changed "
            f"to resume anyway (the manifest records the change).")
    manifest.setdefault("resumes", []).append({
        "at": now_iso(), "argv": list(argv), "host": socket.gethostname(), "pid": os.getpid(),
        "previous_status": manifest.get("status"), "server": server.get("stable"),
        "config_hash": config_hash(config), "changed": changed, "allowed_changed": bool(changed),
    })
    manifest.update(status="running", ended_at=None, stop_reason=None,
                    host=socket.gethostname(), pid=os.getpid())
    run = Run(folder, manifest)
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

# deploy/

Everything that installs, builds, ships or runs the server. Step-by-step
versions of what the scripts do are in [docs/INSTALL_MANUAL.md](../docs/INSTALL_MANUAL.md).

| File | What it is |
|---|---|
| `setup.sh` | Docker path in one command: `.env`, image build, start, health wait; `--verify` proves `lemma True by simp` through the API; `--install-docker`, `--build-heaps "..."`, `--no-build`, `--isabelle-version <V>` |
| `native_setup.sh` | Native Linux path: `--system` installs apt packages and Isabelle, then `.venv`, the Isabelle component, the Scala backend, the ML heap cap, `.env`; `--systemd` installs the service; `--verify` as above |
| `Dockerfile` | One image for every Isabelle version (`ISABELLE_VERSION` build arg); `Dockerfile.export` + `export_turnkey.sh` ship a ready-made image with heaps |
| `isabelle-pool-server.service` | systemd unit template filled by `native_setup.sh --systemd` |
| `lib.sh` | Shared helpers (status lines, logged runs, health wait, smoke test) |
| `monitoring/` | Prometheus, Grafana and cAdvisor configuration used by `docker-compose.yml` |
| `apt_packages.txt`, `isabelle_mirrors.txt` | Package list and Isabelle download mirrors |
| `env_example.py` | Writes `../.env.example` from the settings models' field descriptions (`python -m deploy.env_example`; `--check` says whether the file is current) |

## Sizing

Budget about 30 GB of disk (Isabelle plus heaps) and 16 GB or more of RAM. Each
Isabelle session is 1.5 to 4 GB resident; `ISABELLE_POOL_SIZE` times about 4 GB
plus one `isabelle build` must fit. Heaps are version-locked: never share a
user-data directory or volume between two Isabelle versions.

## Operating

- **Tune `.env`**: `ISABELLE_POOL_SIZE`, `ISABELLE_INITIAL_SESSIONS`,
  `ISABELLE_MEMORY_PRESSURE_THRESHOLD`, `ISABELLE_ML_MAXHEAP_MB`,
  `ISABELLE_ADMIN_TOKEN` (every setting, with its default: `.env.example`); apply with
  `docker compose up -d --force-recreate isabelle-pool-server`. A value a setting does
  not accept stops the start with an error that names it (`docker compose logs`).
- **Logs**: `docker compose logs -f isabelle-pool-server` (also `logs/server.log`);
  natively `logs/server.stdout.log` and `logs/gateway-jvm.log`.
- **Upgrade**: `git pull && ./deploy/setup.sh` (Docker) or re-run
  `native_setup.sh` after a pull or an Isabelle upgrade. A Scala/ML change needs
  `isabelle scala_build` and a server restart; new sessions pick up the ML files
  (`server/repl/src/ml/`) at their start.
- **New Isabelle**: `./deploy/setup.sh --isabelle-version <V>`; rebuild heaps
  with `--build-heaps`.
- **Share an image**: `./deploy/export_turnkey.sh --save`
  ([manual A6](../docs/INSTALL_MANUAL.md#a6-turnkey-image-no-build-heaps-included)).
- **Network**: the server listens on `127.0.0.1:8000` with no authentication (Docker
  publishes it on the host's `127.0.0.1`). Reach it from elsewhere by a tunnel
  (`ssh -N -L 8000:localhost:8000 user@server`); a wider bind (`ISABELLE_SERVER_HOST`) needs a
  firewall (`sudo ufw allow from <your-ip> to any port 8000`). The admin console at `/admin`
  needs `ISABELLE_ADMIN_TOKEN` for destructive actions but is itself public. More: "Security"
  below.

## Image and deployment notes

- The image is large because it bundles Isabelle (which bundles its own JDK). Keep it lean: no heavy
  ML frameworks in the runtime deps of `pyproject.toml` unless required (the image installs only
  those plus the `mcp` extra).
- The Dockerfile builds from `python:3.12-slim` pinned by its digest (the comment says how to update
  it), installs the Python packages from `pylock.toml`, and downloads the Isabelle tarball for the
  build architecture (x86-64 or ARM), falling back across mirrors and abandoning any mirror under 1
  MB/s; the tarball must have the SHA-256 Isabelle publishes (`deploy/isabelle_checksums.txt`), else
  the build stops. Do not pin `platform: linux/amd64` in compose.
- The container entrypoint **starts the server** (`exec python -m server.app.main`) after
  re-registering components and writing the ML heap cap; `docker compose logs -f
  isabelle-pool-server` is the live log.
- `mem_limit: 14g` must stay below the Docker VM's own memory or the cgroup gate goes blind; on
  smaller machines lower it **and** `ISABELLE_POOL_SIZE`.
- Logs rotate by size (`ISABELLE_SERVER_MAX_LOG_SIZE_BYTES`, default 10 MB, 5 backups) in
  `logs/server.log`.
- **JVM observability (Bug 11):** `ISABELLE_SCALA_JAVA_OPTIONS` in `.env` is **dead config** —
  nothing in the Isabelle toolchain consumes it, and neither `JAVA_TOOL_OPTIONS` (filtered) nor
  env-set `ISABELLE_TOOL_JAVA_OPTIONS` (clobbered by settings evaluation) reaches the JVM. The only
  reliable channel for JVM/ML options is the Isabelle user settings file
  (`$ISABELLE_HOME_USER/etc/settings`), which the entrypoint manages: it writes the `ML_OPTIONS`
  heap cap and an `-Xlog:gc*` line producing per-PID rotated GC logs at
  `logs/isabelle-jvm-gc-<pid>.log`; JVM stdout/stderr land in `logs/gateway-jvm.log`. The gateway
  JVM runs ZGC with `-Xmx4g` (launcher defaults).
- **ML heap cap:** the entrypoint writes `ML_OPTIONS="--minheap 500 --enablegcsharing --maxheap
  $ISABELLE_ML_MAXHEAP_MB"` (default 9216) into `/root/.isabelle/etc/settings`, so every poly
  process (sessions and `isabelle build` children) fails cleanly instead of OOM-killing the cgroup.
  It must live in the user settings file (the polyml component's `etc/settings` forces
  `ML_OPTIONS=""`), and it is a full replacement of the platform default, so the defaults are
  restated. Builds pick it up immediately; running gateway JVMs only after a restart.
- **Turnkey image:** `./deploy/export_turnkey.sh [tag] [--save]` builds it from the running
  container (docs/INSTALL_MANUAL.md A6); `archive/rc0-image/` holds the RC0-era recipe and runbook.

## Monitoring

The server exposes Prometheus metrics and k8s-style health probes (no extra flags):

- `GET /metrics` — Prometheus metrics. HTTP request count/latency histograms (per route template,
  via `prometheus-fastapi-instrumentator`) plus domain metrics defined in
  `server/app/core/metrics.py`: `isabelle_pool_server_sessions_created_total`,
  `isabelle_pool_server_sessions_evicted_total{reason}`,
  `isabelle_pool_server_pool_exhausted_total{reason}`,
  `isabelle_pool_server_gateway_restarts_total`,
  `isabelle_pool_server_sledgehammer_{total{result},seconds,inflight}`, and current-state gauges
  `isabelle_pool_server_sessions_{active,busy,leased}`,
  `isabelle_pool_server_memory_{used,limit}_bytes`, `isabelle_pool_server_memory_pressure_pct`,
  `isabelle_pool_server_gateway_up` (from `SessionManager.get_lru_info()`).
- `GET /api/v1/memory` — memory facts for clients: `state` (ok/warning/critical), the snapshot
  (`used_mb`, `limit_mb`, `available_mb`, `pressure_pct`, `source`), `builds_in_flight`,
  `evictable`/`leased` session rows (capped, by RSS) and every session's expiry (`idle_expires_at`,
  `lease_expires_at`, `expires_in_s`) and attributed memory (`rss_mb` of its ML process + children,
  read by the pid asked once at the prover's start; `heap_mb` = Poly/ML `size_heap` from Isabelle's
  statistics stream, from the session's start), plus `background_since` (a kept document run,
  SRV-23); also `admission` (`sessions.<field>.{admit, reason}` and `build.{admit, reason}`: whether
  a new session or a build would be admitted on this reading, `reason` `pool_full`, `host_floor` or
  `memory`; facts only, a create decides on its own fresh reading and runs the relief first) and
  `safety_net` (the recent relief closes, out-of-store lines and `oom_score_adj` changes, and its
  `oom_score_adj` table). Never lease ids, never advice: the MCP words the advice. Every response
  also carries the `X-Memory-State` header (cached tier, no I/O), every 503 body carries `error`
  (`memory_pressure` with the same facts, `pool_full`, `gateway_unavailable`; the first two say
  `retry: unknown` with no wait, `gateway_unavailable` carries `Retry-After`), and
  step/chunk/document results carry `error_kind` (`prover_died` | `probe_failed` (a post-report
  probe failed: verify_chunk rolled the chunk back, a document report has `proof_open: null`) |
  `session_poisoned` (the rollback failed too; the session was discarded) | null). Leased sessions
  are never evicted (owner decision), with one exception (decision B-22, 2026-11-14): a gateway that
  runs out of memory is replaced (`ISABELLE_GATEWAY_FATAL_ON_OOM`, default on), and every session on
  it ends, leased ones included. A second exception (B-23, 2026-11-15): a run kept by an incremental
  `PUT …/document` that outlives `ISABELLE_KEEP_MAX_S` is stopped by a reset of that session's
  document, leased or not (the session stays; the next load says why it starts fresh). Two discards
  apply to leased sessions too, as no eviction does (IR-58): a session whose prover died
  (`prover_died`; the sweep also judges one whose fill step is parked for a slot, IR-43) and one
  whose state is unknown (`session_poisoned`: a Py4J network error, a failed rollback or reset, and
  in the strict mode a wait that expired while the backend ran, IR-48).

A memory error, decided by the prover's own records only, and what each answer then carries:
[docs/MEMORY.md](../docs/MEMORY.md) §7, and §8 for a prover found dead.

- `GET /healthz` — liveness (always 200 if the process serves).
- `GET /readyz` — readiness: 200 when the gateway is alive, else 503.
- `GET /` — human-readable health summary (sessions, memory, `gateway_alive`).

Bring up the monitoring stack (compose services `prometheus`, `grafana`, `cadvisor`) — start the
server first, then:
```bash
docker compose up -d prometheus grafana cadvisor
# Grafana   http://localhost:3000  (admin/admin) — "Isabelle Pool Server" dashboard
# Prometheus http://localhost:9090/targets       — isabelle-pool-server + cadvisor should be UP
# raw        http://localhost:8000/metrics
```
Config lives under `deploy/monitoring/` (prometheus.yml, Grafana datasource + dashboard
provisioning). `docker-compose.yml` mounts the checkout read-only (writable binds for `logs/`,
`server/repl/lib/` and `server/repl/thys/`; SRV-32) and also sets `mem_limit: 14g` on
`isabelle-pool-server` so the memory admission gate has a real cgroup ceiling and cAdvisor can
report OOM events.

## Security

- **No authentication/authorisation** is implemented. Do not expose the server directly to untrusted
  networks; run it behind a firewall / SSH tunnel or a reverse proxy.
- **Leases are the only ownership proof** on mutation paths — and they are never published: the
  public pool listing (`GET /api/v1/sessions`) carries no `lease_id` fields (Bug 10). The full
  listing lives behind `GET /api/v1/admin/sessions`, gated by `X-Admin-Token` against
  `ISABELLE_ADMIN_TOKEN` (empty = disabled; this is the server's only credential, opt-in). Every
  DELETE is audit-logged and counted (`isabelle_pool_server_sessions_force_closed_total`).
- **CORS** admits only the origins in `ISABELLE_CORS_ORIGINS`, none by default (SRV-32); the TCP
  bind defaults to `127.0.0.1`, and `ISABELLE_SERVER_UDS` serves the API on a Unix socket whose
  directory admits only its group instead (`docs/INSTALL_MANUAL.md` B9).
- **Code execution in client text (Bug 12).** Every endpoint that hands client Isar to the prover —
  `POST .../commands`, `.../verify_chunk`, `PUT .../document`, the lease-free `POST
  /api/v1/sessions/bigstep`, `POST .../fill_sorries` (its `text` was unguarded until 2026-10-27),
  and heap-pool project sources — runs `server/app/strict/input_guards.reject_code_execution`, which
  in the strict mode (`ISABELLE_ALLOW_ML_COMMANDS=false`; permissive is the default) rejects `ML*`,
  `SML_*`, `setup`/`*_setup`, `declaration`, `oracle`, translation hooks, `*_file`,
  `compile_generated_files` with HTTP 422 (comments and string/cartouche bodies are ignored first,
  so prose mentioning ML passes). The denylist is shared with `diagnostic_guard.py` (which
  additionally allowlists the leading keyword for `/diagnostic`). Policy switch:
  `ISABELLE_ALLOW_ML_COMMANDS` (default true, permissive, since 2026-11-16, owner MD0) — with it
  true **any client can execute arbitrary code in the container**; the MCP tools go through the same
  endpoints, so the guard covers them too. Theory and import names quoted into generated headers are
  validated (`validate_import_names`, Bug 23) so a name containing `"` cannot inject commands.
- **Heap pool inputs (Bug 13).** `task_group`, `session_name`, image `session`/`platform` must match
  `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`; `project` must resolve under
  `ISABELLE_HEAP_POOL_ALLOWED_ROOTS` (default `/app:/root/.isabelle`); manifest and image paths are
  containment-checked before write/delete; project theories are scanned for code-executing commands
  before `isabelle build`. The destructive heap endpoints require `X-Admin-Token`; `POST
  /api/v1/heaps/build` stays open (owner decision) but is path-restricted.
- **The admin console (tracker SEC-1, fixed 2026-11-16, Bug 51):** `GET /admin` no longer carries
  `ISABELLE_ADMIN_TOKEN`; the console asks for the token and keeps it in the tab's sessionStorage.
  The page itself is unauthenticated, so keep the port on the trusted network; a real admin login is
  future work.
- **Sledgehammer and big-step builds** can spawn external ATP provers and consume large amounts of
  memory/CPU. The sledgehammer slots and the cgroup memory gate limit abuse (a big-step or heap build starts
  only on a fresh memory reading that admits it, and the per-process `ML_OPTIONS --maxheap` cap
  bounds each build), but resource exhaustion is still possible from trusted clients.
- **MCP servers** run with the privileges of the user invoking them and have access to the
  underlying Isabelle session. Treat MCP connections as trusted; the streamable-HTTP transports bind
  127.0.0.1 by default.
- `.env` is not tracked; `.env.example` is. A checkout from before the evaluation moved may still
  hold `evaluation/MCP-comparison/{deepseek_api,iq_token}.txt` (eval credentials; `evaluation/` is
  ignored) — never commit them or reuse them as real credentials.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `/readyz` stays 503 for minutes | Gateway JVM still starting (1 to 2 min is normal) or it died: check `logs/gateway-jvm.log`; natively also `isabelle components -l` and re-run `server/repl/Admin/init` |
| Container up, API not responding | The entrypoint starts the server automatically; the gateway JVM takes 1-2 min. Check `docker compose logs -f isabelle-pool-server` and `curl localhost:8000/readyz` (503 until the gateway is up). If you overrode `command:` to `bash`, start it yourself: `python -m server.app.main` |
| Server starts but commands fail immediately | Inside the container: verify `which isabelle` and `python --version`; run `./server/repl/Admin/init` to ensure the Isabelle components are initialized; run `isabelle scala_build` to rebuild the Scala backend (compile errors show there) |
| `Not found: py4j` on start (Docker) | Stale `isabelle_user_data` volume: `docker compose exec isabelle-pool-server ./server/repl/Admin/init` (ISSUES_ARCHIVE.md Bug 7) |
| `Fontconfig head is null` in the JVM log (native) | Install `fontconfig fonts-dejavu-core` (`native_setup.sh --system` does) |
| `Unknown JAVA_HOME` from `isabelle` (native) | A global `JAVA_HOME` is exported; Isabelle resolves its own JDK; unset it in the server's environment |
| HTTP 503 `memory_pressure` | The admission gate is protecting the host: lower `ISABELLE_POOL_SIZE`, raise `mem_limit`, or wait for idle sessions to be evicted |
| First `acquire` takes many minutes | A heap for a heavy import set is being built: prebuild it (`setup.sh --build-heaps` / `isabelle build -b`) |
| `verify_chunk` returns `success=false, timed_out=true` | The budget expired; `stuck_line` names the looping command; it was rolled back. Retry with a larger `timeout` or a different proof |
| HTTP 504 `BackendTimeout` on `sledgehammer` | The run outlived its budget (ATP timeout plus a grace of half the timeout, 30 s at least): the goal is too hard as stated; split it rather than raising `timeout_s` |
| A stray `poly` process after a bigstep build timed out | At its deadline the server kills the build's whole process group and every process carrying the build's marker, its Poly/ML process included, then reaps it. A `poly` that survives means the server itself stopped mid-build: kill it by hand (`pgrep -a poly`) |
| `success=True` but the agent is not done | Working as intended: check `proof_open` / `used_sorry` |
| MCP subprocess dies at once, `enter_theory` hangs | See [mcp_servers/README.md](../mcp_servers/README.md), "Smoke test" |

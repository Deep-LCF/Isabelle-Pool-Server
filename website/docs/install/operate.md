---
title: Operate and monitor
sources:
  - deploy/README.md
  - docs/INSTALL_MANUAL.md
  - docs/MEMORY.md
  - server/repl/Admin/ensure_settings.sh
  - docker-compose.yml
---

# Operate and monitor

Running a server once it is installed: the deployment files, the daily tasks, monitoring, security
and troubleshooting. [Full text on GitHub](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/deploy/README.md).

## The deployment files

| File | What it is |
|---|---|
| `setup.sh` | the Docker path in one command; `--verify` proves `lemma True by simp` through the API |
| `native_setup.sh` | the native Linux path; `--system` installs packages and Isabelle, `--systemd` the service |
| `Dockerfile` | one image per Isabelle version (`ISABELLE_VERSION`: `Isabelle2026` or its release candidates; `Isabelle2025-2` and earlier do not build); `Dockerfile.export` and `export_turnkey.sh` ship one with heaps |
| `isabelle-pool-server.service` | the systemd unit template |
| `monitoring/` | Prometheus, Grafana and cAdvisor configuration |
| `env_example.py` | writes `.env.example` from the settings models |

## Daily tasks

| Task | How |
|---|---|
| Tune | edit `.env` (`ISABELLE_POOL_SIZE`, `ISABELLE_MEMORY_PRESSURE_THRESHOLD`, …), then `docker compose up -d --force-recreate isabelle-pool-server`; the ML heap cap is the exception ([below](#the-ml-heap-cap)) |
| Read the logs | `docker compose logs -f isabelle-pool-server`, also `logs/server.log`; the JVM's in `logs/gateway-jvm.log` |
| Upgrade | Docker: `git pull && ./deploy/setup.sh`; natively: `native_setup.sh` again, which restarts the server only with `--systemd` (else restart it yourself) |
| New Isabelle (Docker) | `./deploy/setup.sh --isabelle-version <V>`, then rebuild heaps with `--build-heaps` |
| Share an image | `./deploy/export_turnkey.sh --save` |
| Reach it from elsewhere | a tunnel: `ssh -N -L 8000:localhost:8000 user@server` |

## The ML heap cap

| Fact | What it means |
|---|---|
| `ensure_settings.sh` writes the cap once: `ML_OPTIONS="--minheap 500 --enablegcsharing --maxheap $ISABELLE_ML_MAXHEAP_MB"` into the Isabelle user settings (`$(isabelle getenv -b ISABELLE_HOME_USER)/etc/settings`) | at every start it leaves an existing `--maxheap` line as it is |
| that file is in the `isabelle_user_data` volume (`/root/.isabelle`), natively in the account's own Isabelle user home | it survives a container recreate: a new `ISABELLE_ML_MAXHEAP_MB` alone does not reach Poly/ML |
| the server's start-up check reads `ISABELLE_ML_MAXHEAP_MB` | keep it equal to the line's `--maxheap` |

To change the cap in Docker: remove the line, set `ISABELLE_ML_MAXHEAP_MB` in `.env` to the new cap,
and recreate the container; its start writes the new line.

```bash
docker compose exec isabelle-pool-server bash -c 'sed -i "/--maxheap/d" "$(isabelle getenv -b ISABELLE_HOME_USER)/etc/settings"'
docker compose up -d --force-recreate isabelle-pool-server
```

Natively, remove the same line, set the new value in `.env`, then run `set -a; source .env; set +a`
and `./server/repl/Admin/ensure_settings.sh`, and restart the server. Editing the number in the line
by hand works too, with `ISABELLE_ML_MAXHEAP_MB` set to match, and a restart.

## Monitoring

| Endpoint | What it gives |
|---|---|
| `GET /healthz` | liveness: always 200 while the process serves |
| `GET /readyz` | readiness: 200 when the gateway is alive, else 503 |
| `GET /` | a health summary: sessions, memory, `gateway_alive` |
| `GET /metrics` | Prometheus metrics: request counts and latency, sessions, evictions, memory, Sledgehammer |
| `GET /api/v1/memory` | the memory facts for clients ([Memory](../memory.md)) |

```bash
docker compose up -d prometheus grafana cadvisor
```

Grafana then answers on port 3000 with the "Isabelle Pool Server" dashboard (its login is
`admin/admin`: change it), Prometheus on 9090, cAdvisor on 8080.

## Security

| Fact | What to do |
|---|---|
| no authentication | trusted clients on a trusted network only, in both modes: keep the server behind a firewall, an SSH tunnel or a reverse proxy |
| leases are the only ownership proof, never published | the full listing is behind `X-Admin-Token` (`ISABELLE_ADMIN_TOKEN`) |
| the TCP bind defaults to `127.0.0.1`; in Docker, compose sets it (`ISABELLE_SERVER_HOST=0.0.0.0` inside, published on the host's `127.0.0.1:8000:8000` by `ports:`), not `.env`; CORS admits no origin by default | `127.0.0.1` still admits every local account and, by DNS rebinding, a local browser's pages: on a shared host serve the API on `ISABELLE_SERVER_UDS` with a group (install B9), or firewall the port (in Docker, the one `ports:` publishes); widen `ISABELLE_SERVER_HOST` and `ISABELLE_CORS_ORIGINS` on purpose only |
| in the permissive mode (`ISABELLE_ALLOW_ML_COMMANDS` true, the default) any client can run code in the container | give it trusted clients only; the strict mode is no remedy: it is a best-effort verdict filter with known holes, not a security boundary |
| Sledgehammer and builds can use much memory and CPU | the slots, the memory gate and `--maxheap` limit them, but resource exhaustion is still possible; `--maxheap` does not cover Sledgehammer's solvers |
| the MCP servers run with their user's rights | treat MCP connections as trusted |

## Troubleshooting

| Symptom | First step |
|---|---|
| `/readyz` stays 503 for minutes | the gateway JVM is starting or died: read `logs/gateway-jvm.log` |
| `Not found: py4j` on start | `docker compose exec isabelle-pool-server ./server/repl/Admin/init` |
| `Fontconfig head is null` | install `fontconfig fonts-dejavu-core` |
| `Unknown JAVA_HOME` | unset the global `JAVA_HOME` in the server's environment |
| HTTP 503 `memory_pressure` | read its `memory_scope`: `prover_cap`, change or split the text; `container`, it may work once memory frees (read `GET /api/v1/memory` first). A create is refused only after the relief closed the idle unleased sessions it could; for lasting pressure lower `ISABELLE_POOL_SIZE` or raise `mem_limit` |
| `verify_chunk` times out | `stuck_line` names the command; retry with a larger `timeout` or another proof |

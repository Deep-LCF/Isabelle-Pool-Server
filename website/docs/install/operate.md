---
title: Operate and monitor
sources:
  - deploy/README.md
---

# Operate and monitor

Running a server once it is installed: the deployment files, the daily tasks, monitoring, security
and troubleshooting. [Full text on GitHub](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/deploy/README.md).

## The deployment files

| File | What it is |
|---|---|
| `setup.sh` | the Docker path in one command; `--verify` proves `lemma True by simp` through the API |
| `native_setup.sh` | the native Linux path; `--system` installs packages and Isabelle, `--systemd` the service |
| `Dockerfile` | one image for every Isabelle version (`ISABELLE_VERSION`); `Dockerfile.export` and `export_turnkey.sh` ship one with heaps |
| `isabelle-pool-server.service` | the systemd unit template |
| `monitoring/` | Prometheus, Grafana and cAdvisor configuration |
| `env_example.py` | writes `.env.example` from the settings models |

## Daily tasks

| Task | How |
|---|---|
| Tune | edit `.env` (`ISABELLE_POOL_SIZE`, `ISABELLE_MEMORY_PRESSURE_THRESHOLD`, `ISABELLE_ML_MAXHEAP_MB`, …), then `docker compose up -d --force-recreate isabelle-pool-server` |
| Read the logs | `docker compose logs -f isabelle-pool-server`, also `logs/server.log`; the JVM's in `logs/gateway-jvm.log` |
| Upgrade | `git pull && ./deploy/setup.sh`, or run `native_setup.sh` again |
| New Isabelle | `./deploy/setup.sh --isabelle-version <V>`, then rebuild heaps with `--build-heaps` |
| Share an image | `./deploy/export_turnkey.sh --save` |
| Reach it from elsewhere | a tunnel: `ssh -N -L 8000:localhost:8000 user@server` |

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

Grafana then answers on port 3000 with the "Isabelle Pool Server" dashboard, Prometheus on 9090.

## Security

| Fact | What to do |
|---|---|
| no authentication | keep the server behind a firewall, an SSH tunnel or a reverse proxy |
| leases are the only ownership proof, never published | the full listing is behind `X-Admin-Token` (`ISABELLE_ADMIN_TOKEN`) |
| the TCP bind defaults to `127.0.0.1`; CORS admits no origin by default | widen them on purpose only (`ISABELLE_SERVER_HOST`, `ISABELLE_CORS_ORIGINS`) |
| in the permissive mode (`ISABELLE_ALLOW_ML_COMMANDS` true) any client can run code in the container | give it trusted clients only; the strict mode refuses ML |
| Sledgehammer and builds can use much memory and CPU | the slots, the memory gate and `--maxheap` bound them |
| the MCP servers run with their user's rights | treat MCP connections as trusted |

## Troubleshooting

| Symptom | First step |
|---|---|
| `/readyz` stays 503 for minutes | the gateway JVM is starting or died: read `logs/gateway-jvm.log` |
| `Not found: py4j` on start | `docker compose exec isabelle-pool-server ./server/repl/Admin/init` |
| `Fontconfig head is null` | install `fontconfig fonts-dejavu-core` |
| `Unknown JAVA_HOME` | unset the global `JAVA_HOME` in the server's environment |
| HTTP 503 `memory_pressure` | lower `ISABELLE_POOL_SIZE`, raise `mem_limit`, or wait for idle sessions to close |
| `verify_chunk` times out | `stuck_line` names the command; retry with a larger `timeout` or another proof |

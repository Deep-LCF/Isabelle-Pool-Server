---
title: Install
sources:
  - docs/INSTALL_MANUAL.md
---

# Install

Two paths, each one command; the manual gives every step the scripts take.
[Full text on GitHub](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/INSTALL_MANUAL.md).

| Path | One command | Where it runs |
|---|---|---|
| [A. Docker](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/INSTALL_MANUAL.md#a-docker-path-deploysetupsh) | `deploy/setup.sh` | x86-64 and ARM64 Linux; Docker Desktop for development |
| [B. Native Linux](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/docs/INSTALL_MANUAL.md#b-native-linux-path-deploynative_setupsh) | `deploy/native_setup.sh` | Ubuntu 22.04/24.04 (22.04 needs a Python 3.11+: it ships 3.10, too old), a user with `sudo`, Isabelle at `/opt/isabelle` |

## Sizing

| What | Budget |
|---|---|
| Disk | about 30 GB (Isabelle and heaps) |
| Memory | 16 GB or more; each session is 1.5–4 GB resident, and `ISABELLE_POOL_SIZE × ~4 GB` plus one `isabelle build` must fit |
| Isabelle | `Isabelle2026` (its release candidates also build; `Isabelle2025-2` and earlier do not) |
| Heaps | version-locked: never share a user-data directory or volume between two Isabelle versions |

## A. Docker

| Step | What it does | The command, in short |
|---|---|---|
| A1 | install Docker (`--install-docker`) | `docker --version && docker compose version` |
| A2 | configure `.env` and an admin token | `cp .env.example .env` |
| A3 | build and start; the gateway JVM takes 1–2 min | `docker compose up -d isabelle-pool-server` |
| A4 | prebuild heavy heaps (`--build-heaps "..."`) | `docker compose exec isabelle-pool-server isabelle build -b HOL-Library` |
| A5 | operating notes: logs, the memory limit, the ML heap cap, upgrades | `docker compose logs -f isabelle-pool-server` |
| A6 | a turnkey image with the heaps baked in | `./deploy/export_turnkey.sh` |

```bash
cp .env.example .env
docker compose build isabelle-pool-server
docker compose up -d isabelle-pool-server
curl http://localhost:8000/healthz
```

## B. Native Linux

| Step | What it does | The command, in short |
|---|---|---|
| B1 | system packages (`--system`) | `deploy/apt_packages.txt` |
| B2 | Isabelle under `/opt/<version>`, `/opt/isabelle` a symlink (`--system`; with it, `--isabelle-version` picks the version) | `isabelle version` |
| B3 | the venv, the component, the Scala backend, the ML heap cap | `./server/repl/Admin/init`, `isabelle scala_build`, `./server/repl/Admin/ensure_settings.sh` |
| B4 | `.env` | `cp .env.example .env` |
| B5 | run in the foreground; nothing loads `.env` natively, so source it first | `set -a; source .env; set +a`, then `python -m server.app.main` |
| B6 | a systemd service (`--systemd`) | `sudo systemctl enable --now isabelle-pool-server` |
| B7 | prebuild heaps, with the server idle | `isabelle build -b HOL-Library` |
| B8 | operating notes: logs, upgrades, stuck processes | `journalctl -u isabelle-pool-server -f` |
| B9 | run as an account of its own, with the API on a Unix socket (written steps, not tested) | `ISABELLE_SERVER_UDS=/run/ips/ips.sock` |

## Settings to check first

| Setting | In the example | What it sets |
|---|---|---|
| `ISABELLE_POOL_SIZE` | 3 | the most sessions at once |
| `ISABELLE_INITIAL_SESSIONS` | 0 | sessions warmed at the start |
| `ISABELLE_MEMORY_PRESSURE_THRESHOLD` | 80.0 | refuse new sessions above this used percentage |
| `ISABELLE_ML_MAXHEAP_MB` | 9216 | each Poly/ML process's heap cap, written once into the Isabelle user settings ([to change it](operate.md#the-ml-heap-cap)) |
| `ISABELLE_ADMIN_TOKEN` | a fresh value | the admin console's and admin endpoints' credential |

A value a setting does not accept stops the start with an error that names it. `.env.example`
lists every setting with its description; its active lines are example values, not the defaults. A
change of `.env` needs the container recreated, except the ML heap cap, which stays as first written.

## Isabelle 2026 gotchas

| Do | Why |
|---|---|
| never export a system `JAVA_HOME` | Isabelle uses its own JDK, and a foreign one fails with `Unknown JAVA_HOME` |
| pin `HOME=/root` in container builds | else Isabelle may resolve an empty `ISABELLE_HOME_USER` |
| build heavy heaps in an idle container | the 14 GB cgroup cap is shared with the running sessions |
| install fontconfig and one font family | the JVM needs them even headless |

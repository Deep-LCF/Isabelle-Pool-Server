# MCP comparison harness

This directory compares Isabelle MCP servers on the same set of `.thy` problems:

1. **Isabelle Pool Server MCP** (`run_isabelle_pool_server.py`) — this repo (chunk-centric MCP)
2. **Isabelle Pool Server LSP MCP** (`run_isabelle_pool_server_lsp.py`) — this repo (file-sync LSP-like MCP)
3. **Isabelle-MCP** (`run_isabelle_mcp.py`) — `~/GitHub/Isabelle-MCP`
4. **AutoCorrode I/Q** (`run_autocorrode_iq.py`) — `~/GitHub/AutoCorrode`

The harness uses a **shared OpenAI-compatible chat client** (`common/model.py` — DeepSeek,
Kimi, or any compatible endpoint) and the same agent-loop structure for all three systems.
Only the MCP-specific tool dispatch differs.

---

## Directory layout

```
MCP-comparison/
├── README.md                    # this file
├── config.yaml                  # default configuration
├── config.local.yaml            # (optional, untracked) local overrides
├── common/                      # shared utilities
│   ├── config.py                # load config + env vars
│   ├── model.py                 # OpenAI-compatible chat client + no-tool-call policy
│   ├── mcp_client.py            # MCP stdio client (captures vendor instructions)
│   ├── problems.py              # parse .thy files
│   ├── metrics.py               # result schema, JSONL, timing, manifest reader
│   ├── arbiter.py               # neutral isabelle build checker
│   ├── attempt_end.py           # the end of an attempt: score, row, log (setup failed)
│   ├── rundir.py                # one folder per run, with its manifest
│   └── run_driver.py            # every runner's main loop over problems x repeats
├── problems/                    # benchmark .thy files (theorem … sorry)
├── run_isabelle_pool_server.py           # Isabelle Pool Server runner
├── run_isabelle_pool_server_lsp.py       # Isabelle Pool Server LSP-MCP runner (file-sync workflow)
├── run_isabelle_mcp.py          # Isabelle-MCP runner
├── run_autocorrode_iq.py        # AutoCorrode I/Q runner
├── analyze.py                   # print summary tables
└── runs/                        # one folder per run (below); untracked
```

### Runs: one folder per run

Each start of a runner is a **run** with its own folder (owner, 2026-11-21, decision 9):

```
runs/<system>[/<variant>]/<run_id>/     # run_id = UTC start time + 6 hex digits
├── manifest.json     # status, start/end, stop reason, the arbiter server's GET / facts,
│                     # ml_mode, the arbiter's rule, the config and its hash, argv
├── results.jsonl     # one row per attempt (each with run_id, recorded_at, arbiter_rule)
├── pending.jsonl     # an attempt a stop left unscored (its final file kept); --resume scores it
├── setup_failed.jsonl  # setup-failed rows that a --resume ran again (kept for the record)
├── <problem>_rep<N>.thy                # the attempts' final files
├── logs/<problem>_rep<N>.log           # the session transcripts
└── work/             # (LSP runner) the per-attempt work copies
```

The manifest's `status` is `running` while the run goes, then `complete`, `stopped` (the
arbiter stopped the run; `stop_reason` says why), `interrupted` (Ctrl-C) or `crashed`. A new
run never writes into an earlier run's folder, so no earlier final file can be scored for it.
The agents' own work folders stay where they were: `runs/autocorrode/work` (jEdit keeps its
buffers open there: never move or edit it behind I/Q's back) and `runs/isabelle_mcp/work`.

**Resume.** `--resume <run_id>` (every runner) continues a run in its own folder: it runs the
preflight again, scores the attempts a stop left unscored (`pending.jsonl`, each once), then
runs the attempts that have no row yet, and runs again the attempts recorded as setup failed
(owner, 2026-11-23, Q6 (i): such an attempt never reached the agent, so nothing is scored twice;
their rows leave `results.jsonl` for `setup_failed.jsonl`, kept for the record, and the
manifest's resume entry lists them as `rerun_setup_failed`). A scored row is never scored again
(a row with no verdict is a row too: resume does not run that attempt again). Resumes before
2026-11-23 left setup-failed attempts as they were. Resume is
refused (exit status 3) when the run does not exist, when its process still runs, or when the
arbiter server's URL or stable facts (`service`, `version`, `ml_mode`) or the config's hash
differ from the manifest's; `--allow-changed` resumes anyway, and the manifest's `resumes`
list records each resume with what changed. Run it with the same options as the first start
(`--thy-dir`, `--repeats`, `--select`, the prompt), since they are part of the config. The
config's hash covers the model, the budgets, the prompt's name, the hash of a variant's text
(`prompts.<variant>`), the hash of the system's MCP launch config (its command and env, the env
after `$VAR` expansion: only the hash is stored, never the env), the problems, the repeats and
the arbiter (re-audit EVAL3-6, 2026-11-23); a run started before that has no such hashes, so
its resume says so and needs `--allow-changed`.

```bash
python evaluation/MCP-comparison/run_isabelle_pool_server.py --thy-dir evaluation/MCP-comparison/problems --repeats 10 --resume 20261121T100000Z-a1b2c3
```

**The preflight.** Before a run's first attempt (and before its folder is made) the runner
checks the arbiter server once (`common/preflight.py`; decision 9). Each probe is sent once,
never again:

1. `GET /` must give an IPS answer with `ml_mode` (else: no server at `arbiter.gym_url`, a
   wrong path, another service, or a server older than the caller contract), and
   `GET /api/v1/memory` must carry `admission` (an IPS server older than the memory facts is a
   wrong setup; owner, 2026-11-23, Q6 (ii) (a)); the manifest keeps `preflight.memory`;
2. a known-bad theory (`lemma "False" by simp`) must score unsolved by `retry: change_input`,
   and a known-good one (`lemma "True" by simp`) solved. The probes carry the run's own
   `ARBITER_BUILD_TIMEOUT_S`, so a budget above the server's `ISABELLE_REQUEST_TIMEOUT_CAP` is
   refused here;
3. one probe per distinct problem header (its imports, with the arbiter's `field`) must build:
   this finds a parent session the server lacks and a problem that imports from two sessions
   (the arbiter sends one; such a problem would score unsolved in every system), and it builds
   a missing parent heap before any agent's clock runs.

Any other answer (a probe with no verdict included: the server busy or short of memory) and
the runner refuses to start: `REFUSED (nothing ran): <why>`, exit status 3, no run folder, no
model call. The probes' results go into the manifest (`preflight`). **The header probes ask the
build host** (the arbiter server, where the builds run), not the runner's OS (re-audit EVAL3-5,
2026-11-23): `GET /api/v1/heaps/available` lists its heap images and their platform
(`preflight.build_host`); it is read once, after the two contract probes and before any header
probe. The build host is *light* (the owner's Mac) when `ARBITER_LIGHT_HOST=1` says so (`=0`
says it is not; set it for a server in a Linux container on the Mac), else when its heaps are
built for macOS (`darwin`); only when the listing cannot be read, or lists no image, does the
runner's OS decide (`build_host.light_by` names the signal). **On a light build host each
problem whose heap is absent there is left out of the run** (owner, 2026-11-23, Q4; before any
header probe): its first arbiter call would build that heap inside an attempt's
`ARBITER_BUILD_TIMEOUT_S`, where a build that runs out of time scores the attempt unsolved. The
runner prints a line for it and the manifest records it under `preflight.left_out` (the problem,
its imports, the absent heaps, the reason; a resume records its own in its entry); the run goes
on with the rest, and `analyze.py` counts it apart (`left out`, with a list), never in pass@1. A
run with no problem left is refused (`REFUSED (nothing ran)`, exit status 3, no run folder).
To run such a problem, build the heap there first (on the owner's Mac only on the owner's word)
or point the arbiter at a build host that is not light. The HOL heap always counts as there,
whatever the listing says: the good contract probe built on it a moment before. A header that
needs a heavy session (HOL-Analysis) whose heap is there is not probed: the runner prints a line
and the manifest lists it under `preflight.skipped` with the reason; every other header is
probed. On any other build host every header is probed, and a probe builds the heaps it lacks
before any agent's clock runs (`missing_heaps` in its facts). Today's default problems
(`problems/`): `imo_2019_p1` imports `Complex_Main`; `numbertheory_x5neqy2p4` also imports
`HOL-Computational_Algebra`, whose heap the image does not build (`deploy/setup.sh
--build-heaps` names the heaps it builds), so on a light host without it that problem is left
out. Runs before 2026-11-23 decided by the runner's OS alone and did not check that a heap
existed; runs of the second fix round skipped the probe of a problem whose heap was absent on a
light host, so its first scoring built it; runs of the third fix round refused the whole run.

`analyze.py` reads every `results.jsonl` under `runs/` and shows **each run on its own row**
(the Variant column is the run's folder). It **refuses a run that is not complete** and names
it; `--include-incomplete` shows it too, marked with its status. A `results.jsonl` with no
manifest beside it (rows written before 2026-11-21, such as `runs/<system>/results.jsonl`)
is shown as `(legacy)`: no run identity, the arbiter's rule unknown (see the periods under
`arbiter_no_verdict` below); nothing is rewritten or moved.

---

## Prerequisites

### Python dependencies

From the repo root:

```bash
pip install -e ".[mcp,eval]" -e ./client   # mcp + httpx + openai + pyyaml (pyproject.toml extras)
```

### Environment variables

Model provider key (pick one matching `model.provider` / `model.api_key_env`):

```bash
export DEEPSEEK_API_KEY="your-deepseek-key"   # current default provider
# or: export KIMI_API_KEY="your-moonshot-key"
```

Optional, for I/Q:

```bash
export IQ_AUTH_TOKEN="eval-secret-token"      # or paste into evaluation/MCP-comparison/iq_token.txt
export IQ_MCP_ALLOWED_ROOTS="/abs/path/to/Isabelle-Pool-Server/evaluation/MCP-comparison/runs/autocorrode/work"
```

### Backends

| System | Required backend |
|---|---|
| Isabelle Pool Server | Isabelle Pool Server running on `http://localhost:8000` |
| Isabelle-MCP | A running Docker container built from `Isabelle-MCP/container/` (or a native patched Isabelle with `isabelle-mcp` on PATH) |
| AutoCorrode I/Q | Isabelle/jEdit running with the I/Q plugin listening on `127.0.0.1:8765` |

The **arbiter** (used by all three runners after every attempt) also needs the Isabelle Pool Server
server on `http://localhost:8000`.

---

## Configuration

Edit `evaluation/MCP-comparison/config.yaml`, or create `evaluation/MCP-comparison/config.local.yaml` to override
without touching versioned defaults (the local file is not tracked by git).

Current key knobs (see the files for the full set):

```yaml
model:
  provider: deepseek
  base_url: https://api.deepseek.com/v1
  api_key_env: DEEPSEEK_API_KEY
  model_id: deepseek-v4-pro
  temperature: 0.3
  max_tokens: 32768        # keep high: reasoning models burn hidden tokens first

budgets:
  max_rounds: 100
  problem_wall_cap_seconds: 2400    # 40 min per attempt
  tool_timeout_seconds: 300         # 5 min per MCP tool call
  repeats: 5

mcp_servers:
  isabelle_pool_server:
    command: [python, -m, mcp_servers.stepwise.app]
  isabelle_mcp:
    command: [docker, exec, -i, isabelle-eval, isabelle-mcp]   # container mode
  autocorrode_iq:
    command: [python, C:/Users/winst/GitHub/AutoCorrode/iq/iq_bridge.py]
    env:
      IQ_MCP_BRIDGE_PORT: "8765"
      PYTHONUTF8: "1"                   # MCP stdio is UTF-8; defeats locale (GBK) mojibake
```

---

## Prepare problems

Each problem is a single `.thy` file containing exactly one `theorem … sorry`:

```isabelle
theory Putnam_1988_B1
  imports Main
begin

theorem putnam_1988_b1:
  fixes ...
  shows "..."
  sorry

end
```

Place them in `evaluation/MCP-comparison/problems/` (or any directory passed with `--thy-dir`).

---

## Prompt variants

All runners accept `--prompt` (default differs per runner):

| variant | systems | content |
|---|---|---|
| `general` | all three | interface-level rules only: solver rule (+ fallback, escalation, timeout discipline), DONE criteria, unicode rule (file-based systems), no strategy coaching |
| `stepwise` | isabelle_pool_server | + layered incremental proving (REPL-style, small layers) |
| `segment` | isabelle_pool_server | + chunked segment submission with recovery examples (the most efficient Isabelle Pool Server playbook) |
| `guided` | autocorrode I/Q | general + AutoCorrode's vendor playbook (`iq_guidance.md`) |
| `guided` | isabelle_mcp | general + the server's own `instructions.py`, captured live from the MCP initialize handshake |

Use `general` × 3 for the bare-interface comparison; the guided/stepwise/segment variants
for the product-playbook comparison.

---

## Run the comparison

### 1. Isabelle Pool Server

Start the Isabelle Pool Server first:

```bash
python -m server.app.main
```

Then run:

```bash
python evaluation/MCP-comparison/run_isabelle_pool_server.py --thy-dir evaluation/MCP-comparison/problems --prompt segment --repeats 10
```

### 1b. Isabelle Pool Server LSP (file-sync workflow)

The LSP-like MCP (`mcp_servers/lsp/`) is READ-ONLY by design — it observes files.
So this runner differs in shape: the agent edits a per-attempt workdir copy of
the problem with LOCAL `read_file`/`write_file` tools (sandboxed to the workdir),
and the MCP sees each edit via its disk→session sync on the next query. Setup
per attempt is `isabelle_open(file_path)`; the verdict is the same neutral
arbiter on the final file state.

```bash
python -m server.app.main   # the LSP MCP talks to the same HTTP server
python evaluation/MCP-comparison/run_isabelle_pool_server_lsp.py --thy-dir evaluation/MCP-comparison/problems --repeats 10
```

#### Prompt variants (`--prompt-variant`)

```bash
# baseline (the built-in prompt, byte for byte — comparable with every earlier run)
python evaluation/MCP-comparison/run_isabelle_pool_server_lsp.py --thy-dir evaluation/MCP-comparison/problems --repeats 5
# the fill_sorries variant: the prompt tells the agent to leave `sorry`s and call isabelle_fill_sorries
python evaluation/MCP-comparison/run_isabelle_pool_server_lsp.py --thy-dir evaluation/MCP-comparison/problems --repeats 5 --prompt-variant fill_sorries
```

A variant is a named entry under `prompts:` in `config.yaml` (or `config.local.yaml`) that REPLACES
the user prompt body (`{file_path}` is substituted). Its results and logs go to
`runs/isabelle_pool_server_lsp/<variant>/` and every row carries `variant: <name>`, so
`analyze.py` reports it as a separate variant row next to the baseline. For a variant the runner
also caps the MCP's `ISABELLE_MCP_LSP_FILL_PATIENCE_S` at `tool_timeout_seconds − 60`, so
`isabelle_fill_sorries` returns `continuing: true` instead of the harness timing the call out.
Rerun recipe for the paper's fill_sorries comparison: start the server (`docker compose up -d`),
`export DEEPSEEK_API_KEY=…`, run the two commands above (same `--repeats`), then
`python evaluation/MCP-comparison/analyze.py`.

Results land in `runs/isabelle_pool_server_lsp/` (same results.jsonl schema;
`analyze.py` picks it up as a fourth system row).

### 2. Isabelle-MCP

#### Option A — native (patched Isabelle on host)

Ensure patched Isabelle and `isabelle-mcp` are on PATH, set
`mcp_servers.isabelle_mcp.command: [isabelle-mcp]`, then:

```bash
python evaluation/MCP-comparison/run_isabelle_mcp.py --thy-dir evaluation/MCP-comparison/problems
```

#### Option B — Docker container (recommended, host-safe)

Build and start the container from `~/GitHub/Isabelle-MCP/container/`. Build with the
heaps your problems need — the default `SESSIONS="HOL"` is not enough for problems that
import `HOL-*` sessions (e.g. `HOL-Computational_Algebra`); `isabelle_launch` fails fast
otherwise. A pre-downloaded tarball at `container/isabelle/Isabelle2025-2_linux.tar.gz`
is used automatically if present.

```bash
cd ~/GitHub/Isabelle-MCP/container
mkdir -p work
docker build -t isabelle-eval --build-arg SESSIONS="HOL HOL-Computational_Algebra" .
docker run -d --name isabelle-eval -v "$PWD/work:/work" isabelle-eval sleep infinity
```

On Windows, mount with an absolute path:

```bash
docker run -d --name isabelle-eval -v "C:/Users/winst/GitHub/Isabelle-MCP/container/work:/work" isabelle-eval sleep infinity
```

Smoke test (optional):

```bash
docker run --rm isabelle-eval bash -lc "my-better-isabelle status && isabelle-mcp --version"
```

Configure `config.local.yaml` for container mode (already set up on this machine):

```yaml
mcp_servers:
  isabelle_mcp:
    command: [docker, exec, -i, isabelle-eval, isabelle-mcp]

isabelle_mcp_container:
  container_name: isabelle-eval
  host_work_dir: C:/Users/winst/GitHub/Isabelle-MCP/container/work
  container_work_dir: /work
```

Run:

```bash
python evaluation/MCP-comparison/run_isabelle_mcp.py --thy-dir evaluation/MCP-comparison/problems --repeats 10
```

The harness writes `.thy` files to `host_work_dir` and translates paths to `/work/...`
for the in-container server. Per attempt it spawns a fresh `docker exec` MCP process and
calls `isabelle_terminate` at teardown.

### 3. AutoCorrode I/Q

Start jEdit with the I/Q plugin (it must be rebuilt after `iq/src` changes and jEdit
restarted), then:

```bash
export IQ_AUTH_TOKEN="eval-secret-token"     # or paste into iq_token.txt (re-read each attempt)
export IQ_MCP_ALLOWED_ROOTS="/abs/path/to/Isabelle-Pool-Server/evaluation/MCP-comparison/runs/autocorrode/work"
```

Run:

```bash
python evaluation/MCP-comparison/run_autocorrode_iq.py --thy-dir evaluation/MCP-comparison/problems --repeats 10
```

### Run a subset / override repeats

```bash
python evaluation/MCP-comparison/run_isabelle_pool_server.py --thy-dir evaluation/MCP-comparison/problems --select putnam_1988
python evaluation/MCP-comparison/run_isabelle_pool_server.py --thy-dir evaluation/MCP-comparison/problems --repeats 20
```

---

## Arbiter

Each runner calls the neutral arbiter automatically after every attempt (it runs
`isabelle build` on the final file via the Isabelle Pool Server's bigstep endpoint; the
first call for a heavy parent session can take minutes — `ARBITER_BUILD_TIMEOUT_S`,
default 900 s). You can also run it manually:

```bash
cd evaluation/MCP-comparison   # `common` is imported relative to the harness directory
python -m common.arbiter problems/Putnam_1988_B1.thy runs/isabelle_pool_server/<run_id>/Putnam_1988_B1_rep0.thy
```

The arbiter checks:
1. No `sorry`, `oops` or `\<proof>` (Isabelle's dummy proof) in the final file, outside
   `(* … *)` comments.
2. A `theorem` or `lemma` with exactly the target name, outside comments. The statement is
   not compared with the problem's (that comes with the checker, designed and frozen).
3. `isabelle build` succeeds on a throwaway session importing the problem's imports.

It records the verifying server's mode (`ml_mode`) with every score. On a permissive server a
final file with ML can forge its own verdict, and nothing checks whether it did (the gate
that tried was removed, owner 2026-11-19).

---

## Analyze results

```bash
python evaluation/MCP-comparison/analyze.py                        # complete runs (and legacy rows)
python evaluation/MCP-comparison/analyze.py --include-incomplete   # also stopped/running runs
```

Prints per-run summary tables (attempts, attempts with no verdict, pass@1 over the attempts
with a verdict, solved, setup failed, mean rounds / productive rounds /
wall_s / setup_s / first_tool_s / tokens, truncated & nudge rounds), the arbiter servers'
`ml_mode` per variant, a per-repeat wall_s table (warm/cold drift control), per-problem
pass@1, and error classes.

---

## Output schema

Each runner appends one JSON line per `(system, problem, repeat)` to its run's `results.jsonl`:

```json
{
  "system": "isabelle_pool_server",
  "problem": "mathd_algebra_276",
  "repeat": 0,
  "rounds": 10,
  "n_tool_calls": 9,
  "n_truncated_rounds": 0,
  "n_nudge_rounds": 0,
  "wall_s": 179.8,
  "setup_s": 13.3,
  "first_tool_s": 0.13,
  "prover_s": 31.9,
  "model_s": 147.9,
  "round_latencies": [3.8, 42.1, 21.3],
  "input_tokens": 109274,
  "output_tokens": 10681,
  "total_tokens": 119955,
  "cached_tokens": 98000,
  "agent_claimed_solved": true,
  "arbiter_solved": true,
  "arbiter_ml_mode": "strict",
  "arbiter_no_verdict": false,
  "setup_failed": false,
  "final_thy_path": "evaluation/MCP-comparison/runs/isabelle_pool_server/20261121T100000Z-a1b2c3/mathd_algebra_276_rep0.thy",
  "error": null,
  "run_id": "20261121T100000Z-a1b2c3",
  "recorded_at": "2026-11-21T10:14:02Z",
  "arbiter_rule": "2026-11-21 (retry decides; stop on setup faults; setup failed apart)"
}
```

Headline numbers use `arbiter_solved`. Field notes:

- `arbiter_ml_mode` — the mode of the server whose big-step scored the attempt (`strict` or
  `permissive`; `null` when the arbiter never reached it). Rows written 2026-11-19 may also
  carry `arbiter_outside_gate` and `arbiter_gate_findings`; the gate was removed and
  `analyze.py` ignores them.
- `arbiter_no_verdict` — the arbiter's server call gave no verdict on the text. Such an
  attempt is not "unsolved": `analyze.py` leaves it out of pass@1 and counts it apart
  (results round B2). The server's answer decides, by its `retry` (the caller contract), for
  a 200 answer and an error answer alike (`common/arbiter.py`, `verdict_of`; re-audit FILL-5,
  FILL-6):

  | The answer | Score |
  |---|---|
  | `theory_verified: true` | solved |
  | `retry: change_input` (the text must change: a failed proof, a strict server's 422 refusal of a cheat, a build whose prover reached its own heap cap, which fails again at the same cap: MEM4-3) | unsolved |
  | `retry: larger_timeout` (a build that had its whole budget and timed out) | unsolved |
  | `retry: safe`, `after_seconds`, `unknown`, `check_state`, `new_session` (a 200 `check_unavailable`, a 409 `bigstep_busy`, a 503 `memory_pressure`, `pool_full` or `bigstep_time_cut`, a build the kernel killed (signal 9, or Isabelle's record of return code 137), a 500) | no verdict |
  | no answer at all: a timeout, a connection error | no verdict; the run goes on (a timeout never stops a run) |
  | an answer that proves the run's setup wrong: a failed answer with no `retry` (none, or `null`); a body that is not a JSON object (a proxy's error page); `retry: never` (a path the server does not serve); a 422 `invalid_request` on the arbiter's own input (an error `loc` other than `body.theory`: `body.timeout`, `body.field`, `body.theory_name`, `body.dependencies`); a 422 `theory_name_refused` | **the run stops** |

  A failed answer with no `retry` comes from a server older than the caller contract (`main`
  at c723e06 is one) or from something that is not the server; `retry: never` comes from a
  wrong `arbiter.gym_url`; a 422 on the arbiter's own input from `ARBITER_BUILD_TIMEOUT_S`
  above the server's `ISABELLE_REQUEST_TIMEOUT_CAP` or a field or theory name the server
  refuses; `theory_name_refused` from a problem named after a global theory. Every later
  attempt would meet the same answer, so the arbiter stops the run (owner, 2026-11-20, E9 (b);
  narrowed 2026-11-21, decision 9): the runner exits with status 2 and `STOPPED: <why>;
  nothing more is scored`. A 422 whose every error `loc` is `body.theory` is a refusal of the
  attempt's text (a strict server's refusal of ML) and scores unsolved. The attempt being
  scored gets no row: it is kept as unscored (`pending.jsonl`, its final file kept), the
  manifest says `stopped` with the reason, and the rows before it stay. Fix what the message
  names, then continue the run with `--resume <run_id>` (it scores the kept attempt first and
  runs only the attempts not yet run; see "Runs" above).
  Before 2026-11-21 a `never` answer was no verdict and a 422 on the arbiter's own input or a
  `theory_name_refused` was unsolved (re-audit EVAL2-1).

  Rows written before this rule (2026-11-20) keep the score they were given: no old result is
  rewritten. Before 2026-11-20 (results round B2) every arbiter failure, and every non-2xx
  answer, was "unsolved"; from B2 to this rule every non-2xx answer was "no verdict" (so a
  strict server's refused cheat was left out of pass@1) and every 200 answer was solved or
  unsolved; until E9 (same day) a failed answer with no `retry` was no verdict.

- `setup_failed` — the attempt crashed before the agent's first round (the runner's timer
  never started: the MCP server did not come up, the I/Q token was refused, the IPS session
  could not be made). The arbiter is not asked; `analyze.py` counts the row apart (its own
  column and error class) and leaves it out of pass@1, as it does a row with no verdict
  (owner, 2026-11-21, decision 9; re-audit EVAL2-2). Every runner deletes its final `.thy`
  when an attempt starts, so a final file is always the attempt's own; the I/Q and
  Isabelle-MCP runners keep the agent's work file on a failure only once the agent ran.
  Before 2026-11-21 a crashed attempt of the two IPS runners was scored from an earlier run's
  final file when one was there (a false "solved"), and a setup crash of the other two was
  "unsolved". A pass@1 with no judged attempt prints `-`.
- `wall_s` — agent phase only (starts after setup); `setup_s` is recorded separately and
  is **not** a comparison metric (the three systems have fundamentally different setup
  models: warm jEdit vs fresh session vs LSP launch).
- `prover_s` — summed MCP tool time; `model_s ≈ wall_s − prover_s`.
- `n_nudge_rounds` — harness nudges (text-only rounds, DONE-gate rejections);
  productive rounds = `rounds − n_nudge_rounds`.
- Competitive metrics: **rounds, tokens, wall_s** (plus pass@1 at scale).

---

## Harness safeguards (affects how to read results)

- **DONE gate (all runners).** An agent's DONE is verified before acceptance: settled
  document, no errors, no sorries, closed proof (`pending_qed` on Isabelle Pool Server). A false
  DONE costs a nudge round (max 2), then the arbiter judges.
- **Setup guards (I/Q).** Buffer reset + sorry-presence poll prevent phantom solves from
  stale jEdit buffers.
- **Auto seeding (Isabelle Pool Server).** The theorem statement is pre-submitted so agents start
  from an open goal, matching the file-based systems' starting state.
- **Truncated rounds.** `finish_reason=length` rounds are nudged, not killed
  (`n_truncated_rounds` is informational).
- **No automatic retry of a server call (owner, 2026-11-20, E3).** The harness sends the
  arbiter's build once: a 503 (`memory_pressure` right after the attempt's session is
  destroyed, for one) is no verdict on that attempt, not retried (the LSP runner used to
  retry it 4 × 15 s). Whether to retry a tool call is the agent's choice: its prompt says
  what to do on a failure. Kept: the MCP server's startup retry (a process coming up),
  polls of an evaluation's status, and the model client's retries of the LLM API (not a
  prover call).

---

## Notes and caveats

- **Sequential only.** Each runner processes problems one at a time; Isabelle-MCP and
  I/Q are single-session by design.
- **Fresh session per attempt.** Each repeat starts fresh (I/Q reuses the persistent
  jEdit editor by design — its setup resets the buffer instead).
- **Model provider.** Any OpenAI-compatible endpoint works; set `model.provider`,
  `base_url`, `api_key_env` in config. DeepSeek reasoning models consume hidden
  reasoning tokens against `max_tokens` — keep it high.
- **Tool schemas.** The model is given the raw tool list returned by each MCP server's
  `tools/list`.
- **Timeouts.** Hard problems (e.g. Putnam) will hit `max_rounds` / the wall cap; those
  attempts are recorded as distinct outcome classes in `analyze.py`, not plain failures.
- **Windows locale.** MCP stdio is forced to UTF-8 (`PYTHONUTF8=1`); the I/Q plugin
  socket is pinned to UTF-8 in `IQServer.scala`. Without both, non-English system
  locales (GBK) mangle Isabelle symbols.

# Changelog

All notable changes to the Isabelle Pool Server are recorded in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html). The version is the one
`pyproject.toml` declares; `GET /` and the OpenAPI document report it.

## [Unreleased]

### Added

- The API document lists the fill job's words. A row, a split row's leaf, a Sledgehammer step,
  the final check and a lemma verdict of `GET`, `POST` and `DELETE /api/v1/sessions/{id}/fill_sorries`
  have their own schemas, and each word field gives its values: the job's `status`, `stopped_by`,
  a row's or leaf's `outcome`, `stage` and `cut_by`, a step's `outcome`, the final check's
  `status` and `cause`, a lemma's `verdict` and `cause`. The answers are unchanged.
- For contributors: the website's sources (`website/`), their generator (`python -m deploy.website`:
  the endpoint pages, the MCP tools and the services' state tables from the code, and the version
  history from this file), summaries of the repository's docs kept to their source by a test, and
  a workflow that builds the site and, once the repository variable `PAGES_ENABLED` is `true`,
  publishes it on GitHub Pages. The `dev` extra pins Zensical 0.1.1, pymdown-extensions 12.3 and
  Markdown 3.11.3.

### Changed

- The OpenAPI tags now group the operations by what a caller does: nine tags (Session pool;
  Execute, Control, Inspect, Position queries, Automation; Big-step; Heap images; Operations),
  in five categories (Session pool, Small-step, Big-step, Heap images, Operations), which the
  document gives as Redoc's `x-tagGroups`. The tags were the code's module names (`sessions`,
  `execution`, …). A client generated from the spec renames its classes; paths and answers are
  unchanged.

## [2.0.0] - 2026-11-29

This release reworks how the server answers its callers, guards its host and manages memory, and
replaces several of its own mechanisms with Isabelle's. No route was added or removed. Entries
marked **BREAKING** need action from a caller, a client or an operator written against 1.0.0.

**Upgrading from 1.0.0.** `deploy/setup.sh` and `deploy/native_setup.sh` keep an existing `.env`,
and a `.env` made from 1.0.0's `.env.example` sets five values that 2.0.0 changes. Until you change
them, an upgraded install keeps 1.0.0's behaviour there:

- `ISABELLE_ALLOW_ML_COMMANDS=false`: the strict mode stays (2.0.0's default is permissive).
- `ISABELLE_SERVER_HOST=0.0.0.0`: a native install still listens on every interface (2.0.0's
  default is `127.0.0.1`; inside the container, `docker-compose.yml` sets `0.0.0.0` either way).
- `ISABELLE_MAX_LEASE_AGE=600`: a lease still ends 10 minutes after its last use (default 7200 s).
- `ISABELLE_BACKEND_EXIT_TIMEOUT=60.0`: a close stops waiting for the gateway's teardown before
  its 120 s bound (default 120 s).
- `ISABELLE_REPL_SUBGOALS_TIMEOUT=5`: the state queries and the probes after a report keep a 5 s
  budget (default 20 s).

Compare your `.env` with the new `.env.example` (for example `diff .env .env.example`) and keep or
drop each value on purpose. Settings 2.0.0 no longer reads are ignored (see Removed). A `.env` made
from 1.0.0's `.env.example` passes 2.0.0's checks of the values at the start.

### Added

- Every error answer carries `error` (a word to branch on), `detail` (text for people), `state`
  (what the call left: `unchanged`, `rolled_back`, `kept`, `reset`, `discarded` or `unknown`) and
  `retry` (whether a retry helps: `safe`, `after_seconds`, `larger_timeout`, `change_input`,
  `new_session`, `check_state`, `never` or `unknown`). A retry that should wait also carries
  `retry_after_s` and a `Retry-After` header. `detail` keeps its text.
- New `error` words (1.0.0 had seven: `fill_in_flight`, `gateway_unavailable`, `header_failed`,
  `imports_not_covered`, `memory_pressure`, `no_fill_job`, `pool_full`):
  - 400 `lease_or_admin_token_required`;
  - 403 `admin_token_required`, `lease_invalid`, `heap_cross_group`;
  - 404 `session_not_found`, `session_gone`, `session_poisoned`, `checkpoint_unknown`,
    `no_report`, `heap_not_found`, `not_found`; 405 `method_not_allowed`;
  - 409 `session_busy`, `sledgehammer_slots_busy`, `snapshot_outdated`, `theory_already_begun`,
    `nothing_to_roll_back`, `bigstep_busy`, `heap_busy`, `heap_build_in_progress`;
  - 422 `invalid_request`, `invalid_name`, `invalid_theory_name`, `strict_refused`,
    `theory_name_refused`, `header_unreadable`, `heap_not_ready`, `heap_rejected`,
    `heap_build_failed`;
  - 500 `internal_error`, `session_error`, `session_start_failed`, `heap_error`;
  - 502 `backend_error`, `checkpoint_not_saved`, `heap_check_failed`;
  - 503 `bigstep_time_cut`, `build_killed`, `not_ready` (`/readyz`);
  - 504 `backend_timeout`, `backend_timeout_running`, `header_timed_out`;
  - `http_<status>` for any other answer of the web framework itself.
- Step, chunk, document and big-step answers carry `state`, `retry` and `note`.
- Step, chunk and document answers carry `used_sorry`, `oracles` and `failed_proofs`, in both
  modes. `used_sorry` is true when the text uses `sorry` or adds a fact that rests on one, an
  earlier step's included. Big-step answers carry the three as `null`.
- `POST …/commands` answers carry `messages`, each with its severity.
- `ml_mode` (`permissive` or `strict`) in `GET /` and in step, chunk and big-step answers.
- Answers about a prover that died say what ended it (`killed_by`, `memory_cause`,
  `memory_record`, `call_ran`, `gateway_killed_by`). A timed-out answer carries the prover's last
  memory readings (`memory_state`, `heap_mb`, `probe_age_s`).
- A timed-out incremental `PUT …/document` keeps running its command, shown as `background_since`
  in the session listings and `GET /api/v1/memory`. After `ISABELLE_KEEP_MAX_S` the server resets
  that document, leased or not; the session's next load says why it starts fresh.
- `GET /api/v1/memory`: `admission` (whether a new session or a build would be admitted now, and
  why not: `pool_full`, `host_floor` or `memory`), `safety_net` (the recent relief closes,
  out-of-memory records and OOM-score changes) and a `field` query parameter.
- `POST /api/v1/parse_theory_header` answers the header's `keywords` and `abbrevs`.
- `enter_theory` takes a `timeout`, the budget for loading the imports.
- Sledgehammer answers carry `preplay`, `rests_on_sorry`, `state` and `retry` (`/sledgehammer`
  also `error` and `error_kind`), and two new outcomes: `not_run` (no open goal) and
  `rests_on_sorry`.
- Fill job: when a job ends, the server loads `patched_text` once and confirms each row
  (`confirmed`); a row Isabelle rejects is taken out of `patched_text`. The answer says how the
  check went (`final_check`).
- Fill job: a verdict per lemma after that load (`lemmas`): `proved`, `rests_on_sorry`, or
  `cannot_be_read` with its `cause` (`failed_proof`, `unnamed`, `read_failed`).
- Fill job: why a job ended (`stopped_by`, `final_check.cause`), `stopping`, `pass`,
  `memory_scope` and `split_end`; rows carry `rests_on`, `oracles`, `confirmed`, `tried`, `cut_by`
  and a split's `leaves`.
- Release and close answer the session's fill job (`fill_job`) and a `note`. A 404 `session_gone`
  says when and why the session ended and, for the lease that held it, its fill job's last state.
- The API can listen on a Unix socket instead of TCP (`ISABELLE_SERVER_UDS`; its directory's
  group: `ISABELLE_SERVER_UDS_GROUP`). The client (`PoolAsyncClient(uds=...)`) and both MCP servers
  (`ISABELLE_MCP_SERVER_UDS`, `ISABELLE_MCP_LSP_SERVER_UDS`) connect through it.
- Settings: `ISABELLE_CORS_ORIGINS`, `ISABELLE_REQUEST_TIMEOUT_CAP` (3600 s),
  `ISABELLE_KEEP_MAX_S`, `ISABELLE_GATEWAY_FATAL_ON_OOM`, `ISABELLE_GATEWAY_UNCOMMIT_DELAY_S`,
  `ISABELLE_REPL_SHUTDOWN_WAIT`, `ISABELLE_REPL_TEARDOWN_STEP_WAIT`.
- MCP servers: `ISABELLE_MCP_IDLE_RELEASE_S` and `ISABELLE_MCP_LSP_IDLE_RELEASE_S` release a
  connection after that long without a tool call (off by default).
- A gateway JVM that runs out of memory is replaced (`ISABELLE_GATEWAY_FATAL_ON_OOM`, on by
  default). Every session on it ends, leased ones included, and answers 404 `session_gone`.
- On Linux, the server ranks its child processes for the kernel's OOM killer (`oom_score_adj`):
  solvers first, then builds, unleased sessions, leased idle sessions, leased busy sessions.
- The client: `client._base.ServerError`, a subclass of `httpx.HTTPStatusError` with `error`,
  `detail`, `state`, `retry`, `retry_after_s` and `body`; `raise_for_answer`; and
  `client.fill_limits.FILL_CHECK_LIMITS`, the sorry check's known limits.
- The Isabelle component registers three tools: `isabelle ips_process_theories`,
  `isabelle ips_build_heap` and `isabelle ips_global_theories`.
- Every setting is declared once, with its type, default and description, and `.env.example` is
  generated from them (`python -m deploy.env_example`).
- A lock of every dependency with its hashes (`uv.lock`, exported as `pylock.toml` and
  `pylock.dev.toml`; `python -m deploy.lock`), which the image and CI install with plain pip.
- Each release's GitHub Release, with its section of this file as notes, made by a workflow on
  the release's tag.
- `docs/MEMORY.md` (every memory mechanism, its rule and its reason), `docs/MOVED_PATHS.md` (old
  paths to new) and `examples/features.ipynb` (one section per caller-visible feature).
- For contributors: CI on GitHub Actions (Python 3.11 and 3.12: the unit suite, the import
  rules, ruff, mypy) and a `pre-commit` configuration with the fast checks.

### Changed

- **BREAKING:** the default mode is permissive (`ISABELLE_ALLOW_ML_COMMANDS` defaults to `true`):
  ML runs as in Isabelle, and a client can run code as the server's account. To keep refusing ML,
  set `ISABELLE_ALLOW_ML_COMMANDS=false`.
- The strict mode refuses more (1.0.0 already refused the ML and file commands and
  `axiomatization`): the `tactic` and `raw_tactic` methods, `code_printing` and the ML
  antiquotations (422); the cheat options and unnamed goals (422 `strict_refused`); a fact that
  rests on an oracle other than `sorry` fails its step, and every failed step is rolled back.
  Strict big-step also refuses a `sorry` that an in-text `quick_and_dirty` would let through, and
  any fact resting on an oracle. The strict mode is best effort, with known holes, and not a guard
  against an adversarial client.
- **BREAKING:** the server listens on `127.0.0.1` by default (1.0.0: `0.0.0.0`). To serve other
  machines from a native install, set `ISABELLE_SERVER_HOST=0.0.0.0` behind a firewall, or use an
  SSH tunnel or the Unix socket. (A `.env` from 1.0.0 keeps `0.0.0.0`: see above.)
- **BREAKING:** no browser origin may call the API by default (1.0.0 allowed every origin, with
  credentials). A browser client on another origin needs its origin in `ISABELLE_CORS_ORIGINS`.
- **BREAKING:** `docker-compose.yml` publishes every port (8000, 9090, 3000, 8080) on the host's
  `127.0.0.1` only. To reach one from another machine, change its port mapping.
- **BREAKING:** `docker-compose.yml` mounts the checkout read-only; `logs/`, `server/repl/lib/` and
  `server/repl/thys/` get writable binds of their own. Anything that wrote into `/app` from inside
  the container must write elsewhere.
- **BREAKING:** the turnkey image runs with
  `-p 127.0.0.1:8000:8000 -e ISABELLE_SERVER_HOST=0.0.0.0`; without the `-e`, nothing reaches the
  server. Use the run line `deploy/export_turnkey.sh` prints. Its lease age is the default, 7200 s
  (1.0.0's turnkey image set 600 s).
- **BREAKING:** a setting whose value its type does not accept stops the start, with one error
  that names every such setting (1.0.0 read an unknown boolean word as false). Booleans accept
  `1`/`0`, `true`/`false`, `yes`/`no`, `on`/`off`, `t`/`f`, `y`/`n`; a setting the gateway also
  reads takes digits for a whole number. Check your `.env` against `.env.example`.
- **BREAKING:** every `isabelle` process the server starts (the gateway, big-step, heap builds)
  gets only `HOME`, `PATH`, `USER` and `LOGNAME` from the server's environment. Isabelle settings
  that used to arrive through the environment go into `$ISABELLE_HOME_USER/etc/settings`.
- **BREAKING:** sessions and builds no longer read the server account's Isabelle preferences
  file (`$ISABELLE_HOME_USER/etc/preferences`); options set there no longer apply. Threads and
  parallel proofs are IPS's own settings (`ISABELLE_SESSION_THREADS`, `ISABELLE_PARALLEL_PROOFS`).
- Every `isabelle` process is started as `$ISABELLE_HOME/bin/isabelle`; big-step no longer takes
  `isabelle` from `PATH`.
- **BREAKING:** some status codes changed. Branch on the status and the `error` word, not on
  text:
  - a backend error is 502 `backend_error` with Isabelle's own line (was 500), also for a failed
    `/state` or `/subgoals` read (was 500 with the text in `error`);
  - a malformed session id is 404 `session_not_found` (was 500);
  - restoring an unknown checkpoint is 404 `checkpoint_unknown`, and a restore the backend failed
    502 `backend_error` (both were 200 with `success: false`);
  - a checkpoint save that failed is 502 `checkpoint_not_saved` (was 500);
  - a rollback past a document load, or before a theory was entered, is 409
    `nothing_to_roll_back` (1.0.0 emptied the document, or answered 200 `success: true`);
  - a heap build that failed or timed out is 422 `heap_build_failed` (was 500).
- **BREAKING:** an `error` field that held free text now holds a word, and the text moved to
  `detail` (the rollback's 409, a failed `/state` or `/subgoals` read). Read `detail` for the text.
- **BREAKING:** a step, chunk, document load, `enter_theory` or fill job load whose prover runs out
  of memory answers 503 `memory_pressure`, with the call undone (1.0.0: 200 with
  `error_kind: "memory"`; `enter_theory`: 500). A prover found dead of memory, on any route, also
  answers 503 `memory_pressure`, with `state: discarded`. Only Poly/ML's own out-of-memory record
  decides it, never the message text, and only that call is affected. Handle 503 on these routes.
- **BREAKING:** in a 503 `memory_pressure`, `state` says what the call left and the memory tier
  moved to `memory_state`; `retry` is `unknown`, and neither it nor 503 `pool_full` sends
  `retry_after_s` or `Retry-After` any more (1.0.0: 5 s). New: `memory_scope` (`prover_cap`,
  `container` or `unknown`), `check`, and the prover's heap and RSS readings with their ages. The
  server never retries a create by itself; whether to retry is the caller's choice.
- **BREAKING:** a request `timeout` (commands, `verify_chunk`, document, diagnostic, big-step, the
  fill job's `load_timeout`) must be above 0 and at most `ISABELLE_REQUEST_TIMEOUT_CAP` (3600 s);
  anything else is 422. Send a smaller timeout, or raise the cap on the server.
- **BREAKING:** a blank command is 422.
- One operation runs on a session at a time, reads included. A request waits up to its own budget
  for the session, then gets 409 `session_busy` with `Retry-After` (nothing ran).
- **BREAKING:** while a fill job runs, a call that changes the document (a step, `verify_chunk`,
  `PUT …/document`, `enter_theory`, a checkpoint restore, a rollback, a diagnostic) answers 409
  `fill_in_flight` (1.0.0 used the word only for a second fill job). `find_theorems` and
  `find_consts` still run. Wait for the job, or cancel it, before you edit.
- **BREAKING:** a session that another lease used starts clean for its next lease: its history,
  last report, checkpoints and fill job are cleared, and its document is reset before the first
  operation. A client that released a session and acquired it again to go on with its document
  must keep its lease instead, or load the document again. With `reuse_dirty: false`, every call
  under a lease counts as use, reads included.
- Every call under a lease moves its activity time, which `ISABELLE_MAX_LEASE_AGE` counts from.
  `.env.example` no longer sets the lease age to 600 s: a new `.env` gets the default, 7200 s.
- Big-step runs Isabelle's own `process_theories`: the theory is built as Isabelle's private
  `Draft` session on the field's image, with no ROOT written and no build database left behind.
  Error texts name `Draft`. A build is slower by Isabelle's own check of the field's image.
- **BREAKING:** big-step's `mode` is `build_permissive` on a permissive server (1.0.0 always said
  `build_strict`); `ml_mode` says the same. Read the mode from the answer.
- **BREAKING:** big-step's `field` must be a session name and `theory_name` a plain identifier
  (422), and a theory name Isabelle declares global (`Main`, `Complex_Main`, `Pure`, …) is refused
  with 422 `theory_name_refused` in both modes: name the theory after your text.
- **BREAKING:** big-step answers that are no verdict on the text are no longer 200 with
  `success: false`. Handle these as "nothing verified":
  - the request's `timeout` covers the whole request (the waits for a build slot, for the same
    text's build and for the memory checks count in it): a budget that runs out while it waits
    answers 409 `bigstep_busy`, and a build cut short by those waits 503 `bigstep_time_cut`; a
    build that had its full time and timed out still answers 200, `retry: larger_timeout`;
  - a build killed by signal 9 answers 503 `memory_pressure` when the container's OOM-kill count
    rose during the build, else 503 `build_killed`.
  A build that reaches its own prover's heap cap is a failed build (200, `retry: change_input`).
- The big-step cache key also includes `theory_name` and the mode.
- **BREAKING:** the client's `verify_bigstep_file` takes the theory name from the file name (1.0.0:
  from the header). Make the header's name match the file's.
- **BREAKING:** `POST /api/v1/parse_theory_header` reads the header with Isabelle's own reader. An
  unreadable header is 422 `header_unreadable` (1.0.0: 200 with empty fields), and while the
  gateway starts the route answers 503 `gateway_unavailable`. `suggested_field` comes from
  Isabelle's session graph.
- **BREAKING:** `GET …/facts/local` returns Isabelle's own print of the facts as one block:
  `facts` holds one string and `count` is 1 (1.0.0: one line per fact). Parse the block.
- The proof state and local facts are Isabelle's own `print_state` and `theorems` prints, and
  `find_theorems` and `find_consts` on `/diagnostic` run as Isabelle's query operations: they no
  longer edit the document, and their output no longer includes the proof state.
- A step's verdict and output are its own commands': a warning no longer fails later steps, a
  blank command is 422, a step that does not start at a token boundary fails with a plain error,
  text without a command keyword no longer joins the previous command, a block's `end` no longer
  ends the theory, and a step after the theory's `end` fails at once.
- **BREAKING:** an incremental `PUT …/document` reports the whole document, not only the edited
  tail: its commands, `success` and `used_sorry` cover the whole file. A client that read the
  report as the tail must read it as the whole document.
- A load restarts the prover only when it must: a fresh session's first load starts no second
  prover (4.32 s to 0.43 s, the median of three runs on a fresh HOL session). A `report: false`
  load that timed out or inserted nothing answers `state: reset`.
- `enter_theory` with imports: the same header again does nothing and succeeds; a theory that
  already holds other text answers 409 `theory_already_begun`; a rejected header is rolled back.
- Sledgehammer's `success`, `found` and `outcome: proved` hold only for a proof whose own theorem
  rests on no `sorry` (each check takes up to 10 s); a proof that rests on one is listed only in
  `rests_on_sorry`, never in `suggestions`, `results` or `raw_output`.
- The fill job's sorry check reads Isabelle's own records: a row is `proved` when Isabelle accepts
  its proof in place and that proof's theorem rests on no `sorry`, else `rests_on_sorry` with the
  theorems it rests on. A proof resting on another oracle (`eval`, `normalization`) is accepted,
  and the oracle is named. The job's Sledgehammer is given `del:` for every fact resting on
  `sorry`.
- A release forgets the session's fill job: the next holder no longer reads it.
- Memory admission: a session create or a build starts only when a fresh reading admits it, with
  no size estimates and no retries inside the server, so a create may now get 503 where 1.0.0
  waited. Creates run one at a time.
- When the pool is full, a create closes idle unleased sessions the largest first, one at a time,
  as memory relief does (1.0.0 closed the least recently used). Relief no longer sleeps a fixed
  time after a close: it waits for the prover to exit.
- The Sledgehammer slot count is fixed (1.0.0 lowered it under memory pressure). At the critical
  tier no new solver starts: an interactive call is refused at once with 503, and a fill step
  waits. An interactive call that finds every slot busy for its whole wait answers 409
  `sledgehammer_slots_busy`.
- A session start on a project heap first runs Isabelle's own `build -n` check, one at a time:
  a stale heap (an edited ROOT, a theory in a subfolder, an ML file) answers 422 `heap_not_ready`,
  a check with no answer 502 `heap_check_failed`. The check takes about 3.5 s (3.47 s, the median
  of three runs on a current heap), an `acquire` that reuses such a session included.
- A session whose initial theories fail to load fails its creation with 500
  `session_start_failed`, Isabelle's line and `retry: change_input`.
- Sessions start and stop through Isabelle's own session start and stop, called in the gateway:
  no Isabelle server (with its socket and its `servers.db` entry) is set up per session any more.
- `detail` texts no longer begin with the server's internal module path.
- `/readyz` keeps its 503 with `status: not_ready` and `gateway_alive`, and adds the error fields
  and `Retry-After: 10`.
- `ISABELLE_BACKEND_EXIT_TIMEOUT` defaults to 120 s (was 60 s). `ISABELLE_PY4J_READ_TIMEOUT` is
  raised at the start, with a warning, to cover the other budgets, and a Py4J network error
  discards the session (404 `session_poisoned`).
- Prometheus: no metric was renamed. `isabelle_pool_server_sessions_evicted_total` counts
  `reason="pool"` where it counted `reason="lru"`, `pool_exhausted_total` no longer counts
  `reason="memory_heavy"`, and `session_poisoned` is a new reason.
- The client waits longer for an answer (twice the server's budget plus margins; for big-step its
  `timeout` plus 60 s), so the server's own timeout answer arrives, and raises `ServerError`.
- MCP servers: they pass the server's `error`, `detail`, `state` and `retry` on with advice, never
  repeat a call by themselves, drop a session the server discarded, release a connection's
  sessions when its MCP session ends, and never offer a Sledgehammer proof that rests on `sorry`.
  The LSP server keeps agents apart per MCP session over HTTP, passes every load and fill field
  on, and refuses file reads while a fill job holds the file.
- **BREAKING:** the `mcp` extra needs `mcp>=1.14.1,<2` (was `>=1.2`). Upgrade `mcp`.
- **BREAKING:** new runtime dependencies `pydantic-settings` and `psutil`. With Docker, rebuild the
  image before you recreate the container: the container runs the checkout's code on the image's
  packages. On a native install, install the packages again (`pip install -r pylock.toml`, then
  `pip install --no-deps -e . -e ./client`; or `pip install -e ".[mcp]" -e ./client`).
- `GET /` and the OpenAPI document report the release's version, 2.0.0 (1.0.0 reported 0.1.0).
- The image installs exact package versions with their hashes from the lock, builds from a base
  image pinned by its digest, and refuses an Isabelle tarball whose SHA-256 differs from the one
  Isabelle publishes.
- **BREAKING:** an image builds only for an Isabelle version whose two tarballs' SHA-256 are in
  `deploy/isabelle_checksums.txt`, which lists Isabelle2026 alone. To build a release candidate,
  add its two lines from Isabelle's distribution page first.
- For contributors: ruff (100 columns) replaces black and isort; mypy runs against a baseline
  that may only shrink; the unit tests are organised by component; source files moved by
  function, without compatibility shims (`docs/MOVED_PATHS.md` maps them).

### Removed

- **BREAKING:** Python 3.10 support: the server and the client need Python 3.11 or later.
- **BREAKING:** the fill job's `mode: "chunk"`; `mode` takes only `"document"` (else 422).
- `error_kind: "memory"` in 200 answers (now a 503, see above).
- **BREAKING:** settings no longer read: `ISABELLE_MEMORY_SESSION_ESTIMATES`,
  `ISABELLE_MEMORY_SESSION_ESTIMATE_MB`, `ISABELLE_MEMORY_BUILD_ESTIMATE_MB`,
  `ISABELLE_MEMORY_ADMISSION_RETRIES`, `ISABELLE_MEMORY_ADMISSION_RETRY_DELAY_S`,
  `ISABELLE_MEMORY_EVICTION_SETTLE_S`, `ISABELLE_MEMORY_PROBE_MIN_INTERVAL_S`,
  `ISABELLE_MEMORY_ERROR_PATTERNS` and `ISABELLE_SERVER_START_RETRIES`. Remove them from `.env`.
- **BREAKING:** the old heap-pool names `ISABELLE_HEAP_BUILD_TIMEOUT_S`, `ISABELLE_HEAP_GC_IMAGES`
  and `ISABELLE_HEAP_ALLOWED_ROOTS`, which 1.0.0 still read with a warning. Use
  `ISABELLE_HEAP_POOL_BUILD_TIMEOUT_S`, `ISABELLE_HEAP_POOL_GC_IMAGES` and
  `ISABELLE_HEAP_POOL_ALLOWED_ROOTS`; a root list set with the old name falls back to the wider
  default.
- `ISABELLE_SCALA_JAVA_OPTIONS` and `ISABELLE_REPL_SLEDGEHAMMER_TIMEOUT` from `.env.example`;
  neither had an effect.
- `retry_after_s` and `reserved_mb` from `GET /api/v1/memory`, and `mem_probe_error` from the
  session rows of `GET /api/v1/memory`, `GET /api/v1/sessions` and `GET /api/v1/admin/sessions`.
- The client's `extract_theory_name` and `THEORY_RE`: use `parse_theory_header()`.
- The old Python REPL prototype under `server/repl/src/python/` (`isabelle_repl.py`,
  `isabelle_client.py`, `operation.py`); the gateway's Python wrapper moved to
  `server/app/gateway/`.
- `evaluation/` and the `eval` extra: the benchmarks, the MCP comparison and the experiments moved
  to a repository of their own,
  [Isabelle-Pool-Server-Evaluation-Tools](https://github.com/FullBackward/Isabelle-Pool-Server-Evaluation-Tools).

### Fixed

- Provers no longer outlive their sessions: after a close behind a running call, an abandoned or
  cancelled creation, or a killed gateway. Blocking closes no longer stall the server.
- A timed-out big-step or heap build is killed together with its Poly/ML process; it could keep
  running and hold the build slot.
- `verify_chunk` no longer keeps a chunk it answers an error for: it rolls the chunk back
  (`error_kind: probe_failed`), so a retry no longer meets "Duplicate fact declaration".
- A Py4J read timeout no longer lets a second call run beside the first, and a healthy session is
  no longer discarded after a reset or by the sweep during one.
- A document load with no header and no `thy_name`, or with `"timeout": null`, no longer empties
  the session before it fails; two fill jobs posted at once no longer both start; the sweep no
  longer resets a kept run that already finished.
- A theory header without imports no longer answers 500 with a Java stack and leaves the session
  stuck; a theory-name mismatch names both theories.
- Line queries (`command_at_line`, goals at a line, `sledgehammer_at`) on an indented line no
  longer name the command before it.
- `GET …/facts/global` lists the theory's own facts first.
- Fill job: a split leaf proved by an Isar or `apply` proof is kept, not written back as
  `subgoal sorry`; parallel helper sessions are released; `max_total_s` holds, and work it cuts
  says so; a cancelled step's proof is kept; a `sorry` above an incremental edit is found; a row
  no longer reads `proved` for a proof that rests on a lemma that still holds `sorry`.
- Strict mode: quoted, escaped and antiquoted ML, `lemma "":` and a step swallowed by an open
  comment no longer pass, and a strict `report: false` document is no longer emptied on any error.
- Big-step no longer verifies a library theory in place of the text when `theory_name` names a
  global theory.
- A project heap's staleness check sees an edited ROOT, theories in subfolders and ML files, and
  idle sessions on a rebuilt heap's old image are no longer handed out.
- Session creates are no longer refused early for estimated sizes larger than the measured ones.
- Text that prints "Out of memory" or `exception Size raised` is no longer taken for a memory
  error.

### Security

- The Py4J bridge to the gateway JVM accepts only calls that carry a per-start token, so another
  local account can no longer drive it and run code as the server's account.
- A theory can no longer read the server's environment (the admin token, the bridge's token, any
  key) through `$VAR` in a path: `isabelle` processes get only `HOME`, `PATH`, `USER` and
  `LOGNAME`.
- Sessions and builds no longer read the server account's Isabelle preferences file, where an
  option such as `skip_proofs` or `quick_and_dirty` could forge a verdict (see Changed).
- Big-step validates `field` and `theory_name`: a crafted `field` could turn on `quick_and_dirty`
  and verify `False`, and a `theory_name` such as `../x` wrote outside the build folder.
- Clients are kept apart: a new holder of a session no longer sees the previous holder's
  document, history, checkpoints or fill job; a 404 gives a fill job's record only to the lease
  that held it; a late request of the previous holder runs nothing on the next holder's session;
  LSP MCP agents over HTTP no longer share sessions by file path.
- `/admin` no longer embeds the admin token in its page; the console asks for it and keeps it in
  the browser tab.
- No browser origin may call the API by default, so a web page the user opens can no longer call
  it (see Changed).
- The local bind address, the local-only port mapping and the read-only checkout (see Changed)
  keep the API of a new install to this host and keep a client from writing the host's checkout;
  a `.env` from 1.0.0 keeps `ISABELLE_SERVER_HOST=0.0.0.0` (see "Upgrading from 1.0.0").
- The image's inputs are pinned and checked: the base image by digest, the Isabelle tarball by
  its published SHA-256, the Python packages by their hashes.

## [1.0.0] - 2026-11-14

The first release: Isabelle2026 as a managed, concurrent service.

### Added

- A pool of warm Isabelle2026 sessions behind a REST API, with exclusive leases, an idle timeout
  and eviction of idle sessions.
- Small-step execution, one Isar command at a time, with checkpoints and rollback; chunk
  verification (`verify_chunk`, a whole proof in one edit with each command's status); whole-
  document loads (`PUT …/document`); big-step verification of whole theories through
  `isabelle build`, with a result cache.
- Proof-state queries (subgoals, state, local and global facts) and read-only diagnostics (`thm`,
  `term`, `find_theorems`, …).
- Sledgehammer on the current goal and at a line, and a server-side job that runs it on every
  `sorry` of a proof (`fill_sorries`).
- A heap pool of verified per-project heaps.
- Memory-aware admission from the container's cgroup, Sledgehammer slots, Prometheus metrics,
  health probes, an admin console and a Grafana dashboard.
- An async Python client (`PoolAsyncClient`) and two MCP servers for LLM agents (stepwise and
  file-sync).
- A strict mode, the default, that refuses ML commands.
- A Docker image and compose file, a one-command setup, and a native install with a systemd unit.

[unreleased]: https://github.com/Deep-LCF/Isabelle-Pool-Server/compare/v2.0.0...HEAD
[2.0.0]: https://github.com/Deep-LCF/Isabelle-Pool-Server/compare/v1.0.0...v2.0.0
[1.0.0]: https://github.com/Deep-LCF/Isabelle-Pool-Server/releases/tag/v1.0.0

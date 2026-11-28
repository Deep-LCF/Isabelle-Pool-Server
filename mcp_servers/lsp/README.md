# mcp_servers.lsp — LSP-like MCP server (file-sync workflow)

An MCP server for agent-driven Isabelle development over *files*, in the spirit
of lean-lsp-mcp: tools take a `file_path` (never a session id), the file is
re-synced from disk before every query, and execution happens on warm scratch
sessions — never on the file's session. Built strictly on top of
`PoolAsyncClient` (no server-core edits); needs the Isabelle Pool Server HTTP
server running (`docker compose up -d`, `python -m server.app.main` in the
container, port 8000).

**Positions everywhere are 1-based line/column, UTF-16 columns** (editor/LSP
convention, matching the server's report `range` fields).

## Sync model (copied buffer)

The MCP never writes files. Per open file it keeps a session and a text cache, for each
MCP connection apart: two agents on one streamable-HTTP process that open the same path get
two sessions, and neither sees, lists or releases the other's files (with stdio each agent
has its own process). **Every
file-scoped tool call first re-reads the file from disk**; if the text changed
since the last sync, the new text is pushed via `load_document(report=true)`
(the lean-lsp-mcp `reload_from_disk` analog). If the server lost the session (404), the call
answers `session_gone` and the file's next call opens it on a fresh session (see below).

**The MCP never repeats a call for you** (owner decision M3, 2026-11-20): whether to call
again is the caller's choice, since only the caller can judge whether a repeat would make
things worse or is too heavy. A file call whose session the server lost (a 404: evicted,
reaped, its prover died) answers `session_gone`; the file's next call opens it on a fresh
session (with the task group and heap it had) and loads it. A scratch call whose warm session
was gone answers `session_gone` (nothing ran; the MCP dropped it, so the next call takes a
fresh one). A call whose answer says `state: discarded` (its prover died: a 200 with
`error_kind: prover_died` when its records show no memory death, as after a kill by signal 9
that the kernel's OOM-kill count does not show, or a memory 503 when they show one) shows that
answer with the dead prover's fields in words (`killed_by`, `gateway_killed_by`,
`memory_cause`, `memory_record`, `call_ran`), and the MCP drops the session at once: the
file's next call opens it on a fresh session, and the scratch pool never hands that session
out again.
A fill status or cancel that answers 404 `session_gone` drops the file's session the same way
(re-audit MCP4-1), and shows the job's record the 404 carries (`fill_job`: its results,
`patched_text`, `stopped_by`, `final_check`); after the job's own memory error
(`final_check.cause: memory_error`, also after a cancel) it advises no new job, since whether one
helps is unknown. A read during which the file's fill job ended answers `fill_ended_during_call`
(nothing shown; the next call loads the file and reads it). What the MCP still repeats is its
own cleanup, never your work: offering a busy session's close again (until the server accepts,
for at most 60 s while the MCP process lives) and polling a running fill job's status.

**When a connection ends.** Once a connection's MCP session ends (the client's `DELETE` under
streamable HTTP, a closed stdio transport, the MCP's shutdown), the MCP releases every file
session that connection held, as `isabelle_close` would (warm; torn down with
`ISABELLE_MCP_LSP_CLOSE_DESTROYS`), and the MCP keeps nothing of the connection. The server
ends a running fill job with its lease. Every file is offered its release at once, so a slow
release (one whose fill job the server stops first) holds back no other. A session still busy
(an operation the connection started still runs on the server) is offered its close again,
every 0.5 s for the first 5 s, then every 5 s, until the server accepts, for at most 60 s while
the MCP process lives. **Under stdio the end of the session is the end of the process:** at
stdin EOF and at SIGTERM the MCP also closes its warm scratch sessions (those
`isabelle_multi_attempt` / `isabelle_run_code` keep for reuse, one a cut call still used, and
one whose earlier close was refused), together with the file releases. Under streamable HTTP
one connection's end leaves the scratch sessions warm for the other connections; the app's
shutdown (uvicorn's SIGTERM or Ctrl-C) closes them, after every connection's run has ended and
released its files (re-audit MCP4-4). **Under stdio the process does not
live long:** mcp's own stdio client (the one the
MCP-comparison harness uses) sends SIGTERM 2 s after it closes stdin, and SIGKILL 2 s after
that. On SIGTERM (with or without a closed stdin) the MCP releases what is left and waits at
most 1.5 s more for the closes still offered, then ends. **A session whose operation outlasts
that is not closed: it stays leased until the server's lease reaper (`ISABELLE_MAX_LEASE_AGE`,
7200 s after its last use), and the MCP's log (stderr) names it.** Without a SIGTERM handler
(Windows) a SIGTERM ends the process at once. **A reconnect is a new MCP session: it starts with new sessions and cannot reach an
earlier connection's files or fill job** (`isabelle_fill_status` answers `no_fill_job`), so
collect a job's `patched_text` before you disconnect.

**Idle release (off by default).** With `ISABELLE_MCP_LSP_IDLE_RELEASE_S` set to a number of
seconds (default `0`, off: owner, 2026-11-21, until a soft release with resume replaces it), a
connection that makes no tool call for that long has its file sessions released the same way,
by a timer of the MCP process (a call in flight keeps its connection from being idle). Off, a
client that stops without ending its MCP session (a crash, no `DELETE`) holds its leases until
the server's lease reaper (`ISABELLE_MAX_LEASE_AGE`, 7200 s after the last use; the server's
`ISABELLE_IDLE_TIMEOUT` applies only to sessions with no lease); on, it holds them that long.
The connection's next call starts fresh (a file call opens its file again on a new session;
call `isabelle_open` first to choose a task group or heap again), and its answer says so in
`mcp_note` (an `MCP NOTE:` paragraph after a non-object answer, or in the error): how long the
connection was idle, the setting, and the files released (a fill job running on one ended
with it). Collect a fill job's results before such a pause. No record of the MCP keeps a connection's MCP session object
alive (it keys them by a handle that refers to the object weakly): should the object be
collected without that end, its sessions are released the same way, or, when no release can
run (its event loop is gone), its records are dropped and the sessions it held are logged as
residue for the server's reaper.

**Security**: like the HTTP API it wraps, this server has NO authentication —
the streamable-http transport binds 127.0.0.1 by default; deploy behind a
firewall or SSH tunnel, never expose the port publicly.

## Tools

**What a load's answer shows.** The tools that load a text (`isabelle_open`, `isabelle_sync` and
`isabelle_diagnostic_messages` from the file's load; `isabelle_multi_attempt` and
`isabelle_run_code` from a scratch load) show every field of the server's answer to
`PUT …/document` (`DocumentLoadResponse` in `/openapi.json`) that the server set, leaving out
null, an empty text and an empty list, and except `report`, which each tool reshapes (its
diagnostics, failed commands, `proof_open`). The load's own value wins over a field of the same
name the tool reads from the report: a strict refusal can follow a clean report.

Lifecycle:
| Tool | What it does |
|---|---|
| `isabelle_open(file_path, task_group?, heap_session?, label?)` | Bind a file to a session (auto-acquired on first use with defaults if not called; released same-dependency-key sessions are reused warm — every sync resets via load_document, so dirty reuse is safe); heap context chosen here. The acquire passes the file's own header imports as `theories`, so imports beyond `Main` (Complex_Main, `"HOL-Analysis.Derivative"`, …) resolve — see the theories-at-acquire fix |
| `isabelle_close(file_path, destroy?)` | Release the session and unbind. With `destroy=true` (or `ISABELLE_MCP_LSP_CLOSE_DESTROYS=true`) the session is torn down immediately instead of released warm — the sanctioned way to free a multi-GB session; reopening the file rebinds transparently |
| `isabelle_sync(file_path)` | Force a disk→session sync check (normally implicit) |

Memory (see "Memory protocol" below):
| Tool | What it does |
|---|---|
| `isabelle_list_sessions()` | What this MCP holds for you (your open files + its warm scratch sessions, which every connection shares): idle time, expiry, memory per session (`ref` is display-only) |
| `isabelle_memory_status()` | Server memory state, used/limit, what you hold vs. what others hold (other connections' files included), whether the server would admit a new session (per field) or a build now (`admission`), advice |
| `isabelle_release_idle(max_idle_s?)` | Close idle warm scratch sessions; with `max_idle_s > 0` also release your idle open files, never another connection's (opt-in: next query reloads) |

Read-only (each syncs first):
| Tool | What it does |
|---|---|
| `isabelle_diagnostic_messages(file_path, severity?)` | Per-command errors/warnings with line/col ranges + status (severity filter: `error`/`warning`) |
| `isabelle_goal(file_path, line)` | Goal state before/after the command at `line` |
| `isabelle_command_at_line(file_path, line)` | The command containing `line` (+ range) |
| `isabelle_proof_state(file_path)` | Tip subgoals / proof_finished / pending_qed |
| `isabelle_source(file_path)` | The source as the prover sees it |
| `isabelle_query(file_path, command)` | One read-only query command — `thm`, `term`, `prop`, `typ`, `prf`, `find_theorems`, `find_consts`, `find_*`, any `print_*` (guarded server-side; ML/IO rejected); `find_theorems` and `find_consts` run as Isabelle's own query operations (no edit, so also during a fill job's first pass) |
| `isabelle_local_facts(file_path)` / `isabelle_global_facts(file_path, limit?)` | Isabelle's `theorems` print as one block (in a proof the local facts under "local facts:", outside one the last command's theorems under "theorems:") vs theory-level facts |
| `isabelle_hover_info(file_path, line, column)` | Entity kind + type/statement |
| `isabelle_definition(file_path, line, column)` | Def positions: file targets (heap/distribution sources) or in-node line ranges (entities defined in the file itself) |
| `isabelle_sledgehammer(file_path, line?, subgoal?, timeout_s?)` | Tip goal (no `line`) or positioned at `line` (+subgoal); paste only from `suggestions` / `results`: a proof in `rests_on_sorry` (`{method, lemmas, reason}`) has an own theorem that, in Isabelle's record, rests on a theorem still containing `sorry` (`lemmas`), or that could not be checked (`reason` says why: a fact the proof uses failed, or its replay did not close its subgoal), and is never offered |
| `isabelle_fill_sorries(file_path, timeout_s?, max_total_s?, patience_s?, try0_s?, nitpick_s?, isar?, split?, parallel?)` | The server attacks every `sorry` of the file in stages (one job per file): try0 (`try0_s`, 5) -> nitpick on failure (`nitpick_s`, 10; outcome `false` with the counterexample) -> sledgehammer (`timeout_s` per sorry) -> isar retry (`isar`) -> intro-split with a second pass on the leaves (`split`); `parallel` siblings share the work; `max_total_s` per job. Returns `patched_text` + per-sorry rows (`stage`, `goal`, `shape`, `split {k, proved}`, `nitpick`, `method`), `stages`, ETA and queue position, all text in `\<name>` notation when the server's `ISABELLE_ASCII_OUTPUT` is on (the default; the agent writes that notation, so filler lines compare byte-for-byte); after `patience_s` (default 240) it returns the partial state with `continuing: true` while the job keeps running server-side, its unreached sorries `pending` (`skipped` is final and carries its reason); `stopping: true` (ETA 0) while a cancel, a release or a close stops the job and its last step still runs: it is ending, so do not resubmit or cancel again, poll `isabelle_fill_status` until it is over; each proof found is checked at its place by Isabelle's record of its own closed theorem: one that rests on a theorem still containing `sorry` is never used (`rests_on_sorry`, `rests_on` names those theorems), nor one whose record cannot be read (`error`, "could not be read"); no row waits on another. When the job ends the server loads `patched_text` once (`final_check: {status, cause, loads, reason, document_holds_patched_text, note}`): a row that load accepted reads `confirmed: true`, one it rejected `confirmed: false` (dropped from `patched_text`, Isabelle's error in its reason), and `confirmed: null` means no final load ran. That load gives each lemma Isabelle's verdict (`lemmas: [{name, line, verdict, cause, rests_on, sorry_lines, oracles, error}]`: `proved`, `rests_on_sorry` with the sorried theorems and the lines of a `sorry` left in its text, or `cannot_be_read` with its `cause`: `failed_proof` with Isabelle's error, `unnamed`, or `read_failed`; rows and lemmas name any other oracle, e.g. `eval`, in `oracles`); `lemmas` is null when no final load ran. `stopped_by` says who stopped the job and `final_check.cause` why the final load did not run or confirm; each row and leaf says whether it was `tried` and what cut its work (`cut_by`). The advice reads only these fields (see below): it names each lemma's verdict and what it still rests on, after `memory_error` it does not advise a new job (whether one helps is unknown), `max_total_s` the budget (call again, or a larger `max_total_s`), and a server older than the row fields gets a neutral line |
| `isabelle_fill_status(file_path)` / `isabelle_fill_cancel(file_path)` | Collect a continuing job (same result shape; polling keeps the session alive) / stop it (the step in flight ends within its own budget; proofs found so far stay in `patched_text`) |
| `isabelle_checkpoint(file_path)` / `isabelle_restore(file_path, checkpoint_id)` / `isabelle_rollback(file_path)` | Snapshot machinery on the file session |
| `isabelle_history(file_path)` / `isabelle_last_report(file_path)` | Command history / retained last report |

Scratch execution (never touch the file session; warm pool keyed by
task_group/heap/imports/field, `ISABELLE_MCP_LSP_SCRATCH_POOL_SIZE`):
| Tool | What it does |
|---|---|
| `isabelle_multi_attempt(file_path, line, candidates, timeout?)` | File prefix before `line` + each candidate, verified concurrently on scratch sessions (bounded by `ISABELLE_MCP_LSP_MAX_PARALLEL`); per-candidate success/proof_open/failed commands (candidate-relative lines) |
| `isabelle_run_code(chunk, imports?, task_group?, heap_session?, timeout?)` | Independent snippet on a scratch session (own `theory` header or body of a scratch theory importing `imports`, default Main) |

Heap pool:
| Tool | What it does |
|---|---|
| `isabelle_build_heap(task_group, project, session_name?)` | `isabelle build -b` the project's top-level .thy files into a verified heap (long-running) |
| `isabelle_heap_status(task_group?, project?)` | With both args: the full manifest (file hashes, ROOT text, fingerprint, log tail). Otherwise: pool listing **plus `available_heaps`** — every base session image on disk (HOL-Analysis, distribution heaps, pool-built), so you can see what sessions can start from before naming `heap_session`/`field` anywhere |

Server endpoints the agent may also want (REST, same server the MCP wraps):
`GET /api/v1/heaps/available` (the raw `available_heaps` listing) and
`POST /api/v1/parse_theory_header {text}` → `{theory_name, imports, keywords,
abbrevs, suggested_field}` — the header as Isabelle's own `Thy_Header` reads it
in the server's gateway (a header Isabelle cannot read: 422 `header_unreadable`
with Isabelle's error); use it instead of a local regex (client wrapper:
`async_client.parse_theory_header`). The MCP treats `header_unreadable` as a
header that names no import: the file's load then answers Isabelle's error.

## Configuration (`ISABELLE_MCP_LSP_*` env vars)

The settings are a pydantic-settings model (`config.py`), read once at the start; a bad value stops it with pydantic's error naming the variable (`mcp_servers/README.md`, Configuration).

| Var | Default | Meaning |
|---|---|---|
| `..._SERVER_URL` | `http://localhost:8000` | Isabelle Pool Server (`..._GYM_URL`, the old name, is still read) |
| `..._FIELD` / `..._TASK_GROUP` | `HOL` / `default` | session image bindings and scratch sessions start on / default heap task group |
| `..._FIELD_FROM_IMPORTS` | false | start on the image the server's header read suggests for the file's dotted imports (`suggested_field`: by Isabelle's session graph, the named session whose build ancestors include the others, else the first named) instead of `..._FIELD`; an image the server lacks is built on first use, so prebuild the big ones |
| `..._HTTP_TIMEOUT` | 600 | httpx timeout (s) |
| `..._LOAD_TIMEOUT` | 120 | load_document sync budget (s) |
| `..._ATTEMPT_TIMEOUT` | 180 | per-candidate/run_code budget (s) |
| `..._MAX_PARALLEL` | 4 | multi_attempt fan-out cap |
| `..._SCRATCH_POOL_SIZE` | 4 | warm scratch sessions per context |
| `..._CLOSE_DESTROYS` | false | `isabelle_close` destroys (teardown) instead of warm-releasing |
| `..._IDLE_RELEASE_S` | 0 (off) | when set: a connection with no tool call for this long has its file sessions released (as when its MCP session ends); its next call says so in `mcp_note` and starts fresh; `0` disables |
| `..._FILL_TIMEOUT_S` / `..._FILL_MAX_TOTAL_S` | 30 / 600 | fill_sorries: sledgehammer budget per `sorry` / wall budget per job (server defaults `ISABELLE_FILL_*`) |
| `..._FILL_PATIENCE_S` / `..._FILL_POLL_S` | 240 / 3 | how long `isabelle_fill_sorries` waits before returning `continuing: true` (keep ≤ the MCP client's tool timeout − 60) / poll interval |
| `..._TRANSPORT` | `stdio` | `stdio` or `streamable-http` |
| `..._HOST` / `..._PORT` | `127.0.0.1` / `8849` | streamable-http bind |

## Run

```bash
pip install -e ".[mcp]" -e ./client   # from the repo root: MCP SDK (mcp<2) + the async client
PYTHONPATH=. python -m mcp_servers.lsp.app                                   # stdio
ISABELLE_MCP_LSP_TRANSPORT=streamable-http PYTHONPATH=. python -m mcp_servers.lsp.app   # HTTP on :8849
```

## Notes / deferrals (v1)

- Header imports must be qualified heap names for heap-backed files
  (`imports "MySession.Bar"`); bare project-relative names fail the header gate
  (server-side normalization is a documented deferral).
- Scratch sessions are held leased for reuse. Under stdio the MCP closes them when its process
  ends (stdin EOF or SIGTERM; see "When a connection ends"); a scratch session still busy past
  that grace, or one held by an MCP that was killed (SIGKILL, a crash), stays leased until the
  server's lease reaper (`ISABELLE_MAX_LEASE_AGE`, 7200 s after its last use). Under streamable
  HTTP they stay warm while the process lives (`isabelle_release_idle()` closes them), and the
  app's shutdown closes them (uvicorn runs it once the open HTTP connections have closed; a
  forced exit, a second Ctrl-C, skips it).
- No completions / code actions / widgets yet.

## Module layout

`server.py` is the import point for the shared objects (`mcp`, `pool`, `TOOLS`, the `tool` /
`synced_tool` decorators); `app.py` holds the file/scratch/heap tools and `main()`,
`memory_tools.py` the memory tools, `fill_tools.py` the fill_sorries tools. `pool.py` holds the
file bindings, and `scratch.py` the warm scratch pool (a mixin of `LspPool`). New code imports from `server.py`, not through `app.py`
(which only re-exports for compatibility).

## Memory protocol

The server never evicts a leased session (bindings and scratch sessions are leased — they are
this MCP's to release) and never words advice; it reports **facts**: every 503 body has an
`error` key (`memory_pressure` with the numbers and the sessions involved, `pool_full`,
`gateway_unavailable`), every response carries `X-Memory-State` (ok / warning / critical), and
`GET /api/v1/memory` lists every session's expiry and attributed memory. This server keeps a
**registry** of what it holds (session id and lease stay private; the agent sees a display-only
`ref`), turns a memory 503 into `{"error": "memory_pressure", "your_sessions": [...],
"others": {...}, "advice": [...]}`, and while the server is at warning/critical attaches a
`memory_reminder` to results and closes its idle warm scratch sessions first. Each of these mechanisms, with its rule and its reason, is stated in [docs/MEMORY.md](../../docs/MEMORY.md) §14, the one source for memory designs. Advice, in order:
release what you hold but do not use (`isabelle_release_idle()`, `isabelle_close(file,
destroy=true)`), and — when the memory is held by other clients, builds, or external pressure —
stop and tell the user. The memory answers say `retry: unknown` (owner decision M3): the server
cannot tell whether a retry helps, gives no `retry_after_s`, and the MCP names no time of its
own; decide from the facts. A call whose prover ran out of memory answers `memory_pressure` with
`state: rolled_back` (a file load: `reset`); the error is that call's own, no other session's
work stops. `state` is what the call left, `memory_state` the tier; the first advice line follows it: `discarded` (the prover died of memory by its records, Poly/ML's own out-of-store exit or a kill by signal 9 while the kernel's OOM-kill count rose: the session is gone, the MCP drops it, and the next call opens the file, or takes a scratch session, anew), `unknown`, and `unchanged` (nothing ran). Each memory answer (the 503 `memory_pressure`; 409 `bigstep_busy` for its memory check; 409 `heap_busy`) also says which memory ran out, `memory_scope`: `prover_cap` (this call's own prover reached its ML heap cap while the server had room: the same text fails again, so change it or split it; the advice then names no release), `container` (the server as a whole ran out: the call may work once memory frees; read `isabelle_memory_status()` first), or `unknown`. It carries the prover's last probe (`heap_mb`, `rss_mb`, `probe_age_s`, each may be null) and `check`, which names `isabelle_memory_status()`. That tool shows the server's `admission` (would it admit a new session for each field, or a build, on its reading now, and why not: `pool_full`, `host_floor` or `memory`), as facts. `admission` is about a new session or a build only: a call on a session you hold is never refused for memory, except a Sledgehammer call, which starts no solver while memory is critical (503 `memory_pressure`), and no fact says that the call's text fits in memory. Nothing names a time to wait.
`failures_in_a_row` counts the refusals in a row (also those a tool answers itself, such as a
`multi_attempt` candidate's), and from the second the advice says to stop and tell the user. Knobs: `ISABELLE_MCP_LSP_SCRATCH_IDLE_S`
(default 300 s, warm scratch TTL) and `ISABELLE_MCP_LSP_ADVICE_IDLE_S` (default 120 s).

### Sledgehammer on `sorry`s (fill_sorries)

Instead of calling `isabelle_sledgehammer` goal by goal, the agent writes the proof with
`sorry` at every goal it cannot close and calls `isabelle_fill_sorries(file_path)`: the server
locates the `sorry` commands, runs sledgehammer on each one (`max_proofs=1`, one step at a time
per file) and the tool returns `patched_text` with every proved `sorry` replaced (a `by …`
answer verbatim; several single-method answers for a multi-subgoal `sorry` as an `apply` chain
+ `done`), the per-sorry outcomes and the lines still `sorry`. The agent writes the text to the
file and verifies with `isabelle_diagnostic_messages`. The server caps the sledgehammers it runs
at a fixed count (`ISABELLE_MAX_CONCURRENT_SLEDGEHAMMER`), whatever the memory tier; no new
solver starts while memory is critical: a job's step is then **parked** (`parked: true`,
`parked_reason: critical`) until a fresh reading is below critical, and an interactive
sledgehammer is refused (503 `memory_pressure`) — and reports a deterministic ETA
(`eta_s.typical` = remaining × 6 s, `eta_s.worst` = remaining × (`timeout_s` + 30) + queue wait)
and the job's `queue_position` (−1 = not queued). The tool waits `ISABELLE_MCP_LSP_FILL_PATIENCE_S`
(240 s; keep it ≤ the MCP client's tool timeout − 60) and then returns the partial state with
`continuing: true`; the job keeps running server-side until `max_total_s` —
`isabelle_fill_status(file_path)` collects it (each poll counts as activity on the session) and
`isabelle_fill_cancel(file_path)` stops it. While a step runs, other tools on the same file
answer `busy`. The job owns the file's session until it is over: a tool on the unchanged file
loads nothing meanwhile, and once the job is over (collected, cancelled, or ended while nobody
polled; the next tool asks the server) the next tool loads the file again, since the job's
split pass leaves its own text in the session. While the split pass or the final check of `patched_text` runs (the status says
`pass` 2) the session holds that text, not the file: every tool that reads the file's session
(goal, command at line, source, proof state, query, facts, hover, definition, sledgehammer,
checkpoint, history, last report) answers `fill_in_flight` (`state: unchanged`, `retry:
after_seconds`; its `detail` names the final check once the status shows one, else the split
pass) and shows nothing of it; `isabelle_diagnostic_messages` (the file's own last
report) and `isabelle_multi_attempt` (scratch sessions) still answer. A read during the job is
shown only when the job's status says pass 1 before and after it, so a split pass that starts
during the read is never shown as the file; a job that ends during the read answers
`fill_ended_during_call` (`state: unchanged`, `retry: safe`; nothing shown, not repeated: the
next call loads the file and reads it). A job the server stopped ends `status: "error"` and keeps
its results. Every row and split leaf says whether the job `tried` it and which end word cut some
of its work (`cut_by`: the row untried, an untried leaf or a skipped isar retry; for example
`max_total_s`, `memory_error`, `cancel`; null when nothing did). The advice lists the rows never tried as not tried (not as
"prove by hand"); a cancelled job's "not tried" line names only those, and the budget's line only
the rows `max_total_s` cut ("call again", a larger `max_total_s`). The advice reads all this from
the server's fields only, never from the words of `error` or `reason`: `stopped_by` (null when the job ended by itself, else
`memory_error`, `cancel`, `release`, `close`, `reap`, `session_lost`) and `final_check.cause`
(null when the final load ran, else a word such as `max_total_s`,
`memory_error`, `release`, `close`, `reap` or `session_lost`). After a memory error
(`stopped_by`, `final_check.cause`, or a row's or leaf's `cut_by` says `memory_error`) it does
not tell you to resubmit, also on the budget's line: whether a new job helps is unknown, so you
decide from the memory facts; the same holds for the lemmas the final load did not check after a
memory error. Which memory ran out (`memory_scope`, set when a memory end stopped the job) is
worded as the job's own work, never as the poll's: `prover_cap` (a prover of the job reached its
own heap cap in a step on one sorry, or in a load of the whole text: change or split that
sorry's goal, or the theory, before a new job tries it; no release advice), `container` (the
server as a whole ran out: the work may succeed once memory frees; read
`isabelle_memory_status()` first), `gateway` (every session on it ended); which work it was is
read from `split_end.cause` and `final_check` (`cause`, `loads`). `max_total_s` is worded as the job's budget. A server older than the row fields gets a neutral line
(read the reason and the error, and decide). A row whose proof rests on a sorried theorem
(`rests_on_sorry`) gets "prove those first", naming its `rests_on`; a row the final load rejected
(`confirmed: false`) is "prove by hand". Each lemma's verdict gets its own line: `rests_on_sorry`
names the sorried theorems and the lines of a `sorry` left in its text, `cannot_be_read` gives
Isabelle's error, and `lemmas: null` says the lemmas were not checked and why (the final load's
cause). What Isabelle's records cannot show is listed once, in `client/fill_limits.py`
(`FILL_CHECK_LIMITS`); the tool's description is generated from that list. A
scratch call's lost session (`discarded`, `session_gone`) says that your next scratch call takes a
fresh scratch session. The ATP processes a step spawns are attributed to the file's session as
`sledgehammer_mb` (the server's `/api/v1/memory` rows; `isabelle_list_sessions` shows it once a
refresh has merged the rows, and `isabelle_memory_status` counts what other clients' running
sledgehammers hold).

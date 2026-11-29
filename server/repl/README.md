# server/repl — the Isabelle REPL backend

This directory is an **Isabelle system component** (registered by `Admin/init`, which the
container entrypoint runs on every start) containing the Scala/ML layer that the FastAPI
server drives. It is launched only by the server — there is no user-facing CLI.

```
server/app (Python)  ──Py4J──▶  one shared gateway JVM (gateway/repl_backend_gateway.scala)
                                  └─ one ReplBackend per session ──▶ Isabelle/PIDE session
                                        └─ Query_Operations in src/ml/IPS_*.ML (overlays)
```

| Path | What it is |
|---|---|
| `src/main/scala/repl/` | The backend, `package repl`, in folders by function (Isabelle needs only that `etc/build.props` lists every path). `gateway/`: `repl_backend_gateway.scala` is the Py4J entry point (the tagged backend factory and the reaper), `repl_backend.scala` the per-session backend class, `repl_settings.scala` the settings message, `repl_output.scala` / `json_reports.scala` the results. `prover/`: `session_manager.scala` starts Isabelle sessions (reads `ISABELLE_PARALLEL_PROOFS`) and keeps each in its own map, `prover_sessions.scala` (Isabelle's `Session_Start` / `Session_Stop` server commands, called directly: no `isabelle server`), `session_teardown.scala`. `document/`: `repl_session.scala` owns the PIDE document (edits, checkpoints); `document_utils.scala` has `overlay_query` and the wall-bounded `settled_node_snapshot`; `edit_utils.scala` maps spliff diffs to sequential PIDE edits; `thy_*.scala` parse and track theory status; `backend_{lifecycle,chunk_ops,file_ops}.scala` are the per-session operations. `queries/`: `backend_probes.scala`, `find_query.scala` (a `find_theorems` / `find_consts` command as the arguments of Isabelle's query operation). `build/`: the component's Isabelle tools, each a fixed-argument call of an Isabelle function without the user's preferences file: `ips_process_theories.scala` (big-step's build, Isabelle's `process_theories`), `ips_build_heap.scala` (the heap pool's build, Isabelle's `Build.build`), `ips_global_theories.scala`; `ips_build_tools.scala` registers them. `memory/`: `heap_watch.scala` (each prover's heap from Isabelle's statistics stream, its pid asked once at start). |
| `src/ml/` | The ML side, one file per function, loaded by every session in `thys/init.thy`'s order: `IPS_Strict.ML` (the strict mode's checks; big-step embeds it in its check theory, so it registers nothing), `IPS_Text.ML` (shared text helpers), `IPS_Sorry_Check.ML` (`fill_check`, `fact_records`), `IPS_State_Queries.ML` (`isabelle_pool_server_goals` / `in_proof` / `global_facts`; the state and the local facts are Isabelle's own `print_state` and `print_operation` "theorems"), `IPS_Sledgehammer.ML` (`sledgehammer` / `sledgehammer_fill`), `IPS_Fill_Probe.ML` (`fill_probe`), `IPS_Prover_Pid.ML` (the pid's protocol command), `IPS_Strict_Queries.ML` (`strict_before` / `strict_after`). The `Query_Operation`s run as PIDE overlays on a host command — no document edits, no ML→Scala channels. Each registration is at the top level, after its file's structure, beside the code it calls, on purpose. |
| `server/app/gateway/` (Python, outside this component) | `repl_backend_gateway.py` spawns the JVM (`isabelle scala`), owns the Py4J bridge (a fresh auth token per start, written with IPS's `ISABELLE_*` settings as one JSON line to the JVM's stdin and read by `Repl_Settings`; the JVM refuses to start without one and rejects connections without it, REPL-28, REPL-34; the JVM's environment holds only `HOME`, `PATH`, `USER`/`LOGNAME` and the gateway marker), redirects JVM output to `logs/gateway-jvm.log`; `thy_init.py` generates wrapper theories for import sets; `server/app/core/process_tree.py` reads process trees. |
| `thys/` | `init.thy`, the template of every theory a session starts on and the one list of the ML files (`thy_init.py` fills it); the generated wrapper `.thy` files and the default theory `IsabelleREPL.thy` (a session with no imports; `HOL.Main`), both untracked. The server creates and replaces these files at session creates (a replaced file is a new file, through `os.replace`), so the server's account must be able to write the folder itself, not only the files. |
| `Admin/` | `init` (component registration — the fix for ISSUES_ARCHIVE.md Bug 7; a fast no-op once done), `ensure_settings.sh` (ML heap cap + JVM GC logging in the user settings; shared with `deploy/native_setup.sh`), `container_entrypoint.sh` (init → settings → `exec`s the API server), `etc/`, admin Scala tools. |
| `etc/` | Isabelle component settings/options for this directory. |
| `etc/build.props` | Isabelle component build description: `isabelle scala_build` compiles `src/main/scala/repl/` into `lib/repl.jar` (Py4J/spliff come from the registered contribs), and registers the tools `isabelle ips_process_theories` (big-step: Isabelle's `process_theories`, the theories as its private `Draft` session), `isabelle ips_build_heap` (the heap pool: Isabelle's `Build.build` of one session with its heap; `-n` only checks that it is current) and `isabelle ips_global_theories`, all without the user's preferences file (REPL-33). The jar must exist before the first big-step or heap build: the gateway's start builds it, `native_setup.sh` and the Dockerfile build it eagerly; without it a build fails with `Unknown Isabelle tool: "ips_process_theories"`. `build.gradle` / `gradlew` are kept for IDE import (Metals/IntelliJ) only. |

## Build

```bash
isabelle scala_build     # compiles lib/repl.jar with Isabelle's bundled JDK; no Gradle, no system JDK
```

`isabelle scala` runs `scala_build` implicitly, so the gateway start rebuilds a stale jar on
its own; running it by hand just surfaces compile errors earlier. Restart the server after
Scala changes (the gateway JVM loads the jar at spawn).

## Where the behaviour is documented

- Design rationale (why overlays, why one JVM, why wall budgets): `docs/DESIGN_CHOICES.md` §1.
- Bugs and their regression tests: `docs/ISSUES_ARCHIVE.md`, the resolved ones (Bugs 9, 11, 14, 15, 18,
  22 are backend-side); the open ones in `docs/ISSUES.md`.
- The backend's key files, one by one, and the whole tree: `docs/ARCHITECTURE.md`.
- Environment knobs read on the Scala side: `ISABELLE_PARALLEL_PROOFS`, `ISABELLE_REPL_SETTLE_TIMEOUT`,
  `ISABELLE_REPL_SUBGOALS_TIMEOUT`, `ISABELLE_REPL_LOCAL_FACTS_TIMEOUT`, `ISABELLE_REPL_GLOBAL_FACTS_TIMEOUT_MINUTES`
  (every setting with its description and default: `.env.example`, generated from
  `server/app/core/config.py`).

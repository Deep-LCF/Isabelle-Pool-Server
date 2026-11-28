# Moved paths (the restructure, 2026-11-25)

The records in `docs/ISSUES.md` and `claude-work/` name files by the paths they had then. File
names stayed; this table gives each old path its new place. Phase 0 and phase 1 part 1 (branch
`restructure-phase01`): every component moved into a package of its own under `server/app/`,
except the session pool and memory. Memory moved with the memory design (B) (restructure step 9,
branch `memory-round`); the session pool moved in step 10 (branch `restructure-steps-10-11`), and
`server/app/services/` is gone; step 11 folded `server/app/dependencies.py` into the HTTP layer and
split `API_models.py` by route module.

## Python

| Old path | New path |
|---|---|
| `server/app/services/heap_pool.py`, `heap_errors.py` | `server/app/heaps/` |
| `server/app/services/build_verify.py` | `server/app/bigstep/build_verify.py` |
| `server/app/core/input_guards.py` | `server/app/strict/input_guards.py` (the strict text guard); its name and path validators: `server/app/core/validate.py` |
| `server/app/core/diagnostic_guard.py` | `server/app/strict/diagnostic_guard.py` |
| `server/app/services/strict_steps.py`, `strict_check.py` | `server/app/strict/` |
| `server/app/services/fill_checks.py`, `fill_lemmas.py` | `server/app/sorry_check/` (`command_error` moved from `fill_patch.py` into `fill_lemmas.py`) |
| `server/app/services/sledgehammer_slots.py` | `server/app/automation/sledgehammer_slots.py` |
| `server/app/services/sledgehammer_budget.py` | `server/app/core/budgets.py` (with `COVERAGE_TIMEOUT_S`, from `import_coverage.py`, and `SETTLED_CHECK_MS`, from `kept_runs.py`) |
| `server/app/services/success_checker.py`, its sledgehammer half (`SH_*`, `classify_sledgehammer`, `sledgehammer_fields`, `sledgehammer_resting`, `resting_error`, `resting_retry`) | `server/app/automation/sledgehammer_results.py` |
| the `ERROR_KIND_*` words of `success_checker.py` and `backend_waits.py` | `server/app/errors.py` |
| `server/app/services/fill_sorries.py`, `fill_stages.py`, `fill_results.py`, `fill_patch.py`, `fill_splits.py`, `fill_cuts.py`, `fill_ends.py`, `fill_rows.py`, `fill_memory.py`, `fill_final.py` | `server/app/fill/` (`StepResult`, `OUTCOME_*`, `_classify_step` from `fill_sorries.py`: `fill/fill_model.py`; `is_isar_proof` from `fill_stages.py`: `fill/fill_patch.py`) |
| `server/repl/src/python/repl_backend_gateway.py`, `thy_init.py` (with `operation.py`) | `server/app/gateway/` |
| `server/repl/src/python/process_tree.py` | `server/app/core/process_tree.py` |
| `server/app/services/threaded_backend.py`, `backend_waits.py`, `backend_reaper.py` | `server/app/gateway/` |
| `server/app/services/session.py`, `session_ops.py`, `clean_start.py`, `kept_runs.py`, `internal_models.py`, `import_coverage.py`, `theory_parsing.py`, `theory_chunks.py`, `unicode_normaliser.py`, `success_checker.py` (its result half) | `server/app/smallstep/` |
| `server/repl/src/python/isabelle_client.py`, `isabelle_repl.py`; `server/app/api/v1/memory_hooks.py` (a re-export) | removed (phase 0, dead code) |
| `server/app/services/memory_monitor.py`, `memory_plan.py`, `memory_policy.py`, `memory_hooks.py`, `oom_ranking.py`, `safety_net.py`, `atp_attribution.py`, `build_memory.py` | `server/app/memory/` (step 9) |
| `server/app/services/memory_suspension.py` (what stayed of it: a memory error's undo and 503) | `server/app/memory/memory_error.py` (step 9; the suspension removed) |
| `server/app/services/session_memory.py` | `server/app/memory/session_memory.py` (`SessionMemoryMixin` and helpers); its `SessionFillMixin`: `server/app/fill/fill_queries.py`; its `MemoryAwareSession`: `server/app/services/session_class.py` (step 9), then `server/app/sessions/session_class.py` (step 10) |
| `server/app/services/memory_gc.py` | removed (step 9: no GC lever, sub-decision ②) |
| `server/app/services/session_manager.py`, `session_manager_helpers.py`, `reap.py`, `session_class.py` | `server/app/sessions/` (step 10) |
| `discard_dead` and its `ENDED_WHY` table, of `MemoryPolicyMixin` in `server/app/memory/memory_policy.py` | `SessionManagerHelpersMixin` in `server/app/sessions/session_manager_helpers.py` (step 10: the pool's end of a dead session) |
| `server/app/dependencies.py` (`get_session_manager`, `get_heap_pool`) | `server/app/api/v1/deps.py` (step 11) |
| `server/app/api/v1/schemas/API_models.py` | split by route module (step 11), in `server/app/api/v1/schemas/`: `session_models.py` (`SessionCreateRequest`, `SessionAcquireRequest`, `SessionResponse`, `SessionAcquireResponse`), `execution_models.py` (`CommandRequest`, `EnterTheoryRequest`, `DocumentLoadRequest`, `DocumentLoadResponse`, `OracleRow`, `FailedProofRow`, `CommandResponse`, `CommandMessage`, `CommandStatus`, `ChunkVerifyRequest`, `ChunkVerifyResponse`, `BigStepTheoryRequest`, `ParseTheoryHeaderRequest`, `ParseTheoryHeaderResponse`, and the shared descriptions `_USED_SORRY`, `_FAILED_PROOFS`, `_ORACLES`, `_ML_MODE`, `PROVER_*`), `inspection_models.py` (`ProofStateResponse`, `FactsResponse`, `DiagnosticRequest`, `DiagnosticResponse`), `positional_models.py` (`Position`, `CommandRange`, `LocatedCommand`, `CommandAtLineResponse`, `GoalsResponse`, `HoverResponse`, `DefinitionTarget`, `DefinitionResponse`), `checkpoint_models.py` (`StateCheckpoint`); its validators `_opt_safe_name`, `_opt_project`, `_opt_imports`, `_opt_theory_name`: `field_validators.py` (`opt_safe_name`, ...); its re-exports of the heap and sledgehammer models removed (they are in `heap_models.py`, `automation_models.py`) |

## Python: members moved to components (phase 2, branch `restructure-phase2`)

Phase 2 replaced the mixins by components held by their host (CLAUDE.md, "Code organisation":
composition, not mixins). File names stayed; a moved member keeps its name unless the table says
otherwise, and is reached through its component.

| Old | New |
|---|---|
| `BackendReaperMixin` (`server/app/gateway/backend_reaper.py`): `create_tracked_backend`, `abandon_backend`, `abandon_backend_soon`, `close_unregistered_soon`, `reap_orphan_backends`, `REAP_CALL_TIMEOUT_S` | `BackendReaper`, `SessionManager.reaper` (`begin_backend_create`, `end_backend_create` stay pool methods, with `creating`, `live_tags`) |
| `AtpAttributionMixin` (`server/app/memory/atp_attribution.py`): `sample_sledgehammer_rss`, `track_sledgehammer` | `AtpAttribution`, `SessionManager.atp` |
| `MemoryPolicyMixin` (`server/app/memory/memory_policy.py`): `memory_facts`, `admission_facts`, `admits_build`, `sample_sessions_rss`, `rss_totals`, `builds_in_flight`, `create_refused`, `log_capacity_warnings`, `require_memory_for_build`, `build_admit`, `_admission_executor`; the manager's `relief_lock`; `memory_plan`'s `_create_turn`; `memory_error._oom_rose` and the manager's `_oom_kills_seen` | `MemoryPolicy`, `SessionManager.memory_policy` (`relief_lock`, `create_lock()`, `oom_rose()`, `oom_kills_seen`); the hosts' Protocols: `server/app/memory/memory_host.py` |
| `FillJobMixin` (`server/app/fill/fill_sorries.py`): `fill_job`, `start_fill`, `cancel_job`, `forget_job`, `mark_job_memory_error`, `cancel_job_nowait`, `queue_wait_s`, `fill_status`, `_run_fill`, `_end_fill`, `_close_job`, `_run_split_pass`, `_run_step`; `_fill_jobs` | `FillJobs`, `SessionManager.fill` (`_jobs`); its host: `FillHost` |
| `SessionManagerHelpersMixin` (`server/app/sessions/session_manager_helpers.py`, removed): `sweep_interval`, `cleanup_idle_sessions`, `_stop_overdue_kept_runs`, `cleanup_once`, `start_cleanup_task`; the manager's `_cleanup_task` | `Sweep` (`server/app/sessions/sweep.py`), `SessionManager.sweep`: `interval`, `run`, `_stop_overdue_kept_runs`, `cleanup_once`, `start`, `stop` (`_task`) |
| `SessionManagerHelpersMixin`: `_ensure_gateway`, `create_raw_backend`, `gateway_alive`, `_recover_gateway_locked`, `_ALIVE_PROBE_CACHE_S`, `_alive_probe`, `_alive_probe_ts`; `_gateway_lock`, `_factory_call` | `GatewayLife` (`server/app/sessions/gateway_life.py`), `SessionManager.gateway_life`: `ensure`, `create_raw_backend`, `alive`, `recover_locked` |
| `SessionManagerHelpersMixin`: `note_ended`, `pop_ended_locked`, `missing`, `discard_dead`, `ENDED_WHY`, `start_failed`, `_where`, the normalizers, `build_dependency_key`, `_build_wrapper_theory_name`, `list_sessions`, `get_lru_info`; `_relieve_memory_pressure` | `SessionManager` itself (`server/app/sessions/session_manager.py`); `_relieve_memory_pressure` removed (the sweep calls `memory_plan.relieve_unless_running`) |
| `SessionFillMixin` (`server/app/fill/fill_queries.py`): `sledgehammer_at_command`, `fill_probe_at_command`, `fill_check_at_command`, `fact_records` | `FillQueries`, `MemoryAwareSession.fill_queries` (each a `_Isabelle_Session.backend_call`) |
| `SessionMemoryMixin` (`server/app/memory/session_memory.py`): the prover's fields (`ml_pid` … `prover_end_state`) and methods (`record_pid` … `memory_fields`); `forget_prover`; `_init_memory` | `ProverMemory`, `MemoryAwareSession.prover` (`forget`; `__init__`) |
| `ScratchPoolMixin` (`mcp_servers/lsp/scratch.py`): `scratch_key`, `acquire_scratch`, `scratch_session`, `with_scratch`, `release_scratch`, `retire_idle_scratch`, `drop_scratch`, `end_scratch` and their state | `ScratchPool`, `LspPool.scratch`; its host: `ScratchHost` |
| `GymClientMixin` (`mcp_servers/common/client.py`) | `GymPool`, the base class of `LspPool` and `SessionPool` |

## Scala (`server/repl/src/main/scala/repl/`, `package repl` kept)

| Old file | New folder |
|---|---|
| `repl_backend_gateway.scala`, `repl_settings.scala`, `repl_backend.scala`, `repl_output.scala`, `json_reports.scala` | `gateway/` |
| `session_manager.scala`, `server_utils.scala`, `session_teardown.scala` | `prover/` (`server_utils.scala` became `prover/prover_sessions.scala` in round 5: no server left) |
| `repl_session.scala`, `edit_utils.scala`, `thy_info.scala`, `thy_status.scala`, `thy_parsing.scala`, `document_utils.scala`, `backend_lifecycle.scala`, `backend_chunk_ops.scala`, `backend_file_ops.scala` | `document/` |
| `backend_probes.scala` | `queries/` |
| `ips_build.scala`, `ips_global_theories.scala` | `build/` |
| `jvm_memory.scala` | `memory/`, then removed (step 9: no JVM step, sub-decision ②) |
| `vector_env.scala` | removed (phase 0, dead code) |

## ML and theories (`server/repl/`, restructure step 13, branch `restructure-step13`)

| Old | New |
|---|---|
| `src/ml/REPL.ML`, structure `Repl` | split by function, each structure named after its file: `src/ml/IPS_Text.ML` (`clean_string`, `sendback_texts`, `outcome_lines`), `IPS_Sorry_Check.ML` (`fill_check`, `checked_methods`, `checked_outcome_lines`, `fact_records`, `goal_names`, `sorry_fact_override`, and the sorry check's own `local_facts thy ctxt`; the queries `fill_check`, `fact_records`), `IPS_State_Queries.ML` (`open_subgoals`, `local_facts state`, `global_facts`, `proof_state`; the queries `goals`, `in_proof`, `local_facts`, `global_facts`, `state`), `IPS_Sledgehammer.ML` (`sledgehammer_results`, `sledgehammer_fill`; the queries `sledgehammer`, `sledgehammer_fill`), `IPS_Fill_Probe.ML` (`fill_probe`; its query), `IPS_Prover_Pid.ML` (`ml_pid`; the protocol command `isabelle_pool_server.ml_pid`), `IPS_Strict_Queries.ML` (the queries `strict_before`, `strict_after`) |
| `thys/IsabelleREPL.thy` (tracked) | generated from `thys/init.thy` by `ThyInit.gen_default` (`server/app/gateway/thy_init.py`, `DEFAULT_THEORY`, `DEFAULT_IMPORTS`), same name and path, untracked |
| the ML lists of `IsabelleREPL.thy` and `tests/ml_harness/Sorry_Check_Harness.thy` | `thys/init.thy` only (the harness: `tests/ml_harness/ml_template.py`) |
| the record's pin `# REPL.ML sha256 …` (`tests/fixtures/sorry_check_record.txt`) | `# sha256 IsabelleREPL.thy=<sha> <file>=<sha> …`: the default theory the harness stages from `init.thy`, then every file `init.thy` loads, in its order |

## The evaluation (round E, branch `round-e-evaluation-out`)

The evaluation moved to a repository of its own with its history,
[Isabelle-Pool-Server-Evaluation-Tools](https://github.com/FullBackward/Isabelle-Pool-Server-Evaluation-Tools) (cloned beside this one); its paths there are the same as here.

| Old | New |
|---|---|
| `evaluation/` (scripts, results, `MCP-comparison/`, `memory_scaling/`, `training_metrics/`, `runs_analysis.ipynb`, `Server_Concurrency.thy`) | the evaluation repository, same paths; its untracked data (corpora, runs, results) stays in a checkout's `evaluation/`, ignored |
| `tests/eval_runner_world.py`, `tests/test_memscale_*.py`, `tests/test_trainmetrics_*.py`, `tests/test_round2_*eval*.py`, `tests/test_round2_decisions_eval.py`, `tests/test_isolation_round2_arbiter.py`, `tests/test_mcp_comparison_fixes.py`, `tests/test_lsp_runner.py`, `tests/test_theory_splitter.py` | the evaluation repository's `tests/`, same names |
| the evaluation tests of `tests/test_full_operation_fixes.py`, `test_isolation_round.py`, `test_premerge_fixes.py`, `test_import_order.py`, `test_srv32_mode.py`, `test_dependency_rules.py` | the evaluation repository's files of the same names; the server tests stay here |
| the `eval` extra of `pyproject.toml` | the evaluation repository's `pyproject.toml` |

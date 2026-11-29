# Moved paths (the restructure, 2026-11-25; the unit tests, 2026-11-28)

The records in `docs/ISSUES.md`, `docs/ISSUES_ARCHIVE.md` and `claude-work/` name files by the paths they had then. File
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

## The unit tests (round 8, branch `round8-tests-by-component`)

The unit tests moved into `tests/<component>/` (the server's packages), `tests/mcp/{common,lsp,stepwise}/`,
`tests/client/` and `tests/repo/` (the repository's gates), in files named by the rule they test;
the round files merged into those rule files where their helpers agree. The shared fakes are
`tests/fakes/`. A file that moved whole kept its history (`git mv`). Generated from the move's
maps (`claude-work/2026-11-28-impl-round8-tests-by-component/tools/moved_paths_table.py`): each old
file, the file its tests went to, and how many when they went to several.

| Old file | New file (its tests) |
|---|---|
| `tests/test_backend_protocol_drift.py` | `tests/gateway/test_backend_protocol.py` |
| `tests/test_backend_waits.py` | `tests/gateway/test_backend_waits.py` |
| `tests/test_backend_waits_protocol.py` | `tests/gateway/test_backend_waits.py` |
| `tests/test_bigstep_kill_mcp.py` | `tests/mcp/common/test_memory_advice.py` |
| `tests/test_bigstep_kill_rule.py` | `tests/bigstep/test_bigstep_kill_rule.py` |
| `tests/test_build_tools.py` | `tests/bigstep/test_build_tools.py` |
| `tests/test_caller_contract.py` | `tests/repo/test_caller_contract.py` |
| `tests/test_caller_contract_c2.py` | `tests/sessions/test_ended_sessions.py` (4), `tests/api/test_outcomes.py` (2), `tests/api/test_errors.py` (1), `tests/api/test_request_validation.py` (1), `tests/smallstep/test_document_load.py` (1) |
| `tests/test_caller_contract_c3.py` | `tests/fill/test_fill_ends.py` (2), `tests/fill/test_fill_rows.py` (2), `tests/sessions/test_ended_sessions.py` (1), `tests/smallstep/test_document_load.py` (1) |
| `tests/test_caller_contract_c4.py` | `tests/mcp/common/test_contract_answers.py` |
| `tests/test_checkpoint_restore.py` | `tests/smallstep/test_checkpoints.py` |
| `tests/test_cleanup_offloop.py` | `tests/sessions/test_sweep.py` |
| `tests/test_client_paths.py` | `tests/client/test_client_paths.py` |
| `tests/test_client_verify_chunk_grace.py` | `tests/client/test_client_waits.py` |
| `tests/test_create_pool_bound.py` | `tests/memory/test_pool_bound.py` |
| `tests/test_default_theory.py` | `tests/gateway/test_thy_init.py` |
| `tests/test_dependency_rules.py` | `tests/repo/test_dependency_rules.py` |
| `tests/test_docs_memory.py` | `tests/repo/test_docs_memory.py` |
| `tests/test_document_sync.py` | `tests/smallstep/test_document_sync.py` |
| `tests/test_env_example.py` | `tests/repo/test_env_example.py` |
| `tests/test_fill3_guard.py` | `tests/fill/test_fill_post.py` |
| `tests/test_fill4_lock_before_slot.py` | `tests/automation/test_sledgehammer_slots.py` |
| `tests/test_fill_attribution.py` | `tests/memory/test_atp_attribution.py` |
| `tests/test_fill_c3.py` | `tests/fill/test_fill_stopping.py` |
| `tests/test_fill_d5.py` | `tests/fill/test_fill_post.py` (3), `tests/fill/test_fill_parallel.py` (1) |
| `tests/test_fill_job.py` | `tests/fill/test_fill_job.py` |
| `tests/test_fill_pending.py` | `tests/fill/test_fill_pending_rows.py` |
| `tests/test_fill_routes.py` | `tests/fill/test_fill_routes.py` |
| `tests/test_fill_sorry_check.py` | `tests/fill/test_fill_sorry_check.py` (12), `tests/automation/test_interactive_check.py` (6), `tests/mcp/lsp/test_lsp_fill_advice.py` (1) |
| `tests/test_fill_sorry_fix2.py` | `tests/fill/test_fill_final.py` |
| `tests/test_fill_stage1a.py` | `tests/automation/test_sledgehammer_results.py` (4), `tests/fill/test_fill_queries.py` (3) |
| `tests/test_fill_stages.py` | `tests/fill/test_fill_stages.py` |
| `tests/test_fill_stopping.py` | `tests/fill/test_fill_stopping.py` |
| `tests/test_full_operation_fixes.py` | `tests/fill/test_fill_splits.py` (6), `tests/fill/test_fill_ends.py` (5), `tests/fill/test_fill_parallel.py` (5), `tests/repo/test_live_support.py` (4), `tests/smallstep/test_document_load.py` (3), `tests/sessions/test_clean_start.py` (2), `tests/bigstep/test_bigstep_memory.py` (1), `tests/fill/test_fill_routes.py` (1), `tests/repo/test_deploy_files.py` (1) |
| `tests/test_gateway_heap_leak.py` | `tests/gateway/test_gateway_heap_leak.py` |
| `tests/test_gateway_resilience.py` | `tests/sessions/test_gateway_life.py` |
| `tests/test_gateway_token.py` | `tests/gateway/test_gateway_token.py` |
| `tests/test_gateway_wedge.py` | `tests/sessions/test_gateway_life.py` |
| `tests/test_guard_ratchet.py` | `tests/repo/test_guard_ratchet.py` |
| `tests/test_guard_round3.py` | `tests/strict/test_ml_guard.py` |
| `tests/test_header_answer.py` | `tests/memory/test_prover_death.py` |
| `tests/test_heap_pool.py` | `tests/heaps/test_heap_pool.py` |
| `tests/test_heap_session_key.py` | `tests/heaps/test_heap_session_key.py` |
| `tests/test_host_protocols.py` | `tests/repo/test_host_protocols.py` |
| `tests/test_import_coverage.py` | `tests/smallstep/test_import_coverage.py` |
| `tests/test_import_coverage_live.py` | `tests/smallstep/test_import_coverage_live.py` |
| `tests/test_import_layers.py` | `tests/repo/test_import_layers.py` |
| `tests/test_import_order.py` | `tests/sessions/test_import_order.py` |
| `tests/test_input_guards.py` | `tests/strict/test_input_guards.py` |
| `tests/test_ir20_global_theories.py` | `tests/bigstep/test_global_theories.py` |
| `tests/test_ir23_ir29_poisoned.py` | `tests/gateway/test_poisoned_sessions.py` |
| `tests/test_ir26_admin_console.py` | `tests/api/test_admin_console.py` |
| `tests/test_ir31_slot_wait.py` | `tests/smallstep/test_session_ops.py` (5), `tests/automation/test_sledgehammer_slots.py` (1) |
| `tests/test_ir33_read_waits.py` | `tests/gateway/test_backend_waits.py` |
| `tests/test_ir41_rollback_flag.py` | `tests/smallstep/test_rollback_flag.py` |
| `tests/test_ir42_ir50_ir51.py` | `tests/smallstep/test_step_results.py` (3), `tests/strict/test_strict_steps.py` (1) |
| `tests/test_ir43_parked_dead_prover.py` | `tests/sessions/test_sweep_parked_steps.py` |
| `tests/test_ir60_not_kept_step.py` | `tests/smallstep/test_not_kept_steps.py` |
| `tests/test_ir61_split_reload.py` | `tests/fill/test_strict_split_reload.py` |
| `tests/test_isabelle_env.py` | `tests/core/test_isabelle_env.py` |
| `tests/test_isolation_round.py` | `tests/sessions/test_clean_start.py` (8), `tests/fill/test_fill_isolation.py` (6), `tests/fill/test_fill_in_flight.py` (1) |
| `tests/test_isolation_round2.py` | `tests/fill/test_fill_in_flight.py` |
| `tests/test_isolation_round2_bigstep.py` | `tests/bigstep/test_bigstep_answers.py` |
| `tests/test_isolation_round2_fill.py` | `tests/fill/test_fill_budget.py` (15), `tests/mcp/lsp/test_lsp_fill_advice.py` (1) |
| `tests/test_isolation_round2_mcp.py` | `tests/mcp/common/test_connections.py` |
| `tests/test_isolation_round_bigstep.py` | `tests/bigstep/test_bigstep_verify.py` |
| `tests/test_isolation_round_mcp.py` | `tests/mcp/lsp/test_lsp_connections.py` |
| `tests/test_kept_runs.py` | `tests/smallstep/test_kept_runs.py` |
| `tests/test_kill_build_tree.py` | `tests/bigstep/test_kill_build_tree.py` |
| `tests/test_lease_security.py` | `tests/sessions/test_leases.py` (7), `tests/mcp/lsp/test_lsp_pool.py` (3) |
| `tests/test_load_document_name.py` | `tests/smallstep/test_document_sync.py` |
| `tests/test_mcp_lsp_fill.py` | `tests/mcp/lsp/test_lsp_fill.py` |
| `tests/test_mcp_lsp_fill_fields.py` | `tests/mcp/lsp/test_lsp_fill_fields.py` |
| `tests/test_mcp_lsp_fill_scope.py` | `tests/mcp/lsp/test_lsp_fill_fields.py` |
| `tests/test_mcp_lsp_load_fields.py` | `tests/mcp/lsp/test_lsp_load_fields.py` |
| `tests/test_mcp_lsp_server.py` | `tests/mcp/lsp/test_lsp_pool.py` |
| `tests/test_mcp_registry.py` | `tests/mcp/common/test_registry.py` |
| `tests/test_mcp_settings.py` | `tests/mcp/common/test_settings.py` |
| `tests/test_mcp_stepwise_pool.py` | `tests/mcp/stepwise/test_stepwise_pool.py` |
| `tests/test_mcp_tools_smoke.py` | `tests/mcp/common/test_tools.py` |
| `tests/test_memory_advice.py` | `tests/mcp/common/test_memory_advice.py` |
| `tests/test_memory_api.py` | `tests/memory/test_memory_api.py` |
| `tests/test_memory_batch3.py` | `tests/memory/test_external_pressure.py` (10), `tests/automation/test_sledgehammer_slots.py` (1), `tests/sessions/test_sweep.py` (1) |
| `tests/test_memory_fix_create_cancel.py` | `tests/memory/test_memory_plan.py` |
| `tests/test_memory_fix_gateway_cause.py` | `tests/sessions/test_gateway_cause.py` |
| `tests/test_memory_fix_kept_rules.py` | `tests/memory/test_memory_plan.py` (2), `tests/memory/test_prover_heap.py` (1), `tests/sessions/test_sweep.py` (1) |
| `tests/test_memory_fix_one_relief.py` | `tests/memory/test_memory_plan.py` |
| `tests/test_memory_fix_prover_death.py` | `tests/memory/test_prover_death.py` |
| `tests/test_memory_fix_records_only.py` | `tests/memory/test_records_only.py` |
| `tests/test_memory_fix_slots_refusal.py` | `tests/automation/test_sledgehammer_slots.py` |
| `tests/test_memory_fix_timeout_facts.py` | `tests/memory/test_timeout_facts.py` |
| `tests/test_memory_monitor.py` | `tests/memory/test_memory_monitor.py` |
| `tests/test_memory_policy.py` | `tests/memory/test_memory_policy.py` |
| `tests/test_memory_reset_pid.py` | `tests/memory/test_reset_pid.py` |
| `tests/test_memory_round_admission.py` | `tests/memory/test_memory_plan.py` |
| `tests/test_memory_round_error.py` | `tests/memory/test_memory_error_own_call.py` |
| `tests/test_memory_round_heap.py` | `tests/memory/test_prover_heap.py` |
| `tests/test_memory_round_no_gc.py` | `tests/memory/test_no_gc.py` |
| `tests/test_memory_round_removed.py` | `tests/repo/test_removed_names.py` |
| `tests/test_memory_round_slots.py` | `tests/automation/test_sledgehammer_slots.py` |
| `tests/test_memory_routes.py` | `tests/api/test_memory_routes.py` |
| `tests/test_mixin_declarations.py` | `tests/repo/test_mixin_declarations.py` |
| `tests/test_ml_files.py` | `tests/repo/test_ml_files.py` |
| `tests/test_ml_guard_census.py` | `tests/strict/test_ml_guard.py` |
| `tests/test_no_finding_ids_in_code.py` | `tests/repo/test_no_finding_ids_in_code.py` |
| `tests/test_phase2_phase3_fixes.py` | `tests/mcp/stepwise/test_stepwise_pool.py` (4), `tests/memory/test_memory_monitor.py` (2), `tests/smallstep/test_session_ops.py` (2), `tests/api/test_errors.py` (1), `tests/api/test_request_validation.py` (1) |
| `tests/test_premerge_fixes.py` | `tests/bigstep/test_bigstep_verify.py` (1), `tests/fill/test_fill_parallel.py` (1), `tests/fill/test_fill_splits.py` (1), `tests/repo/test_removed_names.py` (1), `tests/smallstep/test_document_load.py` (1) |
| `tests/test_pristine_load.py` | `tests/smallstep/test_pristine_load.py` |
| `tests/test_process_tree.py` | `tests/core/test_process_tree.py` |
| `tests/test_procfs.py` | `tests/core/test_procfs.py` |
| `tests/test_prover_death_answers.py` | `tests/memory/test_prover_death.py` |
| `tests/test_prover_death_fill.py` | `tests/fill/test_fill_memory.py` |
| `tests/test_prover_death_gateway.py` | `tests/sessions/test_gateway_end.py` |
| `tests/test_prover_death_mcp.py` | `tests/mcp/common/test_memory_facts.py` |
| `tests/test_prover_death_oom_window.py` | `tests/memory/test_kill_rule.py` |
| `tests/test_prover_death_organisation.py` | `tests/memory/test_prover_death.py` |
| `tests/test_prover_death_routes.py` | `tests/memory/test_prover_death_routes.py` |
| `tests/test_prover_death_sweep.py` | `tests/memory/test_prover_death_sweep.py` |
| `tests/test_prover_judge.py` | `tests/memory/test_prover_judge.py` |
| `tests/test_prover_reaping.py` | `tests/gateway/test_prover_reaping.py` |
| `tests/test_prover_records.py` | `tests/memory/test_prover_records.py` |
| `tests/test_prover_reset_start.py` | `tests/memory/test_prover_reset_start.py` |
| `tests/test_prover_sighting.py` | `tests/memory/test_kill_rule.py` |
| `tests/test_query_operations.py` | `tests/smallstep/test_query_operations.py` |
| `tests/test_readonly_mode_server_prep.py` | `tests/smallstep/test_document_load.py` (16), `tests/smallstep/test_positional.py` (8), `tests/smallstep/test_symbols.py` (3) |
| `tests/test_repl11_probe_failure.py` | `tests/smallstep/test_step_results.py` (5), `tests/mcp/stepwise/test_stepwise_pool.py` (1) |
| `tests/test_repl23_poison_and_cap.py` | `tests/gateway/test_backend_waits.py` (4), `tests/gateway/test_poisoning.py` (2) |
| `tests/test_repl25_verdict.py` | `tests/smallstep/test_step_results.py` |
| `tests/test_repl26_header_error.py` | `tests/smallstep/test_step_results.py` |
| `tests/test_repl29_sledgehammer_outcome.py` | `tests/automation/test_sledgehammer_results.py` |
| `tests/test_repl37_reconstruction.py` | `tests/automation/test_sledgehammer_results.py` |
| `tests/test_review_caller_reporting.py` | `tests/api/test_outcomes.py` (15), `tests/sessions/test_clean_start.py` (3) |
| `tests/test_round2_decisions.py` | `tests/api/test_outcomes.py` (5), `tests/bigstep/test_bigstep_answers.py` (3), `tests/heaps/test_heap_pool.py` (2), `tests/memory/test_memory_plan.py` (1) |
| `tests/test_round2_decisions_mcp.py` | `tests/mcp/common/test_connection_lifecycle.py` |
| `tests/test_round2_decisions_memory.py` | `tests/memory/test_memory_errors.py` |
| `tests/test_round2_fixes2_final_pass.py` | `tests/fill/test_fill_final.py` |
| `tests/test_round2_fixes2_mcp.py` | `tests/mcp/common/test_session_ends.py` |
| `tests/test_round2_fixes2_mcp_final.py` | `tests/mcp/lsp/test_lsp_fill_advice.py` |
| `tests/test_round2_fixes2_memory.py` | `tests/memory/test_memory_error_own_call.py` (8), `tests/bigstep/test_bigstep_memory.py` (3) |
| `tests/test_round2_fixes2_net.py` | `tests/memory/test_store_line.py` (10), `tests/repo/test_deploy_files.py` (1) |
| `tests/test_round2_fixes3_a1.py` | `tests/fill/test_fill_end_record.py` |
| `tests/test_round2_fixes3_a2.py` | `tests/automation/test_interactive_check.py` |
| `tests/test_round2_fixes3_a4.py` | `tests/fill/test_fill_final_load_rules.py` |
| `tests/test_round2_fixes3_a5.py` | `tests/fill/test_fill_final_drops.py` |
| `tests/test_round2_fixes3_mcp_c1.py` | `tests/mcp/common/test_lost_sessions.py` |
| `tests/test_round2_fixes3_mcp_c2.py` | `tests/mcp/stepwise/test_stepwise_stdio_end.py` |
| `tests/test_round2_fixes3_mcp_c3.py` | `tests/mcp/common/test_stdio_end.py` |
| `tests/test_round2_fixes3_mcp_c4.py` | `tests/mcp/lsp/test_lsp_stdio_end.py` |
| `tests/test_round2_fixes3_memory.py` | `tests/bigstep/test_bigstep_memory.py` (2), `tests/memory/test_store_line.py` (1), `tests/sessions/test_sweep.py` (1) |
| `tests/test_round2_fixes4_a2.py` | `tests/fill/test_fill_final_plan.py` |
| `tests/test_round2_fixes4_a6.py` | `tests/fill/test_fill_final_plan.py` |
| `tests/test_round2_fixes4_a6_r1.py` | `tests/automation/test_sledgehammer_results.py` |
| `tests/test_round2_fixes4_a7.py` | `tests/fill/test_fill_final_drops.py` |
| `tests/test_round2_fixes4_b1.py` | `tests/fill/test_fill_memory.py` |
| `tests/test_round2_fixes4_c1.py` | `tests/fill/test_fill_ends.py` |
| `tests/test_round2_fixes4_join.py` | `tests/mcp/lsp/test_lsp_fill_ends.py` |
| `tests/test_round2_fixes4_mcp_c1.py` | `tests/mcp/lsp/test_lsp_fill_ends.py` |
| `tests/test_round2_fixes4_mcp_c2.py` | `tests/mcp/common/test_late_answers.py` |
| `tests/test_round2_fixes4_mcp_mutants.py` | `tests/mcp/common/test_release_at_end.py` |
| `tests/test_round2_fixes4_memory.py` | `tests/automation/test_sledgehammer_slots.py` (2), `tests/bigstep/test_bigstep_memory.py` (1), `tests/sessions/test_reap.py` (1), `tests/sessions/test_sweep.py` (1) |
| `tests/test_round2_fixes5_a1.py` | `tests/client/test_fill_limits.py` |
| `tests/test_round2_fixes5_a4.py` | `tests/fill/test_fill_ends.py` |
| `tests/test_round2_fixes5_c1.py` | `tests/sessions/test_reap.py` (4), `tests/sessions/test_ended_sessions.py` (1) |
| `tests/test_round2_fixes5_c2.py` | `tests/fill/test_fill_delete_memory_death.py` |
| `tests/test_round2_fixes5_c3.py` | `tests/fill/test_fill_cut_fields.py` |
| `tests/test_round2_fixes5_c4.py` | `tests/fill/test_fill_memory.py` |
| `tests/test_round2_fixes5_join_mcp.py` | `tests/mcp/lsp/test_lsp_fill_ends.py` |
| `tests/test_round2_fixes5_mcp_c2.py` | `tests/mcp/lsp/test_lsp_fill_ends.py` |
| `tests/test_round2_fixes5_mcp_c3.py` | `tests/mcp/lsp/test_lsp_fill_rows.py` |
| `tests/test_round2_fixes5_mcp_c4.py` | `tests/mcp/common/test_late_answers.py` |
| `tests/test_round2_fixes5_memory.py` | `tests/sessions/test_sweep.py` |
| `tests/test_round2_fixes6_a2.py` | `tests/sorry_check/test_fill_lemmas.py` |
| `tests/test_round2_fixes6_a3.py` | `tests/fill/test_fill_row_model.py` (10), `tests/sorry_check/test_fill_checks.py` (6) |
| `tests/test_round2_fixes6_c1.py` | `tests/sessions/test_reap_lease_use.py` |
| `tests/test_round2_fixes6_c2.py` | `tests/fill/test_fill_delete_with_release.py` |
| `tests/test_round2_fixes6_c3.py` | `tests/fill/test_fill_split_cuts.py` |
| `tests/test_round2_fixes6_fill_limits.py` | `tests/client/test_fill_limits.py` |
| `tests/test_round2_fixes6_join_mcp.py` | `tests/mcp/lsp/test_lsp_fill_verdicts.py` |
| `tests/test_round2_fixes6_mcp_a5.py` | `tests/mcp/lsp/test_lsp_fill_verdicts.py` |
| `tests/test_round2_fixes6_mcp_c3.py` | `tests/mcp/lsp/test_lsp_fill_budget.py` |
| `tests/test_round2_fixes6_memory.py` | `tests/memory/test_relief_closes.py` |
| `tests/test_round2_fixes7.py` | `tests/sorry_check/test_fill_lemmas.py` (13), `tests/sorry_check/test_fill_checks.py` (6), `tests/fill/test_fill_final.py` (2), `tests/fill/test_fill_rows.py` (2), `tests/fill/test_fill_splits.py` (1) |
| `tests/test_round2_fixes7_close.py` | `tests/fill/test_fill_late_proofs.py` (7), `tests/mcp/lsp/test_lsp_fill_advice.py` (5) |
| `tests/test_round2_fixes7_end.py` | `tests/fill/test_fill_final.py` (1), `tests/sessions/test_reap_lease_use.py` (1) |
| `tests/test_round2_fixes7_mcp.py` | `tests/mcp/lsp/test_lsp_fill_verdicts.py` |
| `tests/test_round2_fixes7_mem.py` | `tests/memory/test_critical_relief.py` (3), `tests/sessions/test_reap.py` (2) |
| `tests/test_round2_fixes7_memkills.py` | `tests/memory/test_relief_closes.py` (3), `tests/sessions/test_gateway_life.py` (1) |
| `tests/test_round2_fixes_client.py` | `tests/client/test_client_waits.py` |
| `tests/test_round2_fixes_mcp.py` | `tests/mcp/common/test_stdio_end.py` |
| `tests/test_round2_fixes_memory.py` | `tests/memory/test_memory_error_scope.py` (21), `tests/bigstep/test_bigstep_memory.py` (7) |
| `tests/test_round2_fixes_net.py` | `tests/memory/test_safety_net.py` |
| `tests/test_s3f_check_theory.py` | `tests/strict/test_strict_check.py` |
| `tests/test_security_inputs.py` | `tests/api/test_security_inputs.py` |
| `tests/test_session_memory.py` | `tests/memory/test_session_memory.py` |
| `tests/test_session_ops.py` | `tests/smallstep/test_session_ops.py` |
| `tests/test_settings.py` | `tests/core/test_settings.py` |
| `tests/test_sledgehammer_timeout.py` | `tests/automation/test_sledgehammer_budgets.py` |
| `tests/test_sorry_check_record.py` | `tests/sorry_check/test_sorry_check_record.py` |
| `tests/test_srv27_bigstep_inputs.py` | `tests/api/test_request_validation.py` |
| `tests/test_srv28_poisoned.py` | `tests/gateway/test_poisoning.py` |
| `tests/test_srv30_read_timeout.py` | `tests/gateway/test_backend_waits.py` |
| `tests/test_srv31_small_items.py` | `tests/gateway/test_backend_waits.py` (3), `tests/smallstep/test_document_load.py` (1) |
| `tests/test_srv32_exposure.py` | `tests/core/test_exposure.py` (3), `tests/repo/test_deploy_files.py` (1) |
| `tests/test_srv32_mode.py` | `tests/core/test_ml_mode.py` |
| `tests/test_srv32_uds.py` | `tests/core/test_uds.py` |
| `tests/test_srv33_strict_steps.py` | `tests/strict/test_strict_steps.py` |
| `tests/test_srv34_sweep_in_use.py` | `tests/sessions/test_sweep.py` |
| `tests/test_symbols_ascii.py` | `tests/smallstep/test_symbols.py` |
| `tests/test_theory_parsing.py` | `tests/smallstep/test_theory_parsing.py` |
| `tests/test_threaded_backend.py` | `tests/gateway/test_threaded_backend.py` |
| `tests/test_w5_strict_walk.py` | `tests/strict/test_strict_steps.py` |
| `tests/test_w7_fill.py` | `tests/fill/test_fill_stages.py` |
| `tests/test_w8_waits.py` | `tests/gateway/test_backend_waits.py` (2), `tests/automation/test_sledgehammer_slots.py` (1) |
| `tests/baseline_guards.txt` | `tests/repo/baseline_guards.txt` |
| `tests/baseline_mixin_xrefs.txt` | `tests/repo/baseline_mixin_xrefs.txt` |
| `tests/removed_gate.py` | `tests/repo/removed_gate.py` |
| `tests/removed_names_derived.json` | `tests/repo/removed_names_derived.json` |
| `tests/gateway_leak_probe.py` | `tests/gateway/gateway_leak_probe.py` |
| `tests/mcp_stdio_child.py` | `tests/mcp/common/mcp_stdio_child.py` |
| `tests/mcp_stdio_child_lsp_slow.py` | `tests/mcp/lsp/mcp_stdio_child_lsp_slow.py` |
| `tests/mcp_stdio_child_stepwise.py` | `tests/mcp/stepwise/mcp_stdio_child_stepwise.py` |
| `tests/prover_fakes.py` | `tests/fakes/prover.py` |
| `tests/prover_world.py` | `tests/fakes/prover_world.py` |
| `tests/header_fakes.py` | `tests/fakes/header.py` |
| `tests/psutil_fake.py` | `tests/fakes/processes.py` |

1688 test functions and classes from 213 files; 12 other files moved whole.

Renamed (two merged files held the same name):

- `tests/test_guard_round3.py::test_documented_false_positives_are_refused` -> `tests/strict/test_ml_guard.py::test_documented_false_positives_of_strings_and_lemmas_are_refused`

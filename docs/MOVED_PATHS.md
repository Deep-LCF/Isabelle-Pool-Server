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

## Scala (`server/repl/src/main/scala/repl/`, `package repl` kept)

| Old file | New folder |
|---|---|
| `repl_backend_gateway.scala`, `repl_settings.scala`, `repl_backend.scala`, `repl_output.scala`, `json_reports.scala` | `gateway/` |
| `session_manager.scala`, `server_utils.scala`, `session_teardown.scala` | `prover/` |
| `repl_session.scala`, `edit_utils.scala`, `thy_info.scala`, `thy_status.scala`, `thy_parsing.scala`, `document_utils.scala`, `backend_lifecycle.scala`, `backend_chunk_ops.scala`, `backend_file_ops.scala` | `document/` |
| `backend_probes.scala` | `queries/` |
| `ips_build.scala`, `ips_global_theories.scala` | `build/` |
| `jvm_memory.scala` | `memory/`, then removed (step 9: no JVM step, sub-decision ②) |
| `vector_env.scala` | removed (phase 0, dead code) |

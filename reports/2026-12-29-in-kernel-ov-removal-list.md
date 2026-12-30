# In-kernel O+V engine: caller list for sign-off

Status: **signed off 2026-12-29; removal in progress on `fix/remove-in-kernel-ov`.** Audited at main `b7f249b6ae`, 2026-12-29.

Method: exact-word search of every tracked file (Python, YAML, JSON, shell, Swift, workflows), plus an import graph that includes imports inside functions and dotted module names in strings. The 20 kept kernel session logs were used as a check. A static graph can miss a name built at run time, so step 1 of the removal repeats the check with the modules made unimportable.

## 1. What runs today

- `governance_owner()` defaults to `ov`. In all 20 logged sessions the kernel said "governance lifecycle owned by 'ov'" and skipped the governed loop. The old daemon never started.
- **The kernel still builds and starts a `GovernanceStack` on every boot** (20 of 20: "stack started (mode=SANDBOX)"). Ownership is checked only after that step. No reader outside the old zones was found.
- There are **three** routes to an engine outside `ov`, not one:

| Route | Where | State |
|---|---|---|
| A. Kernel zones | `unified_supervisor.py` 66695-66763 (daemon), 74671-74957 (fallback pipeline), 76106-77040 (Zones 6.8-6.14), stops at 83543-83622 | Off by ownership, except the stack above |
| B. Service mode / `--headless` | `backend/api/converged_headless.py:55-78` through `ouroboros_actor.py`; also mounted by `service_surface.py` when `JARVIS_SERVICE_MODE` is set (`trinity up`) | **Reachable.** Builds the daemon with every dependency `None`, and does not ask who owns O+V |
| C. HUD mode | `backend/main.py:2428` -> `governance/hud_governance_boot.py` | **Reachable** when HUD mode is on; its flag defaults to on. Not part of the daemon |

## 2. Shared: must stay

- **`ov_sibling.py` imports none of the modules listed for removal**, and no shared protocol or data type from them. It uses `policy_file`, `memory_types`, `memory_budget_broker`, `autonomy_posture`, `power_leases`, `owned_process`, `spawn_seam`, `tethered_run`, `ov_work_state`, `file_watch`, `cli.thin_client`, `cli.ov` and `battle_test.cockpit_attach`.
- The real engine, used by `ov` through `battle_test/harness.py`: `governed_loop_service`, `intake_layer_service`, `integration` (stack), `learning_bridge`, `consciousness_bridge`, `graduation_orchestrator`.
- `daemon_narrator.py`: also used by `governance/cognitive_observability.py:408`.
- `roadmap/hypothesis.py`, `hypothesis_envelope_factory.py`, `snapshot.py`, `source_crawlers.py`: have other users.
- `lifecycle_ownership.py`: also used by `backend/api/governance_cross_process.py`.
- In `converged_headless.py`: the telemetry bridge and the headless app. Only the daemon subsystem goes.

## 3. Proposed for removal (used only by the old in-kernel engine)

**3a. Daemon family: 24 files, 6,927 lines**

- `backend/api/ouroboros_actor.py`
- `backend/core/ouroboros/`: `daemon.py`, `daemon_config.py`, `rem_sleep.py`, `rem_epoch.py`, `spinal_cord.py`, `vital_scan.py`, `finding_ranker.py`, `exploration_envelope_factory.py`, `cancellation_token.py`
- `backend/core/ouroboros/architect/`: `acceptance_runner.py`, `design_prompt.py`, `plan.py`, `plan_decomposer.py`, `plan_store.py`, `plan_validator.py`, `reasoning_agent.py`, `saga.py`, `saga_orchestrator.py`
- `backend/core/ouroboros/roadmap/`: `hypothesis_cache.py`, `sensor.py`, `synthesis_engine.py`, `synthesis_prompt.py`, `tier0_hints.py`

**3b. Reached only from kernel Zones 6.8-6.13: 17 files, 5,582 lines**

- `governance/autonomy/`: `iteration_service.py`, `iteration_planner.py`, `iteration_budget.py`, `iteration_types.py`, `preflight.py`, `path_utils.py`, `resource_governor.py`
- `governance/`: `boot_handshake.py`, `contracts/inventory_handshake_contract.py`, `mcp_http_transport.py`, `mcp_server.py`
- `backend/core/topology/`: `proactive_drive_service.py`, `capability_loader.py`, `exploration_strategy.py`, `telemetry_schemas.py`
- `backend/voice/`: `jarvis_voice_bridge.py`, `conversation_manager.py`

**3c. Kernel code**

- The daemon block, `_ensure_governance_pipeline` with its caller (66076-66100), the governed-loop, intake, iteration, proactive-drive and MCP zones, their attributes (59249-59255) and their stops.
- The `GovernanceStack` start, and the one other reader of the governed loop, at line 60387.
- `converged_headless.py`: `_build_ouroboros_daemon`, `_load_ouroboros_actor` and that one subsystem entry.

**3d. Text and settings that name them**

- `governance/risk_engine.py:277-280` (protected-path names), `scripts/provision_farming_work.py:25-26, 87-88`
- `function_length_baseline.json` entries
- Comments in `package_recovery.py`, `progressive_hydration.py`, `service_surface.py`, `parallel_initializer.py`
- The `OUROBOROS_DAEMON_ENABLED`, `OUROBOROS_REM_*` and `OUROBOROS_VITAL_*` settings. None of them is set in the checkout's `.env` files.

**3e. Tests**

- Tests that only cover removed modules go with them.
- Tests that cover both are edited, not deleted: at least `test_model_wiring_integration.py`, `test_state_dirs.py`, `test_remaining_gaps.py`, `test_phase1_split_brain_p0.py`, `test_converged_headless.py`, `test_progressive_hydration.py`, `test_supervisor_defect_sweep.py`, `test_exploration_risk_rules.py`.
- Some 54 test files import a module from 3a, 3b or section 4. Each is read before it is touched.

## 4. Not in this removal: your separate, data-driven call

- Zone 6.11 consciousness, and `consciousness/contextual_awareness.py`, `situational_awareness.py`, `unified_awareness.py` (3,456 lines, reached only from that zone).
- Zones 6.12b-6.12d (host observer, tendrils, graduation) sit inside the same block.
- **Zone 6.14 must move, not go**: it starts the telemetry bus, the lifecycle narrator and the dashboard, which are not O+V engine parts.

## 5. Order, once approved

1. Make the listed modules unimportable in a test and boot-check the kernel, service mode and headless mode.
2. Cut the callers (kernel, headless), move Zone 6.14, add a test that fails if the kernel or headless mode builds an O+V engine again.
3. Delete modules, tests, names and settings. Full GitHub run.

## 6. Decisions needed

1. Remove 3a, 3c, 3d and 3e? **Recommended: yes.**
2. Remove 3b too? **Recommended: yes, as a second commit.** These are features that never ran here (iteration service, proactive drive, MCP HTTP), not the daemon itself.
3. Route C (HUD mode): it can start a second engine beside `ov`. **Recommended: make it obey `governance_owner()`**, and decide on deletion after checking which app still starts HUD mode.

## 7. Corrections found while removing (2026-12-29)

- `governance/autonomy/resource_governor.py` **stays**: the consciousness zone (6.11) uses it.
- `topology/capability_loader.py` **stays**: the host observers (6.12b, 6.12c) need its topology. Commit 2 is therefore 15 files.
- `risk_engine.py` keeps the `ouroboros/daemon` prefix: it is what protects the live `daemon_narrator.py`.
- `_governance_stack` had four more readers, in the kernel's command line. There `kernel` was always `None`, so they always read `None`.
- Zone 6.12d (graduation) could never run: its classes were archived in April and `cleanup_invariants` forbids the wiring. It is dropped.
- Zones 6.12b and 6.12c are now `topology/kernel_observers.py`, off in policy (`kernel_observers.enabled: false`), as they have been in every logged boot.
- Zone 6.14 stays inside the Trinity phase. This Mac skips that phase, so it has not run here; moving it to every boot would switch on a narrator that speaks.
- HUD mode was confirmed to start a full second engine with `ov` as the declared owner. It now asks first.
- No app starts HUD mode any more: the Swift launcher went in #70863 and today's HUD only connects to the supervisor. `python3 -m brainstem`, typed by hand, is the one way left.
- A voice turn (heard, routed, acted on, answered) was run with all 15 Commit 2 modules refused: nothing asked for any of them.

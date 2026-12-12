# Ferrari PR 2 — read-only audit

Read-only. Nothing in the repo was edited, staged, run or installed. Every citation below is
`file:line` on **origin/main = 1144d6a8c0** ("Merge pull request #71056 feat/ferrari-settle").

**About the base:** the local branch `main` is one merge BEHIND, at 178a2ae925 (#71055).
`git merge-base --is-ancestor 1144d6a8c0 main` returned 1. So every read used `origin/main`, and
line numbers in local `main` differ (for example, `lean_loop.py` is shifted by about 33 lines).
The working tree, on feat/asr-adaptive-frontend, was never read for vision code.

How the search was done: `git grep -n -F` / `-w -F`, and `[[:space:]]` instead of `\s`. No
conclusion rests on output cut by head or tail: full outputs were saved to scratch files and read
in full. One shell pitfall turned up and was handled: in zsh, `$R:t...` and `$R:u...` are history
modifiers, so refs were written as `"${R}:path"`.

---

## 0. Headline findings (read these first)

1. **`frame_server.py` is not dead. A live path can start it.** `LeanVisionLoop._capture_cu_png`
   tier 2 (`backend/vision/lean_loop.py:1401-1405`) calls `_try_frame_server_capture` (1481), and
   that calls `_ensure_frame_server` (1542-1617). This spawns `backend/vision/frame_server.py`
   **by file path**, not by import (1552-1556, 1578). A grep for imports alone would miss it.
   - It is gated only by the policy section `vision_loop.frame_server` in
     `backend/core/ouroboros/governance/brain_selection_policy.yaml:815-821`. That section is
     present on main (fps 10, quality 0.85, ready_timeout_s 5.0), so the gate is open by default.
   - It is reached whenever tier 1 (`_try_shm_direct`, 1413) finds no live main-display stream.
     `capture_screen()` (1280-1287) goes through the same cascade, so the server is spawned by
     these live callers:
     - `backend/hud/voice_command_router.py:1043-1049`
     - `backend/vision/screen_question.py:84-92` ("what's on my screen")
     - `brainstem/vision_bridge.py:66-73`
     - `backend/core/runtime_task_orchestrator.py:2130-2143`
     - `backend/core_contexts/facade.py:195-202`
2. **`visual_monitor_agent.py` (10,603 lines) is live at boot.**
   - It is constructed as a production mesh agent: `agent_initializer.py:27` imports it and `:86`
     lists it in `PRODUCTION_AGENTS`. `unified_supervisor.py:70803-70809` (Zone 6.55) and
     `backend/agi_os/agi_os_coordinator.py:1662-1669` run that initializer.
   - It is also imported on every `import backend.system`: `backend/system/__init__.py:51` pulls
     in `trinity_handlers`, which imports it at `:58`.
   - It is the voice "watch X for Y" path whenever no ghost display is attached
     (`backend/voice/intelligent_command_handler.py:2802-2950`).
   - Deleting it needs named successors (section 5). This is the largest piece of PR 2.
3. **Visual VERIFY does not read `/tmp/claude/latest_frame.jpg` at all.**
   - It reads `ctx.attachments` of kind `pre_apply` / `post_apply`
     (`backend/core/ouroboros/governance/visual_verify.py:424-425`).
   - **Nothing in production builds those attachments.** The only constructors of those kinds are
     in tests (`tests/governance/test_visual_verify*.py`, `test_vision_sensor_slice3_preflight.py`,
     `test_attachment_serialization.py`).
   - So even when it is enabled, it always skips with `no_pre_frame`. It is enabled by
     `deploy/ouroboros_omni_prod.env:108`, `export JARVIS_VISION_VERIFY_ENABLED=true`.
   - "Migrating" Visual VERIFY therefore means **building the frame producer**. There is nothing
     to repoint.
4. **The consumer engine imports O+V today, so a hard-zero ratchet fails on day one.**
   - There are 9 direct edges from ghost / vision code into O+V (section 4).
   - Two shared modules the engine needs live *inside* O+V:
     - `paid_lanes`
     - the policy-file locator `provider_topology._locate_policy_yaml`, used by
       `backend/core/policy_file.py:36,103`. Every `policy_file.section(...)` reader inherits it.
   - The policy file itself lives in the O+V tree (`backend/core/ouroboros/governance/`).
   - **`egress_redactor` is also in O+V** (`backend/core/ouroboros/governance/egress_redactor.py`),
     and `redact_shown` does not exist on main (a `git grep` returned nothing). If the other session
     puts `redact_shown` in O+V, the engine cannot call it without breaking the ratchet.
     Coordinate with that session so it lands in a neutral module.
5. **`ghost_sight` has no read-only entry point.**
   - `ghost_sight.watching()` STARTS the stream when none exists (`backend/core/ghost_sight.py:208-210`
     calls `_start` at 161-178, which calls `FramePipeline.start()`).
   - That breaks VisionSensor's invariant I8 (it never starts capture). I8 is enforced by
     `tests/governance/test_vision_threat_model.py:103-200`.
   - It also breaks the operator rule "reads never start processes". The stream is an in-process
     SCK stream, not a subprocess, but it is still a capture start.
   - An O+V reader needs a new non-starting `peek` / changes API (section 2).
6. **`ghost_sight` sees only JARVIS's display.**
   - VisionSensor was designed to watch the user's screen for tracebacks and modal errors. frame_server
     captured the MAIN display (`frame_server.py:5`, `CGWindowListCreateImage`).
   - Moving it onto ghost_sight means it sees only windows JARVIS has placed on its own display.
   - The user's main display is a different ring (`/jarvis_frame_bridge`, owned by
     `VisionActivator`; `backend/vision/vision_activator.py:47-90`).
   - **Operator decision needed:** ghost display only (narrower, safer), or the main display behind
     explicit consent.

---

## 1. Every reader, writer and launcher

### 1a. `/tmp/claude/latest_frame.jpg` and `latest_frame.json` (and env vars naming the folder)

| Site (origin/main) | Role | Classification |
|---|---|---|
| `backend/vision/frame_server.py:13-17,55-57` (`_TMP_DIR = $VISION_FRAME_DIR or /tmp/claude`; `_FRAME_PATH`, `_META_PATH`) | **writer** (atomic rename; sidecar `{ts,width,height,dhash,frame_number}`, never `app_id` or `window_id`) | reachable: spawned by lean_loop tier 2 (row below) |
| `backend/vision/lean_loop.py:1488-1489` (`_try_frame_server_capture`; folder = `_TMP_DIR` at 53-56, `$VISION_LEAN_TMP_DIR or /tmp/claude`) | **reader** (mtime > 2.0 s means stale: a hardcoded fixed threshold at ~1500) | **live**, on demand: every lean-loop or screen-question capture where tier 1 SHM is not alive; gate is policy `vision_loop.frame_server`, present by default |
| `backend/core/ouroboros/governance/intake/sensors/vision_sensor.py:108-109` (`_DEFAULT_FRAME_PATH`, `_DEFAULT_METADATA_PATH`), read in `_read_frame` 1674-1756 | **reader** | behind flag `JARVIS_VISION_SENSOR_ENABLED`, default `"false"` (`intake_layer_service.py:1333`); not set in `jarvis/.env` (only key names were checked, no values); kept off in `deploy/ouroboros_omni_prod.env:121` and `scripts/attach_livefire.py:70` |
| `vision_sensor.py:121-123` `JARVIS_VISION_SENSOR_FRAME_STALENESS_S` (5.0) | staleness knob for that path | same flag |
| `scripts/ferrari.sh:46` `FRAME_JPG="/tmp/claude/latest_frame.jpg"` | reader (status and health) | dead: nothing in code, CI or launch config runs it (1c) |
| `backend/vision/frame_server.py` docstring 13-17: "Filename contract ... the name VisionSensor._DEFAULT_METADATA_PATH reads" | contract | goes with the file |
| `backend/core_contexts/tools/screen.py:28` `VISION_TMP_DIR` | names `/tmp/claude` but **does not read latest_frame** (checked: no `latest`/`jpg` read; 87 is a docstring) | not related |
| `backend/vision/vision_reflex.py:47` `VISION_LEAN_TMP_DIR` | same folder, for the OCR server binary; not the frame | not related, but shares the env var |
| Tests: `tests/governance/test_vision_threat_model.py` (14 jpg / 4 json lines: 213, 309, 347, 369, 388, 406, 461, 596, 616, 634, 679, 707, 740, 830); `tests/governance/intake/sensors/test_vision_sensor.py:85, 359, 413, 420, 456`; `..._policy.py:88`; `..._slice1_preflight.py:64, 95`; `..._slice2_preflight.py` (2); `..._retention.py` (1); `..._tier2.py:96`; `tests/governance/test_vision_vlm_adapter.py:87, 165, 202`; `tests/test_frame_server_lifecycle.py:74-104` (`VISION_FRAME_DIR`, sidecar) | tests | see section 5 |
| Docs that are run as code: `docs/architecture/paper_assets/exercises/part-xv/test_ex_15_1_scan_cascade.py:194,214` (builds `FrameData(frame_path=...)` and a real `VisionSensor`) | exercise test, outside pytest `testpaths` (`pytest.ini:18`) | not collected by CI; breaks if the signature changes |
| Prose docs: `docs/architecture/GHOST_WORKSPACE.md:152-153`; `docs/superpowers/specs/2026-03-24-vision-cortex-actuator-design.md`, `.../2026-04-18-vision-sensor-verify-design.md`, `docs/superpowers/plans/2026-04-18-vision-sensor-verify.md:15,431`; `OV_RESEARCH_PAPER_2026-04-16.{md,html}` (historical) | docs | update GHOST_WORKSPACE and the vision memory topic; leave the paper (a record) |

No `.env`, plist, yaml or json config names the path (`git grep -F latest_frame -- '*.json' '*.yaml' ...`
found none outside the files above). **Smell:** two env vars name one folder. `VISION_FRAME_DIR` is
the writer's (frame_server). `VISION_LEAN_TMP_DIR` is the reader's (lean_loop). Setting one without
the other silently splits them. This disappears with the deletion.

### 1b. `frame_server.py`: importers, callers, launchers

| Site | How | Classification |
|---|---|---|
| `backend/vision/lean_loop.py:1552-1556` builds `.../frame_server.py`; `:1578` `spawn_off_loop([python, script, --fps, --quality, --max-dim, --parent-pid])` | **launch by path** | live on demand (gate: policy `vision_loop.frame_server`, default present) |
| `lean_loop.py:194-196` (`_frame_server_proc`, `_frame_server_ready`), `1376` (docstring), `1401-1405` (tier 2), `1481-1540`, `1542-1617` | wiring | same |
| `backend/core/ouroboros/governance/brain_selection_policy.yaml:815-821` `vision_loop.frame_server` | configuration (the only on/off) | default ON |
| `backend/vision/frame_server.py:79-80` imports `backend.core.ouroboros.governance.worker_lifeline.arm_worker_lifeline` | consumer to O+V edge | goes with the file |
| `scripts/ferrari.sh:85` (`python3 "$REPO_ROOT/backend/vision/frame_server.py"`), `138-140` (pgrep sweep) | launch | dead (manual script; 1c) |
| `tests/test_frame_server_lifecycle.py:22` (`SERVER = .../frame_server.py`, runs it as a subprocess), `154-156` | test | delete |
| `tests/core/test_loop_blockers_policy_apps_spawn.py:9` (docstring), `367-368`, `386-443` (3 tests of `_ensure_frame_server`) | test | delete those 3 tests and the docstring item |
| `tests/core/test_no_spawn_on_event_loop.py:156-158` `("backend/vision/lean_loop.py", "_ensure_frame_server")` | test parameter | remove the entry (it fails once the function is gone) |
| `tests/test_vision_dual_model_realtime.py:265-266,331-332`; `tests/test_vision_realtime_sharp.py:609-638,1024-1025`; `tests/test_vision_realtime_smoke.py:93-94,225-226`; `tests/test_vision_wiring_smoke.py:94-102,308-311` | live / manual scripts calling `_ensure_frame_server` / `_try_frame_server_capture` | update (drop the tier) or delete; they drive real capture, so they are not for comparisons |
| `tests/governance/test_order2_manifest.py:624`; `tests/governance/test_risk_engine_selfprotect_unconditional.py:156` | the **path string** only, as an example of a benign or application path | still pass after deletion; optionally point them at a live file |
| `tests/governance/test_vision_threat_model.py:104,193-194`; `tests/governance/intake/sensors/test_vision_sensor.py:531,557,576-577` | forbidden-symbol lists naming `_ensure_frame_server` | harmless; extend with the new forbidden start symbols (section 2) |
| Docstrings or comments only: `vision_sensor.py:13-16,118,1683,1694,1769-1771`; `backend/vision/ocr_adapter.py:7`; `backend/core/ouroboros/governance/semantic_index.py:678`; `docs/architecture/VISION_SYSTEM.md:541`; `docs/memory_topics/vision/project_vision_sensor_verify_arc.md:3,27`; `docs/memory_topics/INDEX.md:318`; `docs/integrations/DOUBLEWORD_INTEGRATION.md`; `docs/architecture/paper_assets/engage/part-xv-cc.html`, `.../exercises/part-xv/exercises.html` | prose | update the live docs; leave the paper |

Not found anywhere (searched): an importlib or `__import__` of `frame_server`; `process_cleanup_manager`
or supervisor shutdown naming it; any plist, CI workflow or `Makefile` naming it.

### 1c. `scripts/ferrari.sh`

Only `docs/architecture/OV_RESEARCH_PAPER_2026-04-16.md:34414,34661,34766` (and the `.html` twin
at 83439, 83698, 83793) mention it, and those are history. The paper's 34766 says `scripts/ferrari.sh start`.
No code, CI workflow, launch config or test runs it. Its env vars
`JARVIS_FERRARI_FPS/_RESTART_CAP_S/_LOG` (31-45) are read nowhere else.
→ **dead. Delete it.** Its only target is frame_server.py, so it goes with it.

### 1d. `visual_monitor_agent.py` (VMA): importers, callers, launchers

The production list is long; section 5 gives the successor for each.

| Site | How | Classification |
|---|---|---|
| `backend/neural_mesh/agents/agent_initializer.py:27` (top-level import), `:86` (`PRODUCTION_AGENTS`) | import plus construction | **live at boot**: `unified_supervisor.py:70803-70809` (Zone 6.55), `backend/agi_os/agi_os_coordinator.py:1662-1669`; prewarmed by `backend/core/prewarm.py:102` |
| `backend/system/__init__.py:51` → `backend/system/trinity_handlers.py:55-66` (import), `150-225` (`handle_start_surveillance` / `handle_stop_surveillance` construct and use VMA) | import at package import; handlers registered by `backend/system/trinity_initializer.py:273-281,514` | **import is live at boot**; handlers are reachable when the Reactor bridge sends START_SURVEILLANCE |
| `backend/voice/intelligent_command_handler.py:63-75` (import), `261-262`, `354-410` (`_get_visual_monitor_agent`), `1252-1254` (`_narrate_working_out_loud`), `2802-2950` | runtime fallback | **live**: "watch X for Y" when `ghost_geometry.current()` is None (2790-2799 prefers `ghost_watch.start`) |
| `backend/core/agent_bindings.py:489-496` (binding row; capabilities `watch_and_alert`, `watch_multiple`, `visual_monitor`, `vision`; `platforms: [darwin]`) | dynamic, by module string | live (the bindings table is read at boot, `unified_supervisor.py:83067-83094`); `runtime_task_orchestrator.py:777` adds the keywords `vision`, `screen_capture`, `visual_monitor` for any goal with "screen", "screenshot", "what's on" or "look at" |
| `backend/core_contexts/facade.py:70-71` (`_LEGACY_AGENT_MAP`: `vision_verification` and `screen_observation` → `VisualMonitorAgent`), `:319-345` (`_get_legacy_agent`: `importlib.import_module` by snake case, `:348`), `:365-366` (keywords "screenshot/screen/visual/monitor" → VMA) | dynamic import | reachable (Tier 2 legacy fallback when Core Contexts are off or fail) |
| `backend/neural_mesh/agents/__init__.py:22` (lazy map) | dynamic | reachable |
| `backend/core/lazy_imports.py:157-163` `get_lazy_visual_monitor_agent` | LazyProxy by string | used only by `tests/test_lazy_imports.py:13,84-86`, so dead in production |
| `backend/core/lazy_proxy.py:87,104-108` | docstring example | prose |
| `backend/core/surveillance_progress_stream.py` | only producer is VMA (`visual_monitor_agent.py:149,9566`); consumer `backend/api/unified_websocket.py:2351` `get_progress` | left with no producer; see section 5 |
| `backend/vision/yabai_space_detector.py:1537-1600,1952` | registration hook VMA fills (capture-metrics provider) | becomes unfilled (harmless, `None`) |
| Strings or comments: `backend/api/unified_command_processor.py:7101,7280,7285,7397`; `backend/api/vision_command_handler.py:837`; `backend/voice/intelligent_error_reporter.py:695` | text | update the wording |
| `backend/ghost_hands/test_full_pipeline.py`, `test_working_out_loud.py` | simulations; only mention VMA in comments (checked: no import) | not affected |
| Root-level tests, collected (`pytest.ini:18` `testpaths = tests test_*.py`, gated by `./conftest.py`): **import VMA** in `test_god_mode_simple.py:48`, `test_stereo_vision_realtime.py:67`, `test_visual_monitor_ferrari.py:22,274`, `test_watch_and_act.py:132`, and also `test_god_mode.py:44`, `test_stereo_vision.py:53`, `test_ferrari_integration_simple.py:21` (these three are listed in `conftest.py` `_UNSAFE_AT_IMPORT`); strings only in `test_voice_god_mode.py`, `test_voice_parsing_only.py` | tests | delete; remove the four `_UNSAFE_AT_IMPORT` names for deleted files (`test_god_mode.py`, `test_voice_god_mode.py`, `test_ferrari_integration_simple.py`, `test_stereo_vision.py`) |
| `tests/unit/backend/neural_mesh/test_visual_monitor_init_policy.py` | unit test of VMA | delete |
| `tests/core/test_ghost_workspace_part4.py:711-716` (`inspect.getsource(vma)`), `876-912` (VMSI retirement asserts on VMA methods), `915-...` (`test_visual_monitor_agent_runtime_actions_use_ghost_task`) | tests | delete the VMA parts; keep the ICH and GhostPersistenceManager asserts |
| `tests/core/test_ghost_workspace_part3c.py:249-254` (`src.index(ghost_watch.start) < src.index("_get_visual_monitor_agent()")`) | test | rewrite for the successor |
| `tests/core/test_ghost_workspace_part1.py:119-127` (`CONVERTED` tuple) | test parameter | remove the entry |
| `tests/core/test_sck_ring_isolation.py:106-118` (reads the VMA source) | test | delete, or turn into "the file is gone"; keep `test_nothing_reads_the_file_the_loop_wrote` (119+) |
| `tests/core/test_tool_lane_cursor_free.py:131-135` (route list) | test parameter | remove the entry |
| `tests/test_lazy_imports.py:13,84-86` | test | delete together with `get_lazy_visual_monitor_agent` |
| `tests/integration/test_wire_integration.py:467-472` | agent name as a string | unaffected |
| `tests/test_google_workspace_agent.py:759-762`, `tests/test_agent_initializer.py:16` | read `PRODUCTION_AGENTS` names | re-check after removal (no count assertion on VMA found, but confirm in the comparison run) |
| Docs with runnable snippets: `docs/getting-started/FERRARI_QUICKSTART.md:31,35,86,231,264`; `docs/development/SMOKE_TEST_GUIDE.md:111,199,374`; `docs/features/WATCH_AND_ACT_v11.0.md`; `docs/vision/VMSI_*`; `docs/voiceai/*GOD_MODE*` | executable instructions | retire them, or point them to `ghost_watch` |

No non-Python reference was found: Swift, JS/TS, json, yaml, plist and sh were all checked.

---

## 2. VisionSensor and Visual VERIFY

### 2a. VisionSensor

- **Where it lives:** `backend/core/ouroboros/governance/intake/sensors/vision_sensor.py`
  (1897 lines). Class at 479; `__init__` at 511-520 (`frame_path=_DEFAULT_FRAME_PATH`,
  `metadata_path=_DEFAULT_METADATA_PATH`, `ocr_fn`, `vlm_fn`, ...).
- **How it is switched on:** `IntakeLayerService` at
  `backend/core/ouroboros/governance/intake/intake_layer_service.py:1318-1407`, master
  `JARVIS_VISION_SENSOR_ENABLED`, default `"false"` (1333).
  - It wires `make_sensor_vlm_fn()`. That defaults to the stub (`vision_vlm_adapter.py:42-55`,
    `JARVIS_VISION_VLM_MODE`, stub or doubleword).
  - It wires `backend.vision.ocr_adapter.recognize_text`. That takes a **file path**
    (`ocr_adapter.py:87`).
  - Tier 2 runs only with `JARVIS_VISION_SENSOR_TIER2_ENABLED` (1388).
  - `IntakeLayerService` is built in the kernel (`unified_supervisor.py:80438,82690`), in the
    battle-test harness (`battle_test/harness.py:4561`, a **separate process**) and in
    `hud_governance_boot.py:157`.
  - The flag registry entry is at `flag_registry_seed.py:1530`. The REPL is `vision_repl.py`
    (`/vision`, `serpent_flow.py:10576`).
- **What it reads today:** `_read_frame` (1674-1756). It checks that the jpg and json files exist,
  rejects frames whose mtime is older than `_DEFAULT_FRAME_STALENESS_S` (5 s, 1704), parses the
  sidecar `dhash`, `ts` and the optional `app_id` / `window_id`, and returns
  `FrameData(frame_path, dhash, ts, app_id, window_id)` (239-247).
  - The poll loop is `_poll_loop` (1847-1858), a **fixed sleep** `asyncio.sleep(self._current_poll_interval_s)`
    (1856). It doubles after 3 unchanged polls up to 8 s (`_adjust_adaptive_interval` 1880-1897,
    constants 124-126).
  - Dedup is a 10 s dhash cooldown (127, 744-758). OCR runs on `frame.frame_path` (753). Tier 2
    VLM runs on `frame.frame_path` (1570).
  - Retention copies the file into `.jarvis/vision_frames/<session>/` (`_retain_frame` 937-983,
    844). The intake router hoists that path as `Attachment(kind="sensor_frame")`
    (`unified_intake_router.py:2900-2918`).
  - **frame_server never writes `app_id`**, so the T2 app denylist (`_is_app_denied`, 715-723) is
    inert on main today.
- **What it should call instead.** Today no API both reads ghost_sight and never starts it.

  | Need | Existing API (origin/main) | Gap |
  |---|---|---|
  | where JARVIS's display is | `ghost_geometry.current(timeout=None) -> Optional[GhostGeometry]` (`backend/core/ghost_geometry.py:105-108`; NEVER raises; `desktop_truth.bounded_truth`) | none |
  | the stream's ring | `shm_frame_reader.ring_name(display_id=0, window_id=0) -> bytes` (`backend/vision/shm_frame_reader.py:51-62`) | none |
  | is a stream running in this process | `ring_commits.watch(ring) -> Optional[Watch]` (`backend/vision/ring_commits.py:90-93`) | none |
  | latest frame without starting anything | `ShmFrameReader(name).open() -> bool` (150); `.read_current(rgb=False) -> (ndarray, counter)` (188-200); this is what `lean_loop._try_shm_direct` does (1413-1460) | needs a **ghost_sight wrapper** (proposed below) so O+V never touches the ring layer directly |
  | did the picture change since counter N | `ShmFrameReader.changes_since(after) -> Optional[FrameChanges]` (202-210): `FrameChanges(counter, lapped, changes)`; `FrameChange.changed` is the native `FLAG_PICTURE_CHANGED` (`native_extensions/src/shm_frame_bridge.h:85`, set at 515; `SlotMeta.counter` 124-126; `RING_VERSION = 4` 77; binding `python_stream_bindings.cpp:377-396`) | none |
  | wake on commit, no polling | `Watch.waiter(seen) -> Future` (`ring_commits.py:78-87`), `Watch.generation` (70), `Watch.ended` (74); woken by `FramePipeline._shm_capture_loop` (`backend/vision/realtime/frame_pipeline.py:815`, ended at 867) | **in-process only**: in the battle-test harness process `watch()` returns None, and the sensor must fall back to `adaptive_poll.until` on `reader.counter()` |
  | is the stream alive or fresh (replaces the 5 s mtime check) | `stream_liveness.of(ring) -> Optional[StreamLiveness]` (`backend/vision/stream_liveness.py:238-240`); `.assess() -> Verdict(alive, state, reason, terminal, recoverable)` (165-184, no wait); `.check()` (186, shared, non-destructive); out of process: `reader.stream_state()` (263), `reader.heartbeat_age_s()` (237), as `lean_loop.py:1436-1447` does | none |
  | a picture plus pixels | `ghost_sight.Sight(jpeg_b64, sent, captured, at, changed, pixels)` (`ghost_sight.py:60-69`); `GhostEyes.look(*, after=None, budget_s=None) -> Sight` (90-129) | `look()` always JPEG-encodes (`_picture`, 72-77), even for an OCR-only reader |
  | a reader handle | `ghost_sight.watching(geometry)` async context manager (191-224) | **starts the stream** (208-210). Forbidden for VisionSensor (I8) |

  **Proposed new ghost_sight surface** (consumer side, owned by the engine; O+V imports it):
  - `peek(geometry) -> Sight` uses `_STREAMS.get(display_id)` and never calls `_start`. With no
    stream, or `pipeline.failure`, it raises `SightUnavailable`. It also does not add a reader or
    extend the linger.
  - `changed_since(geometry, counter, *, budget_s) -> (Optional[Sight], counter, lapped)` takes
    `ring_commits.watch(ring).waiter(seen)` and then `ShmFrameReader.changes_since(counter)`.
    `lapped` is treated as changed, as `window_settle` does (`window_settle.py:21-23` docstring).
    With no in-process tap it falls back to `adaptive_poll.until(...)`
    (`backend/core/adaptive_poll.py:43-59`) on `counter()`.
  - VisionSensor's `_read_frame`, `_poll_loop` sleep, `_adjust_adaptive_interval` and dhash
    cooldown are then replaced by "wait for the next picture-changed commit". The staleness
    constant goes; freshness becomes the `stream_liveness` verdict.
- **Reuse for "picture changed" evidence:**
  - `window_settle.Settler` arms on a counter mark *before* an action and reads `changes_since`
    after (`backend/vision/window_settle.py:338-490`, `arming` 504-552).
  - `window_settle.in_window(change, geometry, frame, ...)` (203) limits a change to one window's
    box.
  - The policy for this is `vision_loop.settle` (`brain_selection_policy.yaml` ~780-787, validated
    by `window_settle.policy()` 88-103).
  - Timings are learned per key in `LearnedStore(state_dirs data_dir/.../window_settle_timing.json)`
    (301-305).
- **Redactor placement for the sensor:**
  - OCR text currently goes `ocr_fn` → `_ocr_has_credential_shape` (drops the whole frame) →
    `_sanitize_ocr_for_evidence` (semantic firewall, 437-476) → evidence.
  - Pixels go to retention (disk) and to Tier 2 (cloud, through `vision_vlm_adapter`) with no mask
    check.
  - `redact_shown` must run before evidence. The pixels need
    `secret_vault.frames_leave_unmasked(images)` (`backend/core/secret_vault.py:411-433`) or
    `capture_mask` before retention or Tier 2, the same check `local_vision_client.py:253` already
    does for the Mind.

### 2b. Visual VERIFY

- **Where it lives:** `backend/core/ouroboros/governance/visual_verify.py` (1303 lines). The entry
  point is `run_post_verify(...)` (1178-1303).
- **Callers:** `orchestrator.py:11714-11760` (Phase 8d) and
  `phase_runners/slice4b_runner.py:1776-1778`. Both pass `attachments=ctx.attachments`.
- **Switches:** `JARVIS_VISION_VERIFY_ENABLED` (default false, 155-162) and
  `JARVIS_VISION_VERIFY_MODEL_ASSISTED_ENABLED` (165-172). `deploy/ouroboros_omni_prod.env:108`
  sets the first to true for the omni (Linux) profile.
- **What it reads:** `pre_apply` and `post_apply` attachments (424-425, 746-747). These are file
  backed: `Attachment.from_file`, absolute `image_path`, `hash8` (`op_context.py` ~579-720).
  **No production code creates them** (all of `backend/` was searched: the only
  `Attachment.from_file` calls are `unified_intake_router.py:2906,2931`, for `sensor_frame` and
  `user_provided`).
- **Fixed-sleep debt:** `VisualVerifyConfig.render_delay_s = 2.0` (98), documented as "how long the
  orchestrator waits ... Not read by this module". There is no reader, but the intent is a fixed
  sleep. The producer must settle on ring changes instead (`window_settle.arming` / `Settler.settled`).
- **Migration:** add a producer at APPLY. Take a counter mark and a `peek` before the apply; after
  it, wait for a picture-changed commit (bounded by a learned or policy value, not 2 s), then take
  the post frame. Write both through the redactor or mask gate into the sensor's retention folder,
  and attach them as `pre_apply` / `post_apply`.
- **Open question for the operator:** which window does a code change re-render on the *ghost*
  display? Unless the op's app has been placed there, the pre and post frames are of unrelated
  content. On Linux omni there is no ghost display, so it keeps skipping, as today.

---

## 3. Cost-ladder and watch machinery to build on

| Existing | Where (origin/main) | Reuse for multi-watch |
|---|---|---|
| ghost_watch cost ladder: rung 0 nothing changed (stream sends only changed frames; `_Memo` digest), rung 1 local OCR (`VisualEventDetector.detect_text`), rung 2 paid LOOK (`local_vision_client` role LOOK), agreement rule for acting watches | `backend/core/ghost_watch.py:18-37` (doc), `_Memo` 165-188, `_Judge` 294-369, `watch()` 407-634, `start` 648-662 (one watch per app), `stop_watching` 665, `running` 675 | the ladder itself, `_Judge`, pause and resume on `window_presence` / `desktop_watch`, memory record (`_remember` 679) |
| per-app learning (counts, `ocr_settled` / `ocr_missed`) | `ghost_watch.Learned` 196-232 (its own JSON, `state_dirs data_dir/ghost_watch/learned.json`, 191-193) | keep the counts; timing bounds should go to `adaptive_poll.LearnedStore` |
| learned timing bounds | `adaptive_poll.Learned` (62-97: Jacobson/Karels mean plus 4 deviations), `LearnedStore(path)` (100-129), `until(probe, budget_s, first_pause_s, max_pause_s)` (43-59) | look interval and idle wait per app, learned instead of env defaults |
| stream liveness, learned cadence | `stream_liveness.StreamLiveness` (88-226), store `state_dirs .../vision/stream_cadence.json` (63-80), `register`/`of` (229-240) | one liveness per ring shared by all watches |
| per-window change gating | `window_settle.in_window` (203), `_Projection` (153-180), `FlickerBook` (248-298, learned flicker per app and role) | **judge a window only when a commit changed its box**; learned flicker suppresses clocks and spinners |
| commit wakes | `ring_commits` (whole module) | one wake fans out to N watches; no per-watch polling |
| paid-lane gate | `ghost_watch._paid_looks_allowed` 286-291 (calls O+V `paid_lanes`) | keep the gate; move the import to a neutral module (section 4) |
| price | `ghost_watch._price` 270-283 (O+V `dw_catalog_client.load_cached_snapshot`) | same: neutral price reader |
| spend pools and task budgets | `spend_pools` policy (`brain_selection_policy.yaml:1025-1054`), `backend/core/spend_pools.py`; `task_budget.profiles` (`screen_question`, `vision_task`, ...) | **watch looks go to J-Prime**: `local_vision_client.describe(..., role=LOOK)`. They bypass the JARVIS-side spend ledger (no `job=` / pool on that path; `local_vision_client.py:224-298`). A multi-watch pool cannot be enforced in the ledger unless looks report there |
| policy-file sections | `policy_file.section(name)` (`backend/core/policy_file.py:51-53`); `vision_loop` has `stagnation`, `settle`, `capture_mask`, `effects`, `frame_server` (761-821) | add a `ghost_watch` (or `vision_loop.watch`) section; delete `frame_server` |

**What is genuinely missing for "multi-watch":**

1. **No shared budget across concurrent watches.** `JARVIS_GHOST_WATCH_MAX_LOOKS` (60) and
   `_LOOK_INTERVAL_S` (10) are per watch (`_Judge._may_look` 319-321; `out.looks` is per
   `watch()`). N watches give N times the looks, and there is no dollar ceiling (cost is only
   *reported*, `out.cost_usd`).
2. **Rung 0 works on the whole frame, not per window.** `Sight.changed` is per frame (`look`
   103-111). A clock in another watched window wakes every watch, and each then calls `ax_window`
   (591-603) and OCRs its crop. `window_settle.in_window` / `changes_since` would gate per box.
3. **Each watch does its own `eyes.look`**, a fresh JPEG plus a pixel copy (`_picture`), on the same
   frame. With N watches on one display, one frame should be read once and shared among them.
4. **The memo is per judge**, so the same window under the same condition in two watches is judged
   twice (`_Memo` lives in `_Judge.__init__`).
5. **Knobs are environment variables with hardcoded defaults**: `_num(...)` (106-110; `MAX_S`
   3600, `IDLE_S` 30, `LOOK_INTERVAL_S` 10, `MAX_LOOKS` 60, `OCR_CONFIDENCE` 0.8, `MEMO_MAX` 256,
   `TEXT_WORDS` 4). The same pattern is in `ghost_sight` (`_num` 49-53: `FIRST_FRAME_S` 10,
   `POLL_S` 0.02, `LINGER_S` 30). This conflicts with "thresholds from the policy file or learned
   stores".
6. **`_VISUAL` is a hand-written keyword regex** (157-158) that decides "visual vs text"
   conditions. That conflicts with the "no hand-written exemplars" rule; flag it for the operator
   rather than fixing it silently.
7. **No priority or arbitration** between watches when the shared budget is short (for example an
   acting watch before a telling watch, or the most recently asked first).

---

## 4. Import-boundary test design

### 4a. Current edges: consumer engine to O+V (direct imports; every one fails a hard-zero rule today)

| File:line (origin/main) | Imports from O+V |
|---|---|
| `backend/core/ghost_watch.py:275` | `governance.dw_catalog_client.load_cached_snapshot` |
| `backend/core/ghost_watch.py:288` | `governance.paid_lanes.paid_lane_switched_on` |
| `backend/core/ghost_task.py:309` | `governance.paid_lanes.paid_lane_switched_on` |
| `backend/core/desktop_truth.py:711` | `governance.intake.sensors.vision_sensor.is_protected_app` |
| `backend/core/policy_file.py:36,103` | `governance.provider_topology._locate_policy_yaml` (**every** `policy_file.section` reader depends on this, including `window_settle`, `capture_mask`, `lean_loop`, `spend_pools`, `app_hands`) |
| `backend/vision/lean_loop.py:289,567` | `governance.paid_lanes.paid_lane_allowed` |
| `backend/vision/frame_server.py:79` | `governance.worker_lifeline.arm_worker_lifeline` (gone with the file) |

Transitive edges that a module-level ratchet will not see but a reachability ratchet would:
- `ghost_watch` → `voice_memory` (6 O+V imports: `spoken_secrets`, `egress_redactor.redact_text`,
  `semantic_index`; `voice_memory.py:317,337,371,683,694,892`).
- `local_vision_client.py:170` → `voice_brain_lane` (18 O+V lines).

A string-based or exec coupling outside imports: `backend/vision/vision_reflex.py:392` `exec(...)`
of generated code tagged `<ouroboros-tier4>`. That is data, not an import, but worth an explicit
rule. No relative-import (`from ..ouroboros`) or importlib-string edge into O+V was found in
`backend/vision`, `backend/ghost_hands` or `backend/core/ghost_*`.

The wider consumer tree (all of `backend/` outside `backend/core/ouroboros/`, plus
`unified_supervisor.py` and `brainstem/`) has **324 import lines in 111 files** that reach O+V. The
top files: `unified_supervisor.py` 57, `voice_brain_lane.py` 18, `api/observability_gateway.py` 17,
`memory_guard.py` 13, `audio/audio_pipeline_bootstrap.py` 13, `voice_approval.py` 10. The full list
is in `c2ov_files.txt` in the scratchpad. That is a baseline, not a zero.

### 4b. Current edges: O+V to consumer engine (the direction "O+V may READ" covers)

`battle_test/attach_heartbeat.py:73` and `battle_test/cockpit_mount.py:193` import `vision.black_box.snapshot`.
`comms/duplex/cross_space_gaze.py:173` imports `vision.cross_space_context`.
`comms/duplex/semantic_gaze.py:128` imports `vision.screen_vision` and `:149` imports
`vision.claude_vision_analyzer_main`; it also builds its own Anthropic client with
`ANTHROPIC_API_KEY` at 154, so screen pixels reach the cloud with **no redactor**.
`comms/duplex/skylight_spaces.py:43` imports `vision.macos_space_detector`.
`intake/intake_layer_service.py:1359` imports `vision.ocr_adapter`.

None imports `ghost_sight`, `ghost_hands`, `cursor_free`, actuators or `ghost_placement`. An
allowlist rule, "O+V may import only the read surface", holds today apart from the gaze modules,
which must be baselined or fenced.

### 4c. Which existing guard to extend (do not add a third mechanism)

The repo has three import or reach ratchet shapes:

1. **`tests/host_paths.py` + `tests/test_host_paths.py` + `tests/host_paths_baseline.json`.**
   - Distribution §6.5 ("a downloadable JARVIS cannot carry ...").
   - Reads Python as AST, with docstrings excluded.
   - Counts per file and per kind; the baseline can only go down (`compare` 332-346, `tightened`
     348-358, `--report` / `--tighten`).
   - Supports fence-by-file-with-exact-count entries (`WORKSPACE_RECOGNISERS` 75-82) and per-kind
     O+V exemptions (`_OV_PREFIX` 53).
2. **`tests/paid_egress.py` + `tests/core/test_single_model_routing_seam.py`.** The same
   baseline-and-tighten shape. Its scope is already "backend/ + unified_supervisor.py **minus
   `backend/core/ouroboros/`**" (`_OUT_OF_SCOPE` 47), but its subject is paid egress.
3. **`backend/core/ouroboros/governance/meta/cross_kingdom_boundary.py`** (+
   `tests/governance/test_meta_cross_kingdom_boundary.py`, reused by
   `tests/core/test_code_safety_is_neutral.py:19`). An AST import pin with an exemption list that
   is empty by design. But it lives **inside O+V**, scans only `governance/`, and enforces the other
   direction (governance must not import coding_council).

**Recommendation: extend `tests/host_paths.py`** with:
- a kind `ov_import`: an Import or ImportFrom of `backend.core.ouroboros` / `core.ouroboros`, plus
  a non-docstring string constant naming a `backend.core.ouroboros.` module (this catches LazyProxy
  and importlib), counted only for files outside `_OV_PREFIX`;
- a hard-zero `ENGINE` set fenced by path: `backend/core/ghost_*.py`, `backend/vision/**`,
  `backend/ghost_hands/**`, `backend/core/cursor_free.py`, `backend/core/window_presence.py`,
  `backend/core/app_hands.py`, `backend/core/adaptive_poll.py`, `backend/core/policy_file.py`,
  `backend/core/desktop_truth.py`.
  - Today's 9 edges become fenced entries "by file AND exact count, with why", like
    `WORKSPACE_RECOGNISERS`, so each removal must tighten.
  - The set's target is 0. The rule is NEVER: new edges fail.
- an O+V to engine read allowlist, as a second rule in the same test file.

Why `host_paths` over `paid_egress`: the boundary exists because of decision D2 ("O+V excluded from
consumer artifacts", `docs/architecture/desktop_distribution.md:16,26,128`), which is a
distribution property, and `host_paths` is the distribution ratchet. If the operator prefers to
keep `host_paths` strictly about paths, the next best is a sibling instrument that **imports**
`host_paths`' measure, compare and tighten helpers rather than copying them. Do not reuse
`cross_kingdom_boundary`: a consumer test must not depend on an O+V module.

For the hard zero to be reachable, the shared readers must move to neutral modules, as
`code_safety` did (`tests/core/test_code_safety_is_neutral.py` docstring 1-8): `paid_lanes`
switch readers, `_locate_policy_yaml` (and arguably the policy file's location),
`is_protected_app`, the DW price-snapshot read, and `egress_redactor` (or at least `redact_shown`).

---

## 5. Blast radius of the deletions, with successors

### 5a. frame_server.py + ferrari.sh

- **Production:** `lean_loop.py` tier 2 and helpers (194-196, 1376, 1401-1405, 1481-1540,
  1542-1617) and policy `vision_loop.frame_server` (`brain_selection_policy.yaml:815-821`).
- **Successor for the internal-effect fallback:** "the main display's stream, started by its one
  owner, then tier 1 again". Call `await VisionActivator.get_instance().ensure_vision()`
  (`vision_activator.py:47-90`; already used as `ensure=` in `lean_loop.settle_source` 1315-1343)
  and retry `_try_shm_direct`.
  - Under launchd, tier 2 failed anyway (subprocess TCC; docstring 1381-1386).
  - This is an in-process start for a task the user asked for, not a read, so the "reads never
    start" rule is not broken.
  - The remaining fallback is tier 3 `_screencapture_fallback` (1661).
- **Hardcoded value removed with it:** the 2.0 s staleness threshold in `_try_frame_server_capture`.
- **Tests and docs:** listed in 1b and 1c.
- **Adjacent dead code (list it, do not necessarily delete it in PR 2):** `LeanVisionLoop._capture_screen`,
  `_try_frame_pipeline`, `_process_frame` and `_capture_via_subprocess` (1919-2035) are called only
  by `backend/vision/test_lean_loop_smoke.py:40,63`, a script.

### 5b. visual_monitor_agent.py: successor per live symbol

| Live use | Successor |
|---|---|
| `PRODUCTION_AGENTS` / boot construction (`agent_initializer.py:27,86`) | remove; nothing replaces an always-on agent (ghost_watch is on demand) |
| `agent_bindings.py:489-496` row (`watch_and_alert`, `watch_multiple`, `visual_monitor`, `vision`) | rebind `watch_*` to a `ghost_watch` binding; decide where the `vision` capability routes (the screen-question / lean-loop binding) — operator decision; check the `runtime_task_orchestrator.py:777` keywords |
| `intelligent_command_handler._execute_surveillance_command` fallback (2802-2950), `_get_visual_monitor_agent` (354-410), `_narrate_working_out_loud` (1252-1254) | with no ghost display: either attach it and then `ghost_watch.start`, or refuse honestly ("my display isn't there, so I can't watch X"). Operator choice. Delete the dynamic-timeout env block `JARVIS_WATCH_TIMEOUT_*` (2862-2869) with it |
| `trinity_handlers.handle_start_surveillance` / `handle_stop_surveillance` (159-225) | `ghost_watch.start` / `ghost_watch.stop_watching` |
| `facade._LEGACY_AGENT_MAP` `vision_verification` / `screen_observation` (70-71) and `_classify_to_legacy_agent` (365-366) | `screen_question` / `LeanVisionLoop.capture_screen`, or drop the legacy route |
| `surveillance_progress_stream.py` (sole producer is VMA) plus its consumer `unified_websocket.py:2351` | delete both if no other producer appears (verify with a full grep at slice time), or have `ghost_watch` emit |
| `lazy_imports.get_lazy_visual_monitor_agent` (157-163) | delete (test-only) |
| `yabai_space_detector` metrics-provider hook (1537-1600) | leave it as an unfilled `None`, or delete it if nothing else registers (verify) |

Classes that only VMA and its tests use (`ActionConfig`, `ActionType`, `WatchAndActRequest`,
`VisualMonitorConfig`, `ProgressiveStartupManager`, `NarrationState`) are not imported anywhere
else in production. Checked: `git grep -A4 'visual_monitor_agent import'` showed only
`VisualMonitorAgent` imported outside tests and root scripts. VMA's own modules
(`macos_video_capture_advanced.VideoWatcher`, `multi_space_window_detector`,
`swift_video_bridge`, `fast_capture`) may become orphaned. That is a follow-up audit; do not
delete them in PR 2 without one.

### 5c. VisionSensor migration: tests that change

The `frame_path` / `metadata_path` / `_read_frame` count per file:
- `tests/governance/test_vision_threat_model.py` 42
- `tests/governance/intake/sensors/test_vision_sensor.py` 38
- `..._slice2_preflight.py` 11
- `..._slice1_preflight.py` 7
- `tests/governance/intent/test_vision_signal_source.py` 3
- `test_vision_vlm_adapter.py` 2
- `tests/core/test_seam_batch_0b1.py` 2, and `tests/vision/test_vision_through_one_client.py` 2
  (these may be VLM calls, not the sensor: check)
- `..._policy.py` 1, `..._retention.py` 1, `..._tier2.py` 1

**Keep `FrameData` and `_ingest_frame(FrameData)` stable** and inject a frame *source*. Most tests
call `_ingest_frame` directly, so only the `_read_frame` and constructor tests then change. I8 tests
(`test_vision_threat_model.py:130-260`) gain `watching`, `_start`, `ensure_vision` and
`FramePipeline` as forbidden symbols.

---

## 6. Risks and edge cases

- **Ghost display not attached.** `ghost_geometry.current()` returns None, and so does
  `SightUnavailable("own display is not there")` (`ghost_sight.py:196-197`). VisionSensor must
  degrade with its existing rate-limited breadcrumb (1758-1800) and never attach. A display
  recreated under a new id is a new stream and ring (`ghost_sight.py:15-16`), so the sensor must
  re-read the geometry each wake.
- **Stream stopped.**
  - User stop or permission denied is TERMINAL (`stream_liveness.py:44`). Never restart.
    ghost_sight honors this (201-205).
  - `stopped_error` or wedged is recoverable, but only the *owner* restarts. O+V must not.
  - Out of process (battle-test harness), `stream_liveness.of()` is None and `probe()` cannot ask
    the writer (`_check` 208-210 returns "quiet; its writer cannot be asked from here").
- **Ring lapped.** `FrameChanges.lapped`: what changed is unknown. Treat it as changed (window_settle
  does), never as still.
- **Out-of-process reader.** `ring_commits` and `wake_fd` are in-process only
  (`shm_frame_reader.py:215-225`). The harness-hosted VisionSensor must use bounded `adaptive_poll`
  on `counter()` and must not fake wakes.
- **Multiple displays.** One ring per display (`ring_name`); `GhostGeometry.from_capture` and
  `box_in_capture` map positions. The main-display ring is a separate, user-privacy surface (see
  headline finding 6).
- **Locked screen or sleeping screens.** The stream may keep delivering a lock screen or go
  inactive. Pause sensors on `desktop_watch` / `window_presence` screen-sleep events, as ghost_watch
  does. The voice_unlock `screen_lock_detector.is_screen_locked` path exists
  (`backend/core/async_pipeline.py:2208-2240`), but it is in a parked area; read it, never act
  on it.
- **Secure text fields.** Pixels can carry secrets past every text redactor. Gate retention, Tier 2
  and Visual VERIFY attachments on `secret_vault.frames_leave_unmasked` (411-433) and
  `capture_mask` (policy `vision_loop.capture_mask`); `secure_input.py` is the signal that a secure
  field is active. OCR text must pass `redact_shown` before evidence (in addition to today's T2
  whole-frame drop).
- **App denylist inert today.** frame_server never wrote `app_id`. On ghost_sight, `app_id` can come
  from the ghost lease or placement (which app's window is in which box). Without that, T2 stays
  inert; say so rather than pass `None`.
- **Memory pressure.** Each `look()` copies the full frame and JPEG-encodes it. N watches cost N
  times that per frame. Retention writes one JPEG per distinct frame (TTL 600 s,
  `JARVIS_VISION_FRAME_TTL_S`). Follow the memory tier (`memory_guard`) and `sensor_governor_seed.py:155`.
- **Cost.** Looks bill on J-Prime, not in the JARVIS spend ledger, so a multi-watch dollar cap needs
  the look path to report spend (or J-Prime to enforce a pool).
- **Boot-time import removal.** Dropping VMA removes a roughly 13 s cold import
  (`prewarm.py:79-90` comment cites 12,929 ms through `agent_initializer`). That is good, but boot
  ordering assumptions (`Zone 6.55` agent count, `_neural_mesh_agents_ok`) should be re-checked live.
- **Paid-lane default.** If `paid_lanes` moves, keep "unreadable means no spending"
  (`ghost_watch.py:289-291`).

---

## 7. Suggested PR 2 slicing

Each slice is one PR and independently mergeable. No new numeric literals: thresholds come from the
policy file (new section) or `LearnedStore`.

1. **PR2-1 boundary ratchet (tests only).**
   - Files: `tests/host_paths.py` (kind `ov_import`, the `ENGINE` hard-zero set with today's 9
     edges fenced by file and count, the O+V-reads allowlist), `tests/host_paths_baseline.json`,
     `tests/test_host_paths.py`.
   - Ships green: today's edges are fenced, new ones fail.
2. **PR2-2 neutral seams.**
   - Move the paid-lane switch readers, `_locate_policy_yaml`, `is_protected_app` and the DW price
     snapshot read to `backend/core/` neutral modules (O+V keeps thin re-exports).
   - Repoint `ghost_watch.py:275,288`, `ghost_task.py:309`, `desktop_truth.py:711`,
     `policy_file.py:36,103`, `lean_loop.py:289,567`, then tighten the fence to 0 for those files.
   - Agree with the redactor session that `redact_shown` lives outside O+V.
3. **PR2-3 delete frame_server + ferrari.sh.**
   - Files: `backend/vision/frame_server.py`, `scripts/ferrari.sh`, `backend/vision/lean_loop.py`
     (tier 2 → `VisionActivator.ensure_vision` + tier 1 retry), `brain_selection_policy.yaml`
     (drop `vision_loop.frame_server`).
   - Tests: delete `tests/test_frame_server_lifecycle.py` and the 3 tests in
     `test_loop_blockers_policy_apps_spawn.py`; edit `test_no_spawn_on_event_loop.py:158` and the
     4 manual vision scripts. Docs: `GHOST_WORKSPACE.md`, `VISION_SYSTEM.md`, the memory topic.
   - VisionSensor stays default OFF and fails closed (`ferrari_absent`) in the meantime.
4. **PR2-4 ghost_sight read surface.**
   - `backend/core/ghost_sight.py`: `peek` and `changed_since`, never starting; optional
     `encode=False` on `look` so OCR-only readers skip the JPEG.
   - Knobs move from `_num` env defaults to a policy section (for example
     `vision_loop.ghost_sight`) with learned bounds.
   - Tests in `tests/core/test_ghost_workspace_part3b*` (wherever ghost_sight is tested now).
5. **PR2-5 VisionSensor on ghost_sight.**
   - `vision_sensor.py`: injectable frame source; delete `_DEFAULT_FRAME_PATH`,
     `_DEFAULT_METADATA_PATH`, the staleness env, the fixed-sleep poll and the doubling interval.
     Wake on commits, freshness from `stream_liveness`, the redactor before evidence and the mask
     gate before retention or Tier 2.
   - `intake_layer_service.py:1318-1407` wiring; the OCR adapter takes pixels (or the retained
     file).
   - Update the test files in 5c and the I8 forbidden lists.
6. **PR2-6 Visual VERIFY frame producer.**
   - `orchestrator.py` Phase 8d (~11714) and `slice4b_runner.py:1776`: pre and post frames on ring
     changes through `window_settle`-style arming; delete `render_delay_s`.
   - Needs the operator's answer on which window counts.
7. **PR2-7 multi-watch cost ladder.**
   - `backend/core/ghost_watch.py`:
     - a policy section `ghost_watch` replacing the `_num` env defaults;
     - a process-wide look budget and arbitration across `running()` watches;
     - one shared frame read per commit, fanned out;
     - per-window gating by `changes_since` + `window_settle.in_window` + `FlickerBook`;
     - a shared memo;
     - learned look interval per app in `LearnedStore`.
   - Flag `_VISUAL` (157) for the operator.
   - Tests in `tests/core/test_ghost_workspace_part3c.py`.
8. **PR2-8 delete visual_monitor_agent.py.**
   - Production: successors per 5b, across `agent_initializer`, `agents/__init__`, `agent_bindings`,
     `facade`, `trinity_handlers`, `intelligent_command_handler`, `lazy_imports`, and possibly
     `surveillance_progress_stream` + `unified_websocket`.
   - Tests and root scripts per 1d, plus root `conftest.py` `_UNSAFE_AT_IMPORT`.
   - Run last: it is the largest and needs a live voice test of "watch X for Y" with and without
     the ghost display.

Order: 1 → 2 → 3 → 4 → 5 → 6 → 7 → 8. Slices 3 and 8 can move earlier if the operator wants the
deletions first; 7 is independent of 5 and 6. Per the comparison memory rules, comparison runs
should take each package's whole test directory, plus root `test_*.py`, and exclude desktop-driving
scripts (the 4 manual vision scripts, `test_watch_and_act.py`, `test_stereo_vision*`).

## Uncertainty stated

- `surveillance_progress_stream` and the `yabai_space_detector` metrics hook: I checked who imports
  them, but did not trace every runtime registration path.
- Possible orphans after deleting VMA (VideoWatcher and others) were not audited.
- `tests/core/test_seam_batch_0b1.py` and `tests/vision/test_vision_through_one_client.py`
  `frame_path=` hits are probably VLM-adapter calls, not VisionSensor. Not confirmed.
- No live process or test was run, so every "live" label is from static reachability (boot code
  plus call chains), not from a running system.

# RCA: event-loop stalls, live session 2026-11-25 22:19-22:32 (main 1144d6a8c0)

Read-only investigation. Sources: operator log `supervisor-20261125-221912.log`, full log
`supervisor-20261125-221909.log` (JSON, epoch ts converted to local), `loop-stalls.log` lines 374114-377546
(8 dumps), `memory-guard-20261125-221952.jsonl`, `turn-traces.jsonl`, the code on main, and the earlier dumps in
`loop-stalls.log` (lines 365130-374113: 2026-11-24 21:45, 2026-11-25 10:52, 2026-11-25 13:16).

## How the dumps were read

- The kernel's event loop is the main thread `0x00000001f9742180` (stack roots at `unified_supervisor.py:98532 main`
  -> `asyncio.run`). Thread `0x31df23000` that also shows `_run_once` is a **second event loop** on an `ai_loader`
  worker (`parallel_initializer.py:2712-2714` `asyncio.new_event_loop().run_until_complete(initialize_neural_mesh)`),
  not the loop being measured.
- The sampler (`backend/hud/stall_sampler.py`) is a Python thread and dumps **while holding the GIL**. So:
  - the main thread inside a Python frame = **the loop itself is running blocking code** (a loop blocker);
  - the main thread in `selectors.select` (`base_events.py:1898`) = the loop was **not running Python**: it was
    waiting for the GIL after `select` returned, or the stall ended before the sampler got the GIL. This is
    **GIL contention / paging**, not a loop blocker.
- Memory during the whole session (memory guard): kernel private 1.3 -> 3.0-3.5 GB, resident only 0.5-1.3 GB
  (70-85% of the kernel compressed or swapped), host 76-86% used, tier ELEVATED. `[VoicePin] a touch took 3447 ms
  ... page-ins 1518/s` at 22:21:25. Every page touched by a thread that holds the GIL is a fault taken with the GIL held.

## The 8 dumps, classified

| Dump | Time | Wedged | Main thread | Class |
|---|---|---|---|---|
| 1 | 22:20:19 | 0.59 s | `select` | GIL/paging. Busy holders: ECAPA warm-up (`speechbrain_engine.py:2670 _encode_sync`, torch), `thread_manager.py:402` `traceback.format_stack()` (linecache reading source files) for `claude_vision_analyzer_main.py:1179` |
| 2 | 22:20:32 | 2.43 s | `select` | GIL/paging. Holders: `agentic_task_runner` module body executing on a worker (`async_offload._timed_import`); `pygame` C-extension `create_module` (via `jarvis_voice_api.py:368` -> `jarvis_agent_voice` -> `ml_enhanced_voice_system:73` -> `jarvis_voice:39`); 2nd-loop neural-mesh init in pydantic `.env` parsing (`shared_knowledge_graph.py:286`) |
| 3 | 22:20:34 | 2.67 s (part of the 5.10 s worst stall) | `agentic_task_runner.py:531` import `core.cognitive_architecture` <- `_check_component_availability` <- `__init__:621` <- `create_agentic_runner:5705` | **Loop blocker** (R1) |
| 4 | 22:20:45 | 1.17 s (stall 1.48 s) | `subprocess._execute_child` <- `asyncio.create_subprocess_exec` <- `playwright/_impl/transport.py:141` | **Loop blocker** (R2): Playwright forks the kernel on the loop |
| 5 | 22:21:04 | 0.57 s (stall 0.73 s) | `import langfuse` (-> opentelemetry exporter) at `langfuse_transport.py:89` <- `integration.py:392 _build_comm_protocol` <- `integration.py:723 create_governance_stack` | **Loop blocker** (R1) |
| 6 | 22:21:16 | 0.66 s (stall 0.91 s) | `native_display.py:43` `Quartz.CGMainDisplayID()` <- `:61 main_display_size` <- `situational_awareness/core_engine.py:1133` <- `:1067 _monitoring_loop` | **Loop blocker** (R3), during the ghost-display reconnect (22:21:13.5-17.8) |
| 7 | 22:21:24 | 2.10 s (stall 2.69 s) | module body of `backend/core/ouroboros/native_integration.py` (28,068 lines) imported at `web_research_service.py:422` <- `web_search_agent.py:63 on_initialize` <- `agent_initializer.py:269` <- `unified_supervisor.py:70809` | **Loop blocker** (R1) |
| 8 | 22:21:42 | 0.87 s (stall 0.99 s) | `select` (`line ???`) | GIL/paging; no Python thread busy - holder was native code or the stall had ended. Not attributable from this dump |

## Root causes, ranked

### R1. Boot builds components synchronously inside coroutines on the loop (worst stall, 5.10 s; plus 2.69 s, 0.73 s)

Evidence (dumps 3, 5, 7, plus the log gaps inside the 5.10 s window):
- `unified_supervisor.py:75703` awaits `create_agentic_runner()`. Since #71052 the *module* is imported off the
  loop (`_import_two_tier_module`, seen on a worker in dump 2), but `AgenticTaskRunner.__init__`
  (`agentic_task_runner.py:621`) calls `_check_component_availability()` (`~:400-540`), which does about 20 imports
  inline: `neural_mesh_coordinator`, `agentic_watchdog`, `voice_authentication_layer`,
  `autonomy.langgraph_phase_manager`, `unified_tool_registry`, `unified_memory_manager`, the vision bridges,
  `yabai_space_detector`, `agentic_safety_gate`, and `core.cognitive_architecture` (`:531`, dump 3). Full log:
  "auto-creating" at 22:20:32.478, "Created" at 22:20:35.418. Then `initialize()` keeps the loop until 22:20:37.67
  with no tick in between. Inside that time: UAE lazy init, and `[YABAI-SI] initialized` 36.515 ->
  `Yabai available` 37.457 (0.94 s). That second one is `yabai_spatial_intelligence.py:219`, reading the property
  `yabai_available` -> `desktop_truth.yabai_health_sync()` on the loop. `desktop_truth.py` itself says to use the
  async `yabai_health` on the loop ("PATH can be a slow disk"). That part is inferred from the log gap.
- `create_governance_stack` (`unified_supervisor.py:80334`) builds `LangfuseTransport()` synchronously. Its
  `_create_client` imports `langfuse` and builds the client (`langfuse_transport.py:89-95`) because LANGFUSE keys
  are set.
- `initialize_production_agents` (`unified_supervisor.py:70809`) runs each agent's `on_initialize` on the loop.
  `WebSearchAgent` -> `WebResearchService.initialize` -> `_initialize_ouroboros_backend` imports a 28k-line module
  to get three names (`WebSearchExtractor`, `WebSearchConfig`, `SearchResultType`).
- Also inferred from log gaps, same family: `VisualEventDetector initialized - OCR, CV` at 22:21:27.878 after a
  1.6 s silence (stall 1.74 s at 22:21:27); AGI OS start (Ghost Hands `pytesseract` / AX init, 22:21:29.6-30.9,
  stall 0.69 s).
- **Duplicate module identity**: `agentic_task_runner.py` does not call `module_identity.unify`. The log has two
  logger names, `core.agentic_task_runner` (28 lines) and `backend.core.agentic_task_runner` (29 lines). Two
  runners were built: 22:20:35 by the supervisor, and 22:21:28 "Auto-creating runner instance" via
  `visual_monitor_agent.py:1700`. So the 5.7k-line module and its component inits ran twice.

Why the merged fixes missed it: #71048 and #71052 each removed the one frame seen in a dump:
- 13:16 dump 3 was `agentic_task_runner.initialize:786` -> `computer_use_tool` -> policy YAML parse. #71052 fixed
  that frame. The same `create_agentic_runner` chain now blocks one frame earlier, in `__init__`.
- 13:17:17 dump 5 was `visual_browser_agent.__init__` and 2026-11-24 21:47:24 dump 7 was
  `memory_agent.on_initialize` -> chromadb. Both are the same agent-init loop as today's dump 7.

`asyncio.wait_for(..., timeout=budget)` around these factories cannot bound synchronous work, so the "per-component
budgets" never fire.

Fix direction: the rule has to live in the seam that builds components, not at each frame.
- Component factories and `on_initialize` bodies whose work is import or construction run through the offload seam
  (`async_offload.call_off_loop` / `import_off_loop`). Only real awaits stay on the loop.
- `agent_initializer._initialize_agent` and the supervisor's integration steps call construction that way.
- Add a structural test: run the boot integration steps under a loop-slice monitor and fail if any single slice
  between awaits is longer than about 100 ms. That catches the next frame, not this one.
- Unify `agentic_task_runner`'s module identity.
- Move `WebSearchExtractor` out of `native_integration.py`, or import it lazily on the first search, off the loop.

### R2. Child processes created on the loop thread (fork of a 3.3 GB process): 1.48 s at boot, and in turns

Evidence:
- Dump 4: `BrowsingEngine.initialize` (`browsing/browsing_agent.py:98` `async_playwright().start()`) forks the
  Playwright driver with `asyncio.create_subprocess_exec` on the loop. It starts at boot through
  `neural_mesh/jarvis_bridge.py:493` -> `create_browsing_adapter` -> `get_browsing_agent()` -> `on_initialize`, and
  then launches headless Chromium ("[BROWSE-ENGINE] Initialized (headless Chromium)" 22:20:48.343). That is an eager
  browser at boot on a machine at 80%+ memory.
- Inferred for turns: `lean_loop.py:1660-1685` `_screencapture_fallback` does three things on the loop.
  - It forks `screencapture` with `asyncio.create_subprocess_exec` (`:1667`).
  - It decodes, LANCZOS-resizes, PNG-encodes and base64s the frame (`_encode_cu_frame` `:1619-1638`, called at
    `:1677`).
  - `_capture_cu_screenshot` (`:1309`) then calls the synchronous `_emit_perception_artifact` (`:1183-1231`):
    base64 decode, two file writes, and a `listdir`+sort+unlink prune.

  The capture source was `screencapture` (22:26:24 VisionTelemetry). The turns' `screen.capture` spans were
  3.0-4.9 s, with a 0.80 s stall at 22:26:23.

Why the fixes missed it: #71052 converted one site (`lean_loop._ensure_frame_server`), and
`tests/core/test_no_spawn_on_event_loop.py:140-161` is an allow-list of 14 named functions. On main,
`asyncio.create_subprocess_exec(` still has **530 call sites in 186 files**. Third-party code (Playwright) can never
be on such a list. CPython 3.11 uses `posix_spawn` only when `close_fds=False` and other conditions hold
(`subprocess.py:1825-1839`), and asyncio's default `close_fds=True` means a real fork every time.

Fix direction:
- Make it structural in the loop the kernel installs. In 3.11 `unix_events._make_subprocess_transport` is a
  coroutine, so a loop subclass can build the `_UnixSubprocessTransport` (which runs `Popen`) on a worker thread.
  Then every `create_subprocess_exec`, Playwright's included, forks off the loop, and the guard test checks the loop
  class instead of names.
- Separately, Playwright and Chromium start on the first browsing action, not at boot.
- Move the PIL encode and the artifact write in `lean_loop` to the offload seam.

### R3. Synchronous WindowServer queries on the loop in the situational-awareness loop

Evidence:
- Dump 6: `core_engine.py:1067` -> `_capture_environment_snapshot:1133` -> `native_display.main_display_size()` ->
  `displays()` (`native_display.py:40-49`: `CGGetActiveDisplayList`, `CGMainDisplayID`, `CGDisplayBounds` per
  display). This runs on the loop, and `update_topology` -> `_detect_displays` does it a second time per snapshot.
- It fired during the ghost-display reconnect ("[Ghost] reconnected existing display tagID 153" 22:21:17.8;
  "Updated topology: 2 displays" 22:21:16.05). Quartz display calls wait out a display reconfiguration, so the loop
  blocks exactly when the displays are changing.
- The loop runs on every `DISPLAYS_CHANGED`/`SPACE_CHANGED` (`_until_next_scan`). "[SAI-DISPLAY] Updated topology"
  appears next to several turn-time stalls: 22:23:26, 22:24:14/16, 22:28:41, 22:28:47. That link is inferred.
- Side defect: `changed = topology != self.display_topology` is always true, because the topology carries
  `'timestamp': time.time()`. So the "said only when it changed" log is said every scan.

Not covered by any merged fix (new frame). Fix direction: read the displays off the loop (offload seam), or better,
take them from the desktop-watch event that woke the scan (`desktop_watch` already parses displays, `_displays()`)
instead of asking WindowServer again.

### R4. The first spoken turn imports and builds the 10k-line command processor on the loop (1.48 s, recurring)

Evidence (inferred, no dump: the cap was reached):
- `mac_voice_loop.py:1312` `processor = self._processor or _default_processor()`. `:1585` imports
  `backend.api.unified_command_processor` (10,489 lines; its module body imports
  `vision.intelligent_vision_router`, line 98-103, and more) and constructs `UnifiedCommandProcessor`.
- Full log: the module-level line "[UNIFIED] Intelligent Vision Router available" appears for the first time at
  22:24:49.928, inside the first turn. "Processing" follows at 22:24:50.294, and the 1.48 s stall ends at
  22:24:50.386.

Recurring: 13:17:59 dump 7 is the same chain (`_on_turn` -> `_default_processor` -> `UnifiedCommandProcessor.__init__`
-> `DynamicAppController` scan). #71052 removed the scan but left the import and construction on the loop at the
first turn.

Fix direction: build the processor at `install()` time, before the microphone opens, with the import through
`import_off_loop` and construction off the loop. This is the same contract `_warm_first_turn` already has for the
spatial router and the brains.

### R5. GIL starvation during boot (dumps 1, 2, 8; the select-frame stalls)

Evidence: in dumps 1, 2 and 8 the main thread is in `select`, and busy Python threads are listed in the table above.
The mechanism is in the dumps:
- Imports "moved off the loop" still execute module bodies on worker threads. `marshal` of large `.pyc` files and
  `dlopen`/`PyInit` of C extensions (pygame in dump 2) hold the GIL for their whole duration.
- The second event loop in the neural-mesh worker runs chromadb's Rust client start and pydantic `.env` parsing
  (dumps 2-3).
- `ManagedThreadPoolExecutor` registration formats a full stack with source lines
  (`thread_manager.py:402`, `capture_stack` default on) for every pool created.
- Under paging (resident 0.7-1.3 GB of a 3.3 GB footprint), any page fault taken while holding the GIL lengthens the
  hold. This is why availability fell to 47.7% even though only 4 of the 8 dumps show loop code.

Why the fixes missed it: "off the loop" (#71048, #71052, #70990, #70992) means off the loop *thread*, not off the
GIL. It removes loop blockers, but it adds GIL holders running at the same time during boot.

Fix direction:
- Lower the number of concurrent GIL-holding boot jobs: one import or ML-warm job at a time, gated by the memory
  tier, instead of fan-out.
- Stop importing what boot does not use (R1).
- Turn `capture_stack` off by default in `thread_manager.register`.
- Retire the private event loop in `parallel_initializer.py:2712` (it also builds a mesh on a loop that is closed
  right after).

A native witness (`sample`-style, outside the process) is the only way to name a native GIL holder such as the one
in dump 8.

### R6. Turn-time stall during the speaker embedding, with every utterance embedded twice

Evidence (inferred: no stacks after 22:21:42):
- The 2.35 s stall ending 22:25:46.068 lies entirely inside the second ECAPA embedding of sample `515c12be`
  (22:25:42.96 -> 46.6, 3696 ms; the first run of the same audio took 2312 ms).
- The embedding runs in `asyncio.to_thread` (`ml_engine_registry.py:1161-1201`), so the loop code is not the
  blocker; this is GIL/paging.
- The same audio is verified twice per turn: `speaker_verification_service` at turn start, then
  `VoiceIdentity`/`VoiceGate` again. Pairs seen: 22:25:38 / 22:25:42, 22:27:43 / 22:27:45, 22:28:31 / 22:28:34,
  22:29:43 / 22:29:46.
- It also does not run on the single PyTorch thread that #71048 describes (it uses the default executor).

Fix direction: one embedding per utterance, keyed by the sample's sha and shared by the verifier and the gate,
running on the one PyTorch thread.

### R7. Turn-time stalls with no stack (cap reached)

These stalls have no stack: 22:21:59 2.34 s (skipped by the min-gap; the cap was already 8/8), 22:23:24-26,
22:24:14/16, 22:26:58-22:27:09, 22:28:11, 22:28:44 1.18 s and 22:28:46 1.91 s (right after "Closed Messages
(method=terminate)" at 22:28:41.9), and 22:30:00-10.

They cluster around app launch, activate and terminate:
- 8 of the 27 post-boot stalls fall within about 2 s of an "[AsrContext] 256 phrases sent" line. Chance would give
  about 2.4.
- Those sends follow `app_event`s. The same events fan out to 13 `desktop_watch` subscribers on the loop
  (`ambient_context`, `ghost_guard`, `ghost_placement` x3, `ghost_task`, `window_presence`, `system_event_monitor`,
  `phantom_hardware_manager`, `user_screens`, `continuous_screen_analyzer`, `frame_pipeline`), plus the SAI rescan
  (R3).

This is inference. The `_drain` build itself is off the loop. Unrelated to the stalls but new in #71054:
`AsrContextRegistry.note_transcript` (`asr_context.py:716-731`) calls `self.phrases()` (the full rank) on the loop
for every finished transcript. That is the work its own comment at `:690-693` says once held the loop 0.64 s. It
showed no correlation here (13 transcripts 22:22:09-22:23:21 with no stall), so it is latent, not a cause today.

What is needed: a stall budget split per phase in `stall_sampler` (boot and session counted separately), so
session stalls get stacks after a noisy boot.

## Recurring vs new (vs earlier sessions)

| Culprit | 11-24 21:44 | 11-25 10:52 | 11-25 13:16 | 11-25 22:19 | Fixed by |
|---|---|---|---|---|---|
| `/health` cold-imports `core.configuration` | yes | yes | - | - | #71048 (held) |
| ML engine load / Whisper warm-up inline | yes (15.4 s) | yes | yes | - | #71048 (held) |
| policy YAML parsed per call (`job_spec`) | - | - | yes x2 | - | #71052 (held) |
| calibration inbox stat / ledger follow submit | yes | - | yes | - | #71048 (held) |
| agentic runner build on the loop | - | - | yes (`initialize`) | yes (`__init__`, 5.10 s) | partial: frame moved |
| agent `on_initialize` / `__init__` on the loop | yes (memory_agent, voice_unlock adapter) | - | yes (visual_browser_agent) | yes (web_search_agent) | not fixed (per-frame) |
| first turn builds `UnifiedCommandProcessor` on the loop | - | - | yes (app scan) | yes (import+build) | partial: #71052 removed only the scan |
| spawn on the loop | - | - | yes (frame server) | yes (Playwright; screencapture inferred) | partial: 1 of 530 sites |
| Quartz display query on the loop (SAI) | - | - | - | yes | new |
| langfuse import in governance stack | - | - | - | yes | new |
| GIL-only (select) dumps | - | yes (10:57:41) | - | yes x3 | not addressed |

#70990 (MLConfig memory read) and #70992 (audio probe, bs4, FastCaptureEngine) culprits do not reappear.
Session totals (operator logs): 11-24 70 stalls, worst 18.60 s; 10:51 7 (short run), worst 6.03 s; 13:15 26, worst
4.76 s; 22:19 52, worst 5.10 s. Lowest availability rose from 20-24% to 47.7%.

## Evidence vs inference

- **Evidence (stack in a dump):** R1 (agentic `__init__` imports, langfuse, native_integration), R2 (Playwright
  spawn), R3 (Quartz in the SAI loop), and the GIL-holder lists in R5.
- **Inference (log timing, no stack):** R1 yabai probe and VisualEventDetector; R2 `lean_loop` screencapture and
  encode during turns; R4; R6; R7.

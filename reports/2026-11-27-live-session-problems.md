# Live session 2026-11-27 22:50-23:08 (main 834dc7efde) -- problems and root causes

Log: ~/Library/Logs/JARVIS/supervisor-20261127-225039.log (+ turn-traces.jsonl, loop-stalls.log)

## Startup (first boot 22:35)
S1 tests/integration/test_jarvis.py starts uvicorn backend on :8000 at IMPORT and process.wait()s forever -> orphans (3 found, 31 h old) held :8000.
S2 process_cleanup_manager._cleanup_orphaned_ports returns at once on macOS (disabled) -> orphans never cleared.
S3 J-Prime: trinity_siblings probes only base+/api/version (foreign 404 = "down" -> spawn); run_server.py silently falls back to another port and tells only itself; a copy that misses its ready budget stays running and the next bring-up starts another -> 4 copies.
S4 --restart runner ignores all signals + setsid -> Ctrl+C/terminal close never reaches the kernel; HUD Quit only closes the HUD. Stop = unified_supervisor.py --shutdown.
S5 trinity_event_bus._process_sync_files: Path.exists() on the loop (0.5 s under swap).
S6 9-minute boot under memory pressure (S1+S3 contributed).

## Live session (22:50-23:08)
L1 Wake name misheard -> 7 commands dropped ("drivers", "javas", "jar is"): addressed_agent -> agent_registry.route_by_wake_word = literal regex on the top transcript; no sound-alike match (spoken_names.words_alike exists), no recogniser alternatives.
L2 yabai not loaded by launchd -> ghost_persistence_manager.where_is (yabai-only) = UNKNOWN -> Notes window could not come back from the ghost display; spatial_awareness_agent / computer_use_bridge.get_current_context also yabai-only ("Failed to get spatial context"). Moving OUT works without yabai, back IN does not.
L3 That UNKNOWN is worded "the screens may be asleep" (ghost_placement.py:740) -> planner chased a wrong cause (caffeinate to wake displays, then asked the user to approve caffeinate), burned 10 planning rounds.
L4 False success: "bring Notes to front" returned success/already_focused while the window sat on the invisible ghost display (look_at_screen saw only Finder). Success judged by app focus, not by the window being on the user's display.
L5 Stale native module: fast_capture_stream .so imported at boot, rebuilt mid-session at 22:54 (sources changed) -> running process keeps the old .so without StreamConfig.skip_idle_frames -> ghost sight capture fails ("JARVIS's display cannot be seen"); its task exception also escaped unhandled (GlobalExceptionHandler).
L6 Cancel took 46 s: "never mind, cancel that" at 23:02:16, interact_with_app (native_app_control_agent vision loop) kept clicking until 23:03:02 -- no cancellation check between its steps.
L7 Notes edit never landed: app_hands 6 ops (press/list_menu/click/keys) "Notes did not change"; vision fallback "could not click note body text area". Focus never reached the note body (root not fully traced).
L8 Destructive edit not approved: "remove what's written there and put I like orange juice" audited as changes_local, not deletes -> no approval asked (intent_audit judges by locality, not by destroying existing user content).
L9 Planner plans commands the shell refuses: osascript run_command planned 6x, refused at RUN time by input_takeover; voice_deep_brain plan check validates args against contracts but never asks input_takeover -> wasted rounds.
L10 Second hearing never ran (21/21 turns "memory pressure warn"): second_hearing.listen needs deferred_bootstrap.memory_abundant(); a 16 GB Mac under normal use is never abundant -> D-3 and the D-4.4 confirm-back (and combined consent) never engaged live. Meanwhile VoicePin said "memory healthy" -- two memory judges disagree.
L11 Continuation merge doubles words: 22:57:16 "continues the words of the turn still deciding" produced the sentence twice ("...front okay yeah jarvis but notes notes notes notes not...") -> "notes notes notes" transcripts.
L12 Bluetooth speaker took the input: Bose Revolve+ SoundLink became the system input 22:55:05 -> raw tap stalled/restarted 3x, echo canceller cold (no seed for Bose), a turn lost its voice sample (49152 frames).
L13 Liveness unavailable on every turn (39/39): no liveness calibration through this microphone -> live_speaker actions only proceed because the gate is in observe mode.
L14 Owner voice margins thin: verified 0.20-0.52 vs need 0.20/0.27; own voice rejected twice (0.16, 0.18 -> "not sure it was you").
L15 Latency: 1.2-5 s at the start of every turn is unattributed ("has no name, before spatial_route"); deep first token 8-14 s; first sound up to 9.2 s.
L16 fast brain request with no user message ("malformed: fast-turn: the request has no user message") at 23:01:23 -- builder sent an empty request.
L17 'lease_notes' coroutine never awaited: voice_two_brain creates wait_for(lease_notes()) eagerly and cancels before it starts on turns that end early.
L18 Spawn stalls: screencapture/osascript spawns held the loop 370-640 ms (close_fds, rss 860-1121 MB) -- for d6's 6c.
L19 31 loop stalls, worst 1.71 s.

## From the operator's video (2026-11-28) + logs
L7 ROOT: cgevent_worker.py _PRESS_ACTIONS includes AXShowMenu; a Notes sidebar row offers AXShowMenu (no AXPress), so "press" opened the row's context menu (video 01:38-02:32), which then swallowed every key. Note body was NOT changed (nothing lost). Sent to af.
L20 "driver stack": "talking to my cousin drivers" -- a misheard name passed to the brain as a word (L1 family; misheard names reach the conversation as content).
L21 End of video was not a hang: the turn worked 83 s (23:05:38-23:07:01) with no progress speech after one "One second."; the summary came after the video ended. Two "One second." = two turns (the first was cut and continued, each got its own hedge).

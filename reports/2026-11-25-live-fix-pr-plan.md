# Live-session fix plan (from the 2026-11-25 22:19 session)

The operator approved this priority order: **#1 → #5 → #2/#3/#4 → #6 → #7**.
Root causes and evidence are in the three reports beside this file:
- `2026-11-25-live-rca_messages_yabai.md`
- `2026-11-25-live-rca_loop_stalls.md`
- `2026-11-25-live-rca_audio.md`

Every PR follows the four mandates. Nothing is hardcoded: thresholds and limits come from the policy file or learned
stores, and there are no sleeps, word lists or loosened test tolerances. Root causes only, reusing existing seams.
Every PR also gets adversarial tests, a mutation run on a green baseline, and a same-order comparison against main.

## Who owns what (file-disjoint)

| Lane | Session | PRs | Files it owns (nobody else edits them until it merges) |
|---|---|---|---|
| Voice turn | **trinity-ai-d6** | #1, then #5, then #6 | `backend/audio/mac_voice_loop.py`, `backend/core/voice_gate.py`, `backend/core/voice_two_brain.py`, `backend/core/task_budget.py`, `backend/vision/screen_question.py`, speaker-verdict code (`backend/voice_unlock/ml_engine_registry.py` embedding entry point, `command_identity.py` if the verdict lives there), and their tests |
| Desktop | **trinity-ai-af** | #2/#3/#4 (after the redactor PR, before Ferrari PR 2) | `backend/core/desktop_close.py`, `backend/ghost_hands/running_apps.py`, `backend/core/app_readiness.py`, `backend/ghost_hands/ax_windows.py`, `backend/ghost_hands/cgevent_worker.py`, `backend/core/computer_use_bridge.py`, `backend/core/yabai_service.py`, `backend/neural_mesh/agents/spatial_awareness_agent.py`, `backend/core/dag_execution_engine.py`, `backend/core/voice_deep_brain.py` (the planner's `after` field), `backend/core/desktop_open.py` |
| Audio daemon | **trinity-ai-d3** | D-2 first (playback flake), then #7 | `JARVIS-Apple/JARVISKit/Sources/JARVISAudio/*` (Ears, Mouth, AudioDaemon, AudioGraph, DanielVoice), `backend/voice/recognition.py`, `backend/audio/mac_audio_daemon.py`, `backend/core/supervisor/unified_voice_orchestrator.py` |

**Shared file:** `backend/core/ouroboros/governance/brain_selection_policy.yaml`. Each PR adds or edits only its own
named section. Rebase onto main before pushing; a conflict there is a section-level merge, not a design clash.

**Hand-offs between lanes:**
- #1 defines the speaker-verdict seam (three states, available once per utterance). #7's early-onset voice slice
  feeds that same seam later, with no change to #1's consumers.
- #6 touches `mac_voice_loop.py:1312` (first-turn command-processor build), so it waits for #1 to merge. It stays in
  the d6 lane unless af finishes #2/#3/#4 first, in which case af takes #6 and d6 hands it the voice-loop part.

## #1 (P0): every turn is judged; rejected speakers never act (d6)

- **Cause:** `mac_voice_loop.py:1219` skips the addressee check while the follow-up window is open. In
  `voice_gate.py:108`, observe mode lets a rejected speaker proceed. TV speech scored -0.003 (rejected) and still
  opened Messages.
- **Design:**
  - The policy defines a three-state verdict: `VERIFIED_OWNER` / `UNCERTAIN_OR_MISSING` / `CONFIRMED_REJECTED`. The
    boundaries come from the learned score distributions, not fixed numbers.
  - Every turn runs the addressee check. The follow-up window may only waive the wake word, never relevance or the
    speaker check.
  - Speaker verification runs **concurrently** with intent and planning, behind a **commit barrier**: no tool executes
    and nothing is spoken until the verdict is in.
  - `CONFIRMED_REJECTED`: no tool and no reply, even in observe mode.
  - `UNCERTAIN_OR_MISSING`: an unaddressed follow-up turn is dropped, and side-effecting desktop actions are refused.
  - One embedding per utterance, keyed by the sample, shared by the verifier and the gate. This also removes the
    duplicate embedding found in the stall report (cause 6).
- **Also in this PR (same file):** the cancel is acknowledged as soon as it's judged (`voice_two_brain.py:496/1231`,
  Messages report Q5). Making the long waits cancellable belongs to #2/#3/#4, which owns them.

## #5: nested budgets that can't shrink the turn (d6, after #1)

- **Cause:** `screen_question.py:78` opens a 3-call profile, and `task_budget.py:104-106` narrows the whole turn's
  budget from 40 to 3, permanently. The error names the wrong limit.
- **Design:**
  - `ContextVar`-backed **immutable `BudgetScope` frames** linked to their parent: effective =
    min(child remaining, parent remaining). A child's calls count against its parent, and leaving a scope restores the
    parent by construction. No mutable restore, so parallel steps can't race.
  - A refusal names the breached scope and its real cap.
  - When the summary call is refused, a structured, concise, bounded spoken summary replaces raw step text
    (`voice_two_brain.py:1637`), so the 65-second raw read-out can't recur.

## #2 / #3 / #4: show and close apps truthfully; effect-aware plans (af)

- **#2 Close:**
  - Separate `close_window` (Accessibility `AXCloseButton`; an unsaved-document sheet is reported, never auto-answered)
    from an explicit `quit_app`.
  - Spoken replies come only from the verified execution receipt, never from the goal text.
  - **Cause:** `desktop_close.py:323` can only quit, and the reply said "not quit".
- **#3 App identity and yabai:**
  - `running_apps.pid_for` (`:133-152`) resolves only regular, user-facing apps (activation policy *regular*), never
    `.appex` or XPC helpers.
  - `app_readiness` reports "not answering" separately from "launching".
  - Focus and open share one show-the-app path, and it includes reopen.
  - yabai guidance is attached (`computer_use_bridge.py:859-863`) **only** when verified window metadata puts the
    target on another Space. It goes in a typed field; the status sentence stays in the log.
- **#4 Plan barriers:**
  - Every capability declares its structural effect (`PURE_COMPUTE` / `MUTATE_DESKTOP` / `READ_DESKTOP`), built on the
    effect declarations capabilities already have.
  - The DAG scheduler inserts read-after-write barriers (a mutate step, then settle on evidence via the existing
    window-settle machinery, then the read). Independent compute steps stay parallel.
  - The planner's `after` field stays "results needed". Barriers are the scheduler's job, not the model's.
- **Also:** the readiness and placement waits stop on cancel, so a "cancel" lands in milliseconds.

## #6: one spawn seam and an unblocked boot (d6 after #5, or af; see hand-offs)

- **Cause:** 530 `create_subprocess_exec` sites fork a 3.3 GB process on the loop. Boot also builds components
  synchronously.
- **Design:**
  - **One seam:** the kernel's loop overrides `_make_subprocess_transport`, so every fork, third-party ones included,
    happens off the loop thread. The guard test then checks the loop class, not a list of names. A pre-forked spawn
    helper started while RSS is small is the alternative, to be measured before choosing.
  - The seam records each child's process group in StateDirs, reaps them at exit, and sweeps leftovers from a dead
    kernel at boot. That closes the gap that left the 12-hour `say` (see below).
  - `agentic_task_runner` is unified to one module identity.
  - Playwright/Chromium start on the first browsing action, not at boot.
  - `web_research_service`, `langfuse_transport`, `native_display` and the command processor are built off the loop.
  - The stall sampler gets separate dump budgets for boot and session.

## #7: audio, instrument first, then fix (d3, after D-2)

- **Instrumentation:** persist scrubbed per-word N-best for turns addressed to JARVIS, to explain the identical
  mishearing. Add per-buffer render-time vs scheduled-time to `speech_finished`, to prove or disprove that Mouth
  buffers queue behind Ears work on `AudioDaemon.swift:675`. Only if that is proven, move playback onto its own
  real-time queue.
- **Ring wrap (root fix):** take the speaker-verification slice at VAD onset (onset to onset + policy-defined window)
  instead of after the turn ends. That ends the 25 s ring wraps and gives #1 its verdict before the user stops
  speaking.
- Boot narration goes through the daemon once it's up, which removes the second voice path (`say` + `afplay`).

## The stray `say` (pid 35673): killed, and what covers it now

- It started at the 10:52 boot, **before** #71047 merged (13:00). Since #71047, every narration `say` and `afplay`
  runs under `run_bounded_async` with a per-line bound, in its own process group, and the group is reaped when the line
  overruns.
- **Remaining gap:** if the kernel itself dies (SIGKILL or crash) while a `say` is running, that child is left
  orphaned (parent launchd). `start_new_session` detaches it on purpose, and macOS has no parent-death signal. Closed
  by #6's process-group ledger plus the boot-time sweep, and made moot for narration by #7's move to the daemon.

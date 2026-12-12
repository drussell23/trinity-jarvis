# The Ghost Workspace

JARVIS works beside the user, not on top of them. Tasks run on JARVIS's own
virtual display ("JARVIS GHOST", a BetterDisplay virtual screen managed by
`backend/system/phantom_hardware_manager.py`). The user's screen, cursor and
focus stay theirs. When a task is done, JARVIS says so and can bring the
result to the user's display.

Plan approved by the operator on 2026-11-15. This document records the
design, the operator's four decisions, and what each part has built.

## Rules that always hold

1. **The user's screen is not touched without telling them first.** No focus
   change, no cursor movement, no window appearing on their display.
2. **Everything JARVIS says about a ghost task, it has verified.** A move, a
   click or a mode change counts as done when macOS reports it, not when the
   command returns.
3. **Any window JARVIS takes can be handed back.** That holds across a crash,
   a disconnect or sleeping screens.

## The operator's decisions (2026-11-15)

| # | Question | Decision (the operator's words) |
|---|---|---|
| 1 | A window on the user's screen now | "Ask first before pulling a window off my active display (unless my command explicitly told you to take or background that window)." |
| 2 | Last-resort coordinate clicks | "Allowed, strictly gated — only after every focus-free path ... has failed, gated behind HID idle verification and a brief spoken heads-up, with atomic cursor/focus restoration and immediate abort if I touch the mouse or keyboard." |
| 3 | Ghost display size | "Downsize from 5K to 1920x1080 at 1x scale ... zero hardcoded dimensions in code." |
| 4 | An app grabbing focus on launch | "Give focus back to my original app and window at once via event-driven restoration, accompanied by a brief spoken note." |

Decision 2 was superseded by the operator's rule of 2026-11-18: JARVIS never moves, warps, hides or borrows the user's cursor. The last-resort click is now posted to the app's own window (`pid_click`), so the idle wait, the heads-up and the restore it needed are gone with the cursor.

## What macOS allows (measured on macOS 26.6.2, SIP on)

- The whole ghost display can be captured while no physical screen shows it.
- A window on a hidden Space can't be captured and isn't visible to
  Accessibility. Reaching it takes one visible Space switch. JARVIS announces
  that switch and confirms each step (`yabai_space_detector`'s navigator,
  Step 1).
- Accessibility can press a button on the ghost display without moving the
  cursor.
- With the screens asleep there is no active display. yabai then answers `[`
  (an unterminated list), and ScreenCaptureKit lists no displays. JARVIS
  reports this as "screens asleep", never as an error or an empty desktop.

## The pieces

| Piece | Built on | Design | Part |
|---|---|---|---|
| One yabai transport | `desktop_truth` | Every `yabai -m` message goes over yabai's socket (`yabai_ask`). Callers that ran a process get the same process-shaped object (`yabai_message_process` / `yabai_message_run`). Shell syntax in a message is refused, never passed on. | 1 ✅ |
| Ghost geometry | `desktop_truth`, desktop watcher | `ghost_geometry.GhostGeometry`: the display's id, frame, visible frame and backing scale, read live. A capture pixel maps to a point by the capture's own size. A point off the ghost display raises `OutsideGhost`; it is never clamped. | 1 ✅ |
| Ghost display mode | `phantom_hardware_manager` | `JARVIS_GHOST_RESOLUTION` (points) and `JARVIS_GHOST_HIDPI` (default off) are applied after connecting, then confirmed from macOS's reading through ghost geometry. | 1 ✅ |
| Seeing the workspace | `FramePipeline`, native capture | The stream picks its display by CGDirectDisplayID and writes its own shared-memory ring (`ring_name`). One pipeline per display, no second capture loop. The extension is a kernel-built artifact (`native_build` "fast-capture-stream"). | 1 ✅ |
| Lease record | `ghost_persistence_manager` | Windows moved to the ghost display are recorded before they move. A record is dropped only on an answer: yabai says the window is gone, or it is on another display. Asleep screens or an unreachable yabai keep it (`where_is`). | 1 ✅ |
| Secure input probe | `secure_input` | Secure Event Input (and who holds it) plus the locked screen, read in about 0.4 ms. Unknown means "don't type". | 1 ✅ |
| Hands with zero focus | `app_hands`, `ghost_mode`, `cgevent_worker` | `ghost_mode.workspace_for` measures each goal: the window the hands read against the live ghost geometry. In ghost mode the app is never opened in front or brought forward; fields are written without focusing them (`ax_act` `quiet`); `focus` is refused; keystrokes go to the app's own process (`CGEventPostToPid`), and only into the control that visibly has its cursor. After every operation the user's front app is read: if JARVIS's app took it, it is given back at once with a brief spoken note; if the user changed apps, JARVIS follows. `operate(on_ghost=True)` refuses a window that is not there. | 2 ✅ |
| Keyboard safety (both places) | `secure_input` via the worker's `input_state`, `ax_view` | Nothing is typed or pressed while secure keyboard entry is on or the screen is locked, or while either is unknown. A password field (`AXSecureTextField`) is marked in every read, its value never shown, and never written; the worker refuses too. | 2 ✅ |
| Last-resort click | `pid_click`, `app_hands`, ghost geometry | Ghost mode only; only for a control whose Accessibility actions failed or that has none; the screen lease held; the screen unlocked. The worker posts the down and up to the app's process, addressed to one window (the control's own, or for a point the front-most window there, which must be the app's), at its window-local point: the cursor never moves and the user's app stays in front. SkyLight's post when it resolves, else the public one; the route used is reported. Never retried: whether it did anything is the next look. At a point (sight), a background app's control that offers a press is pressed instead; nothing is posted while the screen is locked. | 2 ✅ (cursor-free 2026-11-20) |
| Background launch and focus restore | `ghost_placement.launch_on_ghost`, `desktop_open.open_app(background=True)`, the desktop watcher | Launched with `open -g`, never brought forward. The watcher observes that app (`watch_app`; it never comes to the front, so it is otherwise unobserved) and reports each window it creates (`window_created`); the first, and any made within `JARVIS_GHOST_LAUNCH_GUARD_S`, go to JARVIS's display. An app that activates itself is given back at once on the watch's `app_activated` event, with a spoken note (decision 4). An app already running without a window is not waited on for a launch. | 3a ✅ |
| Fetching a window | `ghost_placement.to_ghost`, `desktop_open.move_to_display`, the Step 1 navigator | Decision 1 in code: a window on the user's screen moves only with consent (`NAMED` by the command, `ASKED` and agreed, or `OWN`: JARVIS's own launch); without it the answer is `NEEDS_CONSENT` with the question, and the asking is the task flow's (Part 4). The lease is written before the move; the move is the shared one (yabai `--display`, else Accessibility), sized to the ghost display's visible area, never brought into sight, and confirmed from the app's own answer. A window on a Space out of view: the one switch is said first, made by the confirmed navigator, and the user's Space put back. When the window moved was in front, the focus goes to the frontmost window left on the user's displays (the same app's other window, focused by yabai, when that is it). | 3a ✅ |
| Sight on JARVIS's display | `ghost_sight`, `sight_on_ghost.GhostScreen`, `native_app_control_agent`, `FramePipeline(display_id)` | The sight agent (the fallback for an app the hands cannot read) chooses its screen per goal. On JARVIS's display it activates nothing; looks only at that display, through ONE shared, reference-counted stream of it (the Ferrari engine: SCK into a shared-memory ring; a lease in `core.leases`: started by the first reader, let go the policy's `vision_loop.ghost_sight.linger_s` after the last, each display behind its own lock, stopped at the kernel's shutdown); takes each picture on evidence (the first frame after an action, an unchanged display within the step's budget being the answer) instead of a fixed pause; maps the model's position through the capture's own size into ghost geometry (refused off the display); clicks through the shared gate (`ghost_mode.gated_click`); sends keys and typing to the app's process, never under secure entry or into a field Accessibility shows is a password field; refuses scrolling (it moves the user's cursor); keeps the user's front app. Every refusal is said back to the model on its next look. On the user's screen the agent works exactly as before. | 3b ✅ |
| Task flow and hand-back | planner, narration, voice approval | "Work on this in the background" / "show me". Progress in the terminal, spoken milestones, "Done, want to see it?". Hand-back moves the window to the user's display and the Space in view, resized in proportion between visible frames, then focuses it. | 4 ✅ |
| Live session | — | With the operator: prove focus truly stays put. | 5 |

## Cost and efficiency (acceptance criteria for Parts 2–4)

Part 1 makes no model calls: geometry, capture, yabai, the lease record and
the secure-input check are all local. The model cost of the Ghost Workspace
is the brain turns its tasks take. The rule for Parts 2–4 is that ghost tasks
run through the machinery that is already economical. They add no new prompt,
model client or memory store, so they inherit its caching, local memory and
lane policy instead of a second copy of each.

| Part | Criterion | Built on | Verified by |
|---|---|---|---|
| Standing (now) | What changes every turn (desktop truth, ambient context, memory recall) stays after the system prompt's fixed front, so DoubleWord's cache keeps that front. The planner gets its notes in the user message. | `voice_two_brain.VoiceTurn._messages`, `voice_deep_brain`, `doubleword_provider.dw_cache_stable_system` (`dw_cache_economics.StablePrefixLearner`) | `test_voice_two_brain.py::test_what_changes_each_turn_follows_the_cached_front`, which fails with the cached front empty if notes move into it |
| 2 ✅ | The hands' ghost mode is a policy on the existing hands steps, not a new loop. Each step is the same brain turn through `voice_brain_lane`, with the same cache marking. Several operations per turn (#70851) stay the default. | `voice_brain_lane.stream`, `app_hands` (`app_step`) | `test_ghost_workspace_part2.py::test_the_brains_prompt_and_tool_are_the_same_on_either_display`: the system prompt and tool are identical in both places, and the hands call the lane. `cached_tokens` per task is measured in Part 5. |
| 2 ✅ | Where the hands work is a per-turn note in the user message, never the fixed prompt. (The note about the active lease comes with the task flow, Part 4.) | `ghost_mode.Workspace.note` | The same test: the note is in the ghost turn's user message only |
| 3a ✅ | Placement, background launch and focus restore are driven by events (desktop watcher, AXObserver) and confirmed by macOS. They take no model call and no periodic look at the screen. | `desktop_watch`, `desktop_open`, `adaptive_poll` | `test_ghost_workspace_part3a.py::test_placement_and_launch_run_on_events_and_answers_never_on_a_model`: no brain or vision client is reachable from placement |
| 3b ✅ | Vision stays the fallback: a model looks at the ghost display only when the hands cannot read the app, on the local J-Prime vision lane, honouring `JARVIS_PAID_LANES_ENABLED`. | `app_readability`, `voice_deep_brain._fits_contracts` (#70859), the sight agent's Mind-first request with Claude behind `_require_paid_lane` | The existing fallback gate (`test_vision_fallback.py`) now applies on the ghost display too (`test_ghost_workspace_part2.py::test_an_unreadable_window_on_jarviss_display_opens_sight_there`); a picture is taken only after an action (no polling look), and one stream serves every reader |
| 4 ✅ | A repeated identical request replays the hands' way that worked, turn by turn, with no brain call. Each step is kept by DESCRIPTION (the control's kind, name and container), never the id of one reading, and is rebound against the window as it is now. A control gone or matched more than once, or a state-changing step in a window whose structure changed, refuses the replay, and the brain chooses afresh. Replays live in their own keyspace (`ax_replay`), never mixed with the sight agent's plans; exact-request only (#70858). | `app_hands.bind_replay` / `describe_op` / `structure_of`, `step_plan_cache` keyspaces | `test_ghost_workspace_part4.py`: rebinding by description, gone / ambiguous / shifted refusals, two containers, a replay without a brain call, the keyspace |
| 4 ✅ | "What did you finish?" and "show me" are answered from local memory (the task's turn and actions, via `voice_memory.record_turn`, no new store) and the lease record, never by a model looking at the screen. | `voice_memory` (local RAG, $0), `ghost_persistence_manager` | Tests that these answers make no vision request |
| 4 ✅ | "Wait until it's done" waits on evidence: the ghost pipeline's motion detector and Accessibility events, bounded by `adaptive_poll`. No model checks in on a timer. | `FramePipeline` (`MotionDetector`), `adaptive_poll` | Tests that an unchanged ghost display produces no model request while waiting |
| 5 | Measured, not estimated: model calls, tokens and the cached share for each ghost task, from the turn traces. | `turn_trace`, `voice_brain_lane` (`cached_tokens`) | The live session's report |

## Vision models: each for what it does best (measured 2026-11-15)

DoubleWord is the vision provider, through J-Prime (the Mind decides which
model sees). JARVIS asks for a ROLE; J-Prime's roster
(`DOUBLEWORD_VISION_ROLES` in jarvis-prime/.env) names the model for it with
that model's own coordinate grid and reasoning setting. Measured on synthetic
1280x720 screens with known answers (an easy one; a crowded dark one with
14 px low-contrast text and the look-alikes "Share" / "Share Link"):

| Model | Read easy / hard | Locate error easy / hard | Judge | Seconds | Input tokens billed per image | Price ($/M in, out) |
|---|---|---|---|---|---|---|
| Qwen3.6-35B-A3B | 100% / 100% | ~3 / 4.7 px (answers `point_2d`) | 4/4 | 1-3 | 30-90 | 0.20 / 0.60 |
| Qwen3.8-27B | 100% / 100% | 0.2 / 2.3 px | 4/4 | 1.2-2.7 | ~915 | 0.20 / 0.60 |
| Muse-Glimmer-30B | 100% / connection reset | 0.2 / 1.6 px | 4/4 | 1.5-2.3 | 78 | not listed; 3 of 6 resets |
| gemma-4-31B | 100% | 13.6 px | 4/4 | 2.3-5.7 | 298 | not listed; "at capacity" (11-14) |
| LightOnOCR-2-1B (bbox) | blocked: real-time access refused for this account (403) | | | | | |
| Qwen3-VL-235B (11-14) | | | | 43-58 | | 0.20 / 0.60 |

The roles:

- **look** (read and judge a screen: the watcher, screen questions) --
  Qwen3.6-35B: as accurate there, and about a tenth of the billed tokens per
  image (~$0.00004 a look).
- **locate** (where to click: the sight agent) -- Qwen3.8-27B: twice as
  precise on the crowded screen, ~$0.0002 a locate; a click lands where it is
  aimed, so precision is worth it.
- Muse-Glimmer-30B is as good and can be added by configuration once it is
  priced and stable.

Every answer says which role and model served it and the tokens it billed;
`local_vision_client.position_of` reads a position in whatever shape a model
gives it (`{x, y}`, `point_2d`, a box).

## The watch engine (Part 3c: `backend/core/ghost_watch.py`)

"Watch Terminal for 'build passed'" now places the window with the consent
the command gives by naming it (`NAMED`), watches it through the one stream
of JARVIS's display, and climbs a cost ladder -- each rung only when the one
below cannot settle it:

0. a settled change, or no work at all: the stream's motion filter, a window
   already judged for this condition by any watch (a shared, bounded memo),
   and no look until the window has stopped changing;
1. the window's own text (its controls, read once per frame for every watch
   of it): free;
2. local OCR (`VisualEventDetector`), once per frame of the window for every
   watch of it: free;
3. a paid **look** -- never with the paid lane off, within the watch's cap,
   its app's learned interval (doubling after a look that saw nothing) and
   its fair share of the process's one look budget; a watch over its share is
   deferred (`look_budget_deferred`) and the free rungs go on.

The screen gate (`frame_gate`, caller `ghost_watch`, the strict profile)
refuses a frame before any rung reads it: a password field, secure entry, a
sensitive app, an unreadable window, a frame that changed while checked.

Which rungs a condition climbs is evidence, not a word list
(`ghost_watch_ladder.route`): a quoted literal reads text; the planner may
hint `observable_via` (`quoted_text` / `text_first` / `visual_first` /
`auto`); and what was learned for the app and condition (its canonical key,
numbers / times / paths made general and scrubbed) says `text_settleable` or
`visual_required` once the evidence has built up, re-checked when stale. An
unknown condition tries the free rungs first -- it still works with the paid
lane off -- and is looked at only on a settled change they could not settle.
A watch that will ACT needs two independent signals to agree (a free rung and
a look, or two looks; with no paid look possible, a free rung on two frames).
Each watch's outcome goes into
local memory (`voice_memory.record_turn`), the store the brains recall from.
The prompt cache saves little here: a look's text is tiny next to its
image; the memo, the motion filter and OCR-first are what keep watching
cheap.

## Observing JARVIS's display for O+V (Ferrari PR2-5b: `backend/vision/observation_service.py`)

The kernel observes its own display; O+V's vision sensor reads what was
observed, in its own process (the Senses → O+V design, 2026-11-28, section 4
and safeguard 1: there is no channel from the kernel to O+V).

- **Only while JARVIS already looks.** The service sleeps on the streams of
  the ghost display starting and stopping (`ghost_sight.streams_changed`,
  told after the stream registry changes) and, for each running stream, on
  that stream's commits (`ring_commits.watch`). It never starts a stream and
  never polls; with no stream it costs nothing. Commits that arrive while it
  works are one wake.
- **Each window on its own.** At a wake it asks the window server which
  standing windows are on that display (`desktop_truth.bounded_truth`) and
  observes each once per frame (`ghost_observation.Observer`): the frame
  settles, the window is gated (caller `vision_sensor`, strict profile, the
  frame's mark before and after), only that window's part of the frame is
  cut out and read (OCR in memory, then the redactor). A window another
  window overlaps is refused (`window_covered`), and one not in the frame
  (`window_not_shown`): its part would show pixels its own gate never saw.
  The window's controls are read once per frame for every reader of it,
  through the watch engine's shared frame memo.
- **Background work.** Each wake asks the memory authority
  (`memory_budget_broker.strained` at `BACKGROUND`); strained, or no
  authority, nothing is read, and the follower wakes again at the next
  commit or the authority's next word on pressure.
- **What is kept.** A clean frame and its redacted text, each 0600 in the
  0700 retention folder (`vision_egress.observation.retention`), and one
  structure-only record per observation in `observations.json` beside it
  (`backend/vision/observation_ledger.py`, the runtime's `BoundedLedger`):
  the gate's caller, profile and closed reason, the window's app and id, the
  frame's place in its stream, the run it was seen in, and the NAMES of the
  kept files. Never text, never pixels.
- **Who reads it.** O+V's sight sense
  (`intake/sensors/vision_sense.py`, on the one sense engine): what recurs
  across runs -- a defect refusal of the gate (controls unreadable, a window
  not in its frame, windows overlapping, one never still) by reason and app,
  or a clean frame whose text carries a deterministic error label (a
  traceback, a panic, an error dialog) by label and app. The text is read only
  for those labels and never carried on. Findings only, in every mode. The
  ledger is re-read whenever its file changes (`bounded_ledger`, read from
  O+V's process).
- **Configuration:** `vision_egress.observation.ledger` (`max_records`,
  `max_age_s`) and `.service` (`enabled`, `truth_timeout_s`). Not declared
  or malformed: nothing is kept or observed, said once. The kernel starts
  the service at `STARTUP_COMPLETE` as one tracked background task.

## VMSI and the Ferrari engine (surveyed 2026-11-15; Part 3c)

What the code calls them:

- **The Ferrari engine** was four capture paths sharing one nickname; three
  remain: the per-window SCK stream (`macos_sck_stream.AsyncCaptureStream`,
  used by the watcher's `VideoWatcher`), `FramePipeline` (the vision cortex
  calls it that; it streams the MAIN display, no `display_id`), and the visual
  monitor agent's `FastCaptureEngine` (window lookup only). lean_loop's
  "Tier 2" `frame_server.py` subprocess (main display only, writing
  `/tmp/claude/latest_frame.jpg`) is deleted (Ferrari PR2-3): tier 2 now starts
  `FramePipeline` through its one owner (`VisionActivator.ensure_vision`, a
  lease held by the asking task and let go `vision_loop.main_display.linger_s`
  after the last one ends) and reads its ring again. Since Part 1, `FramePipeline`
  streams any display by id, and since 3b a stream of a particular display
  never falls back to the main one; `ghost_sight` is the one stream of
  JARVIS's display.
- **VMSI** is the visual monitor agent: "watch X for Y" (voice), OCR-based
  detection (pytesseract + fuzzy match, no model), a Computer Use step to act,
  narration and a progress stream. Its "God Mode" hand-off already moves
  windows to the ghost display -- hidden-Space windows AND windows on the
  user's own Space, without consent -- through `yabai_space_detector`'s rescue
  / Shadow Realm paths (Space switches, AppleScript activation, Esc /
  Ctrl+Cmd+F keystrokes), keeps its own in-memory "boomerang" return list
  beside the disk lease, and watches a group of windows through
  `MosaicWatcher`: a whole-display AVFoundation capture of the ghost display
  that duplicates `FramePipeline(display_id)` with a second API.

Part 3c and Part 4 bring VMSI completely into the Ghost Workspace on the parts
already built, so nothing is duplicated. Both single-app `"watch X for Y"` and
multi-window `"watch ALL X windows"` (`ghost_placement.all_to_ghost` tiling +
`ghost_watch.watch(..., all_windows=True)`) now run on the Ghost Workspace when
JARVIS's display is present, and all four legacy agent paths are retired ✅:

1. ✅ Its window moves go through `ghost_placement.to_ghost` / `all_to_ghost`
   (consent: the command names the app being watched -- `NAMED`; anything else
   is asked; the lease written first; confirmed Space switch), replacing
   `rescue_windows_to_ghost_async` and `boomerang_register_exile_async`.
2. ✅ Its whole-display watching reads `ghost_sight` (the one Ferrari stream of
   JARVIS's display) instead of `MosaicWatcher` in `watch_app_across_all_spaces`
   and `_handle_ghost_resolution_change`; every window on the ghost display is
   read from that stream by its frame.
3. ✅ Its return of windows goes through `ghost_placement.hand_back` (Part 4),
   from the lease, instead of `boomerang_voice_command_async`,
   `boomerang_on_detection_complete_async`, or `ghost_manager.return_all_windows`.
4. ✅ Its act step routes through `ghost_task.act_on_ghost` (honouring
   `paid_lanes`, Accessibility hands first, then sight on JARVIS's display)
   instead of `_switch_to_app`, `YabaiAwareActuator`, or a Computer Use click
   on the user's screen.

## Pointer actions without the cursor (measured 2026-11-21, macOS 26.6.2)

One seam for every click, scroll and drag at a screen position:
`backend.core.cursor_free` (any screen) and `ghost_mode.gated_click`
(JARVIS's display) both end in the CGEvent worker, which posts the event to
the app's process, addressed to one window (`backend.ghost_hands.pid_click`).
Nothing is posted into the hardware event stream and the cursor is never
moved. `tests/core/test_nothing_takes_the_cursor.py` fences the files that
still take the cursor; the fence only shrinks.

What an app in the **background** does with a posted click is the app's
choice: it reaches a view only when that view accepts a "first mouse" click.
Each row was measured with the user's app in front, the cursor and the front
app read before and after:

| Target (in the background) | Posted left click | Accessibility press |
|---|---|---|
| AppKit button, or a view that accepts first mouse | lands (also double, triple, with a key held, drag) | lands |
| AppKit view that refuses first mouse | dropped in silence | not offered |
| Chrome page | lands, public and SkyLight post, at the exact point | the page is not in the background window's Accessibility view |
| Electron page (default `acceptFirstMouse: false`) | dropped | lands (`AXManualAccessibility`) |
| Electron page with `acceptFirstMouse: true` | lands | lands |
| Safari page (WebKit) | dropped | lands |

- No hover before the click, no primer click outside the content, and no
  making the window main changes a dropped click into a taken one.
- A right click and a scroll are taken either way. A posted pointer move is
  never delivered, so a hover is refused.
- Positions are global points: the page's own report of where it was clicked
  matched the posted point on the Retina display (2x) and on JARVIS's 1080p
  display (1x).
- So, at a point, a plain left click on a background app's control is made
  as that control's own press when it offers one (`"how": "press"`);
  otherwise it is posted, and a posted click to a background app says
  `may_be_ignored`. It is never repeated blind: the caller's next look is the
  evidence.
- **A posted event reaches an app behind the lock screen.** The worker
  refuses every pointer action while the screen is locked, or when that
  cannot be told.
- Not measured: Messages (Catalyst). Its window was on a Space that was not
  showing, where neither Accessibility nor yabai can reach a window.
- A window on a Space that is not showing is not in the on-screen window
  list, so nothing is posted to it ("no window of the app is at that point").

### A point read off a picture goes stale

Sight answers with a position in a picture. Between the picture and the
action the window may move, change size, go to another Space, close or be
covered, and the same point is then something else. So whoever takes a
picture takes `cursor_free.look()` with it (the windows on the screen at
that moment, front to back) and hands it back as `seen=` with every action
at a point read off that picture. The worker compares what the picture
showed at the point (every window holding it, down to the first ordinary
one) with what is there at dispatch (`pid_click.stale`):

| `refusal` | What happened since the look |
|---|---|
| `window_drifted` | the window moved or changed size (`was` and `now` frames are given) |
| `window_off_space` | it is no longer on the screen but still exists: another Space, minimised, hidden |
| `window_gone` | it closed (a menu or popover the picture showed counts) |
| `window_covered` | something else is in front of the point now |
| `window_unknown` | the windows could not be read: unknown is never "unchanged" |

Nothing is clicked at stale coordinates and nothing is followed to where the
window went: the next look finds the control. A button's release is never
refused (a button that is down is always let up). A caller with no picture
passes no `seen` and is judged, as before, by what is at the point when the
event is sent. The lean vision loop takes the look with each screenshot; the
step executor takes it when it reads its frame, before the seconds a vision
model spends finding the position.

Measured live (2026-11-21, a probe window, the real worker, cursor and front
app unchanged): as it was, the click landed; moved 60 points, resized, and
caught mid fade-out, `window_drifted`; another window over the point,
`window_covered`; a window that had left the screen and still existed,
`window_off_space`. A look was 5 windows, about 500 bytes.

## When JARVIS's display is attached, and how it leaves (measured 2026-11-21)

An attached ghost display is a part of the desktop the user cannot see. Two
facts make it safe, and neither is assumed:

- **Held.** A process bound to JARVIS (`backend/core/last_act.py`) detaches
  the display when JARVIS stops *or dies*. It watches JARVIS itself (kqueue
  `NOTE_EXIT`, and the parent-pid poll as a second mechanism), so a kernel
  that is force-killed runs no teardown and the display still leaves.
- **Apart.** macOS lists it as an active display, and it shares no border
  with a screen of the user's (`backend/system/user_screens.py` moves it to
  a corner): the pointer cannot slide onto it.

There is one way the display is attached
(`PhantomHardwareManager._attach_async`), whether it was just made, found
defined, restored by BetterDisplay at login, reconnected after memory
pressure, or reconnected by the reconciler:

1. The holder is started and **says it is armed**, on a pipe it was handed
   (`owned_process.readiness_pipe` / `announced`). Until its signal handlers
   are set a signal ends it unheard, so nobody counts on it, or signals it,
   before that word. If it cannot be armed, the display is not attached, and
   one found attached is detached.
2. Only then is it connected (`set -tagID=N -connected=on`).
3. macOS lists it (`CGGetActiveDisplayList`).
4. It is put in its mode.
5. It stands clear of every other display's border.

Each step waits on its evidence, never a fixed time. A display that does not
get there is detached again and `ensure` says which step failed. If macOS
keeps it on a border wherever it is asked to stand, it is not attached again
until the user's screens change (no attach/detach flicker on every recovery).

A release tells the holder to stop (once it has said it is armed), and then
waits for macOS to stop listing the display. A holder that cannot do it (it
never armed, it is already gone, its command failed) is not counted on: the
same command is sent from the kernel. After a release nothing attaches the
display again in that process.

| Live, this Mac | Result |
|---|---|
| `ensure` alone on a display that was defined and detached | attached at the corner (1440, 900), border with the user's screen 0, holder armed; 5.6 s, 3.7 s of it BetterDisplay starting |
| `release` called at once | detached in 0.64 s, holder's command ended with 0 |
| The owner killed with SIGKILL | macOS stopped listing the display 0.20 s later |

Before this, `ensure` answered True for a display that was defined and
detached, the reconciler attached one with a command of its own that held
nothing, and a release that came while the holder was still starting ended it
with SIGTERM's default action (exit -15), leaving the display attached.

## Consent in conversation (decision 1, Part 4)

A window on the user's screen moves to JARVIS's display only with consent,
and consent is the USER's, never the planner's (`operate_app` takes no
consent argument):

- **NAMED** -- the user's own command explicitly directs taking or
  backgrounding that window. The plan auditor judges what the words mean
  (`intent_audit.window_directive`: "take Spotify and play my playlist",
  "move Notes to the top", "put Safari on the second tab" are acting inside
  the app, not moving it) and must quote the user's words. Code checks that
  the quote is in what the user said and names the app; anything else, a
  fault, or no answer in time, is "not directed".
- Otherwise a **per-step record**: UNASKED -> AWAITING_USER_REPLY (the
  question asked; the deep task pauses with nothing about consent written
  into the step) -> GRANTED | DENIED | EXPIRED. Only the user's next words,
  judged a yes or a no that quotes their reply (`intent_audit.consent_reply`,
  run when the paused task is resumed), set GRANTED or DENIED. A resumed step
  proceeds only on GRANTED and uses it up; awaiting (resumed before an
  answer), denied, expired or absent moves nothing.

The sight fallback runs through the sight agent's leased entry, and a cursor
click requires the screen lease (`screen_lease.held_here`). Vision is
"available" only when the vision client can be asked and its paid lane is
on; unknown means unavailable. The per-turn lease note is bounded by the
desktop query budget and re-read only when the lease record's file changes.

## Part 3b findings

- **A stream of JARVIS's display could have shown the user's screen.**
  `FramePipeline`'s fallback when its shared-memory bridge failed was
  `screencapture -m` -- the main display, whatever was asked -- and the
  explicit `sck` / `coregraphics` backends cannot target a display either. A
  stream of a particular display (or window) now runs only on the bridge that
  can target it, and fails, saying why, otherwise.
- **The sight agent took the user's screen to work.** It activated the app
  (`osascript ... activate`), looked at the main display, clicked with
  `cliclick` / AppleScript at a point (the real cursor, never put back),
  typed through System Events into whatever was in front, and paused a fixed
  second between actions. On JARVIS's display none of that happens now.

## Part 3a findings

- **The watcher saw only the front app.** Its Accessibility observer follows
  whichever app is in front, so an app launched in the background, which
  never comes to the front, had no window events at all.
- **The existing "teleport to the ghost" moved windows with yabai's
  `--space`**, which does nothing with SIP on (measured 2026-11-13), and
  recorded no lease, so `ghost_guard` would have sent the window back.
  Placement is built on the move proven live (`--display`, else
  Accessibility) instead; the legacy callers are listed for a later change.
- **Every placement brought the window into sight**, and every open brought
  its app forward: right for the user's screen, wrong for JARVIS's display.
  The move is now one shared routine that never shows, and only the
  user-screen placement shows after it.

## Part 2 findings

- **Keystrokes always went to whatever was in front.** Typing without a
  writable field, and every shortcut, first activated the app
  (`activateWithOptions`) and then posted into the HID stream. Your keyboard
  and your front app were the hands' only way in.
- **Every goal opened its app in front**, even when the app was already
  running with its window elsewhere (`open_app` brings it forward).
- **Password fields were not marked.** A read never fetched `AXSubrole`, so a
  password field looked like any text field and could be written into.
- **An unreadable window on JARVIS's display would have opened the sight
  fallback**, and sight captures and clicks the user's main display: the
  wrong display, with the real cursor. On the ghost display that fallback
  stays closed until sight can work there (Part 3).

## Part 1 findings

- **Why the ghost display was 5K.** `_create_virtual_display_async` passed
  BetterDisplay only an aspect ratio, never `JARVIS_GHOST_RESOLUTION`, so
  BetterDisplay chose 2560x1440 HiDPI (a 5120x2880 framebuffer). The resolution
  was still recorded as applied. `set_resolution_async` then compared against
  that record and skipped real changes ("already at 1920x1080"). Both now judge
  by what macOS measures.
- **The capture extension could only see the main display.** It took "the
  first display listed" and the main screen's size, and treated any frame
  wider than 1600 px as "retina". At 1x on a 1920-wide ghost display, that
  would have written half-size frames into a ring whose header gives the full
  size. The ring's own size now decides: an exact copy, a whole-multiple
  reduction, or a counted drop.
- **`make install` put the modules in `backend/`**, one level above the
  package they're imported from. The loaded build was a hand copy, rebuilt
  by nobody when its sources changed.
- **The stranded-window audit erased its records on any failed check.** A
  boot with the screens asleep would have dropped every window's way home. The
  voice "bring my windows back" command told the user they "may have been
  closed".

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `JARVIS_GHOST_RESOLUTION` | `1920x1080` | The ghost display's size in points |
| `JARVIS_GHOST_HIDPI` | `off` | HiDPI rendering on the ghost display |
| `JARVIS_GHOST_MODE_CONFIRM_S` | `15` | How long to wait for macOS to report the mode |
| `VISION_SHM_FIRST_FRAME_S` | `5` | How long a stream may take to deliver its first frame |
| `JARVIS_CAPTURE_BUILD_JOBS` | (the kernel's job count) | Parallel compile jobs for the capture extension |
| `JARVIS_GHOST_CLICK_HOLD_S` | `0.02` | How long a posted click holds the button down |
| `JARVIS_POINTER_DRAG_STEPS` | `8` | Moves between a posted drag's down and up |
| `JARVIS_POINTER_DRAG_STEP_S` | `0.02` | The pause between them |
| `JARVIS_KEY_HOLD_S` | `0.02` | How long a synthesised key is held |
| `JARVIS_TYPE_CHUNK_PAUSE_S` | `0.01` | The pause between typed chunks |
| `JARVIS_GHOST_DISPLAY_LEAVES_WITH_JARVIS` | `true` | The ghost display is detached when JARVIS stops or dies |
| `JARVIS_GHOST_DISPLAY_HOLDER_READY_S` | `20` | How long the process that detaches it may take to say it is armed |
| `JARVIS_GHOST_DISPLAY_READY_S` | `30` | How long an attached display may take to be listed by macOS and stand clear of the user's screens |
| `JARVIS_GHOST_DISPLAY_LEAVE_GRACE_S` | (the detach command's own time, 15) | How long a release waits for the display to leave |
| `JARVIS_GHOST_DISPLAY_KEEP_APART` | `true` | The ghost display is kept off the borders of the user's screens |
| `JARVIS_GHOST_DISPLAY_CORNER` | (farthest from the menu bar) | The corner to try first |
| `JARVIS_GHOST_PLACE_CONFIRM_S` | `5` | How long a moved window may take to be seen on JARVIS's display |
| `JARVIS_GHOST_PLACE_POLL_S` | `0.05` | The first pause between those readings (doubling) |
| `JARVIS_GHOST_LAUNCH_WAIT_S` | `20` | How long a background launch may take to show its first window |
| `JARVIS_GHOST_LAUNCH_GUARD_S` | `20` | After it, how long the app's new windows and focus grabs are followed |
| `JARVIS_DESKTOP_WATCH_APPS_MAX` | `8` | Apps the watcher observes at once (beyond the front one) |

The watch's settings live in the policy, not the environment: `ghost_watch` in
`brain_selection_policy.yaml` (a watch at most, the idle wait, the text and OCR
thresholds, the memo bound, the settle and window-read bounds, the look caps,
intervals and shared budget, and the learning thresholds). What it learned is
kept in JARVIS's data folder (`ghost_watch/learned.json`, 0600).

The stream of JARVIS's display (`ghost_sight`) takes its bounds from the policy, not from the
environment: `vision_loop.ghost_sight` in `brain_selection_policy.yaml` declares `first_frame_s`
(how long a new stream may take to show its first frame), `first_pause_s` (the first pause between
readings of its ring, doubling) and `linger_s` (how long it outlives its last reader). Not declared:
the display is not seen, and a stream with no reader left stops at once. `ghost_sight.peek` and
`ghost_sight.changed_since` read a stream already running and never start one.
| `JARVIS_GHOST_WAIT_QUIET_S` | `2.0` | Quiet seconds on JARVIS's display before `wait_until_done` settles |
| `JARVIS_GHOST_WAIT_MAX_S` | `300.0` | Maximum seconds `wait_until_done` waits on events |
| `DOUBLEWORD_VISION_ROLES` (jarvis-prime/.env) | `look`, `locate` (measured) | Each vision role's model, grid and reasoning setting |

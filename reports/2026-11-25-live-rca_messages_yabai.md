# RCA: Messages "still launching" + yabai blamed + open-vs-look disagreement (live session 2026-11-25 22:28-22:30)

Main checked: 1144d6a8c0 (read-only; nothing in the repo was touched). Logs: supervisor-20261125-221909.log (full, JSON), -221912.log (operator view), turn-traces.jsonl, macOS unified log (runningboard, read-only), /tmp/claude/vision_telemetry captures.

## Correction to the starting premise

**The close did not close a window. It QUIT Messages.**

- Evidence: full log line 3091, 22:28:41.943, says `[RuntimeTask] Closed Messages. (method=terminate)`. The macOS unified log says `runningboardd ... MobileSMS ... :40880 termination reported by launchd` at 22:28:41.760, then `Removing process`.
- No Messages.app process existed again until `Now tracking process ... :99699` at 22:29:57.686. That launch was the later `open_for_user` step (trace span `app.launch_or_activate pid=99699`). `ps` today shows pid 99699 started at 22:29:57.
- The reply "The app itself wasn't quit and nothing was changed" is false. The brain wrote it from the goal text ("Do not quit..."). The tool result only said `"Closed Messages."`.

So at 22:29:48, "bring Messages to front" ran while **Messages.app was not running at all**.

---

## Ranked root causes

### RC1 (Q1). "Messages is still launching" was a status of the wrong process: a Messages extension whose display name is "Messages"

**Mechanism (file:line on main)**

- `backend/neural_mesh/agents/spatial_awareness_agent.py:714` calls `switch_to_app_smart`. It goes to `backend/core/computer_use_bridge.py:795`, `before = await app_readiness.observe(app_name)`, which sends `{"cmd":"app_state","app":"Messages"}` to the worker.
- The worker resolves the name at `backend/ghost_hands/cgevent_worker.py:458-462` (`_resolve_pid`), then `accessibility_resolver.pid_for_app`, then `backend/ghost_hands/running_apps.py:133-152` (`pid_for`).
- `pid_for` matches on every name in `names_of(app)`, including `CFBundleDisplayName`. Helpers are allowed whenever no regular app matches (`ranked`, line 147).
- Read from disk: `/System/Applications/Messages.app/Contents/PlugIns/Messages Assistant Extension.appex` has `CFBundleDisplayName = "Messages"`. It was running as pid 76367 (since 18:47). With Messages.app quit, the exact-name tier picked that extension.
- `backend/ghost_hands/ax_windows.py:511`: the AX `AXWindows` read of an app extension fails, so `ax` stays `"no_answer"`. Then `backend/core/app_readiness.py:155` (`if not facts.get("finished_launching") or ax == "no_answer": return Readiness(LAUNCHING)`) makes it LAUNCHING. That branch treats every non-answering process as "still launching", even one that finished launching hours ago.
- Because `before.state` was not `NOT_RUNNING`, the opener branch (`computer_use_bridge.py:810`) was skipped. `app_focus` tried to activate the extension, which can never come forward. The trace shows `front_ms 2146.9`, i.e. the whole `JARVIS_AX_ACTIVATE_WAIT_S`. `after.state` was again `launching`, so the result was FAILED (`computer_use_bridge.py:869-872`).

**Evidence**

- Trace audiod-343f1bea2472, span `app.focus`: `was=launching, state=launching, outcome=failed, front_ms=2146.9`. `classify` returns LAUNCHING only when `running` is true (`app_readiness.py:153`). Runningboard shows no Messages.app process between 22:28:41.760 and 22:29:57.686.
- Messages-named processes alive now: MessagesActionExtension (1159), "Messages Assistant Extension" (76367, display name "Messages"), MessagesBlastDoorService (85530/99759).
- **Inference** (strong, not directly logged): the resolved pid was 76367. The pid is not in the trace. The extension is the only running process whose bundle names include exactly "messages".

**About the brief's own scenario** (app running, zero windows; inference, not what happened here):

- `bring_forward` (`ax_windows.py:561-591`) unhides, unminimises, raises and activates. It never sends the reopen request, which is what the Dock click or `_do_app_launch` (`cgevent_worker.py`, "or, when it is running, reopen") does.
- A windowless running app would end `ready_windowless`, "in front" with no window (`computer_use_bridge.py:864-868`). The open path (`desktop_open` via `app_launch`) does reopen. The focus path does not.

**Fix direction (root cause, nothing hardcoded)**

- Name resolution for a user-facing app must come from what the system says the app is, not just any process carrying its name. Resolve only processes with a user-facing activation policy, or resolve by the bundle that `desktop_open.resolve` / LaunchServices finds for the name, then find that bundle's running instance.
- An extension or helper should never be the answer to "the app called X". When no such instance runs, the state is NOT_RUNNING and the opener runs.
- In `classify`, separate `finished_launching=True and ax=no_answer` ("not answering": hung, or not an app) from LAUNCHING. "Launching" must mean `isFinishedLaunching()` is false.
- Make focus of a windowless running app use the same reopen the opener uses (one "show me this app" path), so both capabilities behave the same.

### RC2 (Q2). Yabai's status is appended to any "not in front" failure, and the text is written as an instruction to the user

**Mechanism**

`backend/core/computer_use_bridge.py:852`:
```python
if after.state == app_readiness.READY_MINIMIZED_OR_OTHER_SPACE or not in_front:
    health = await yabai_health()
    ...
    else:
        from backend.core import yabai_service
        note = f"{after.said(app_name)}; {(await yabai_service.status()).said()}"   # 862-863
```

- Lines 859-863 came from #71051 (8bb17c96ee, blame-verified). The condition fires on `not in_front` for ANY state, here `launching`, where Spaces play no part. Only `READY_MINIMIZED_OR_OTHER_SPACE` with `elsewhere > 0` is a case yabai could fix.
- Line 872 then returns `note=str(reply.get("error") or note)`, and `spatial_awareness_agent.py:752` makes the note the step's `error`. The only "reason" the plan report carried was "Messages is still launching" (false, RC1) plus yabai's sentence.
- `backend/core/yabai_service.py:118-120` (`said()`) ends with an imperative aimed at a person: "Start it once with: yabai --start-service". The deep brain summarised the step failure verbatim and told the user to start yabai, even though the same sentence says yabai is not needed to bring a window forward.
- This went against the operator policy (`desktop.yabai_auto_start` false: yabai down is expected). The cancel summary repeated it (22:30:11 console line).

**Evidence**

- Full log lines 3215, 3216 and 3237: the error text.
- Final speech at 22:30:11: "yabai is installed but its service isn't running ... you'd need to start it once with yabai --start-service".

**Fix direction**

- Attach yabai's state only when yabai could have changed the outcome: the window is on another Space (`elsewhere > 0`), and the system could not take the user there.
- Carry it as a separate typed field (for example `cross_space_mover: not_loaded`), never concatenated into the failure reason. The cause of a failure must be the observed state of the app.
- `YabaiStatus.said()` is for the operator log. Its "Start it once with ..." text must not reach the brain's step report as an instruction for the user.

### RC3 (Q3). The look and the open ran IN PARALLEL. Both screenshots were taken before Messages had a window.

The capture was correct. The ordering was not.

**Evidence**

- `[DAGExecutor] Starting dag-e0b1028e13f8: 2 nodes, max_parallel=2` (line 3181) and `dag-124eb9b8215c: 2 nodes, max_parallel=2` (line 3267).
- Trace spans:

| Plan | Open step starts | Look step starts | Look captures | Window state at capture |
|---|---|---|---|---|
| First plan | `step.switch_to_app` at 4694.5 ms | `step.look_at_screen` at 4704.0 ms | `screen.capture` 4705.8 ms (+3000 ms); saved at 22:29:51.27 | `lean_loop` source=screencapture `p0002.png`; Messages.app not running |
| Second plan | `step.open_for_user` at 13618.3 ms | `step.look_at_screen` at 13619.5 ms | `screen.capture` at 13623 ms; saved 22:30:01.03 as `p0003.png` | Messages pid 99699 alive 3 s, no window yet |

- In the second plan, `app.wait_ready` lasted 9734 ms (cold launch under memory pressure). The window appeared at 22:30:08 at `[1440, 930, ...]`, off the user's display. `desktop_open` moved it to `[4, 30, ...]` at 22:30:09.733 and only then reported "in front".
- `/tmp/claude/vision_telemetry/1795674600894_p0003.png` (1280x800, the user's main display) shows only the JARVIS terminal. That is correct for 22:30:00.9.
- The "in front" claim was checked after the move (`desktop_open.py:704-713`: the window is placed, then seen on the user's display). The open did not lie. The look came ~9 s too early.

**Mechanism**

- The plan's step dependency comes only from the model: `after` is described as "Ids of steps whose results this step needs" (`backend/core/voice_deep_brain.py:209-210`). `_run_plan` (`voice_deep_brain.py:1354-1377`) turns `after` into `dependencies`. `DAGPlanner.build` (`backend/core/dag_execution_engine.py:157-172`) runs every step without dependencies concurrently.
- A screen read does not need the open's *result data*. It needs its *effect on the screen*, so the planner (GLM-5.3) left `after` empty twice.
- Nothing in the executor orders a step that changes the desktop against a step that reads it. The capability effects are already declared (`close_for_user`/`switch_to_app`/`open_for_user`: acts; `look_at_screen`: reads_personal, seen in the VoiceGate lines).

**Fix direction**

- Derive read-after-write ordering in the executor from the declared effects: a step that reads the screen or desktop waits for every earlier step in the same plan that acts on it. Say the same in the `after` description ("results or effects").
- Do not rely on the model to remember it.

### RC4 (Q4). Not duplicated routing: a sequential replan after the first plan failed, between two overlapping capabilities

**Evidence**

- `[ToolUse] Step 1: run_steps({... s1 "Open the Messages app and bring it to the front" ...}) -> FAILED` (line 3239). Then `brain.deep` at 10829 ms. Then `task.plan steps=2` at 13616 ms and `[ToolUse] Step 2: run_steps({... "s3", "goal": "Open the Messages app", "capability": "open_for_user" ...})` (line 3287).
- The deep brain retried another way. The first plan used `switch_to_app` (spatial_awareness_agent). The second used `open_for_user`. Each also carried its own parallel look (RC3).

**Root cause**

- Two capabilities both "show me app X", with different readiness and resolution paths:
  - `switch_to_app`: resolve by name via `pid_for`, then focus.
  - `open_for_user`: resolve the bundle, then LaunchServices launch or reopen, then settle and place.
- One of them is wrong for a quit app (RC1). The failure text (RC2) gave the brain nothing true to reason from, so it replanned.
- The replan also used up the turn's cloud-call cap (`spend_ledger.py:448-450`, "has made 3 cloud calls, its limit"). The progress line was then skipped (`voice_two_brain.py:782`).

**Fix direction**

- One "bring app X into view" path (open, reopen, focus, place) that both capabilities call, so the brain gets the same, true outcome whichever it picks.
- Fixing RC1 and RC2 removes the replan, and with it the budget exhaustion.

### RC5 (Q5). The cancel waited ~9.3 s at `voice_two_brain.py:496` because nothing can interrupt the step that was running, and the acknowledgement is spoken only after that wait

**Mechanism**

- `backend/core/voice_two_brain.py:1231` `if not await active.stop(REASON_CANCELLED)` calls `stop()` (lines 487-497). That runs `cancel_command(...)`, then `await self.done.wait()` at **line 496**. The cancel is cooperative ("a step under way is never cut off").
- The step under way was `open_for_user`, inside `app_readiness.settle` (`app.wait_ready`, up to `launch_budget_s()` = 10 s) and then window placement (~1.7 s).
- The DAG only checks the token between steps: node-0 COMPLETED 22:30:09.92, task INTERRUPTED 22:30:10.08. The cancel was issued at 22:30:00.837.
- Only after `stop()` returns does line 1233 `await self.voice.say(judged.say or _STOPPED_SAID)` speak.
- Before that, `mid_task_intent` (an LLM call) took 3.75 s. Total: first sound at 13.6 s.

**Evidence**

- Trace audiod-b49102c01baf: stalls at 6.0 s and 11.2 s, both `voice_two_brain.py:1231 in _route_mid_task -> :496 in stop -> locks.py wait`.
- Log lines 3274 and 3284-3286.

**Fix direction**

- Acknowledge the cancel as soon as it is judged, before waiting for the task to drain.
- Make the readiness and launch waits (`app_readiness.settle`'s `until` loops, placement polling) cancellation points: they are reads, so stopping them is safe.
- Do not use a cancellation as a blocking barrier for speech.

---

## Related findings (not asked for, but behind the incident)

1. **macOS "close the window" always quits the app.**
   - `backend/core/desktop_close.py:378-381` (`_mac_programs`) lists programs only, with empty titles. So `_resolve_close_target` (`runtime_task_orchestrator.py:1654-1700`) can only choose a program.
   - `close_mac_sync` (`desktop_close.py:286-333`) runs `NSRunningApplication.terminate()` (line 323).
   - The capability says "Close the program **or window** the goal names" (`runtime_task_orchestrator.py`, `@agent_action("close_for_user")`), but no window-level close exists on macOS.
   - This is what made Messages not running, and the spoken result then said the opposite.
   - Fix direction: list the windows (title per app, from the AX facts `app_state` already reads), close a named window via its AX close button or the `AXClose`-equivalent action, and keep quitting for requests that name the app. The result returns what was actually done (`quit` vs `window closed`), and the speech is built from that, not from the goal.
2. **The chatter was acted on although the speaker check rejected it.**
   - VoiceGate for audiod-343f1bea2472: `verdict=rejected conf=-0.00 ... mode=observe ... (proceeds)` at `live_speaker` for `switch_to_app` and `open_for_user` (lines 3164, 3182, 3268).
   - `JARVIS_VOICE_GATE_MODE` defaults to `observe` (`backend/core/voice_gate.py:105-120`), so a voice that did not match the owner opened Messages and screenshotted the screen.
   - The mid-task judge later called the follow-ups "murmuring along, likely reacting to something else in the room".
   - This is an operator policy decision. It is flagged, not changed.

## Back logs and git history

- No recurrence of "is still launching", the yabai-appended note, or `method=terminate` in supervisor-20261125-131530/131532, 105120/105121, 20261124-214452/214454, or the 20261123-* logs.
- 2026-11-23 095009/094725 had `Failed to switch to TextEdit: yabai_unavailable`. That is the earlier form that 743dd532bd's "how is never the outcome" change fixed. Different symptom.
- The yabai concatenation is new with #71051 (merged 2026-11-25 15:19, after those sessions). The 22:19 session is the first to run it.
- Parallel act+read DAGs were common on 2026-11-24 (12 DAGs with `max_parallel >= 2`, including window moves to the ghost display with 4 parallel nodes). I did not check whether any of their looks also beat their actions. The open-vs-look "not visible" pattern was not found elsewhere: the one 11-24 "not visible" hit was the Dock question and is unrelated.
- No merged fix in `git log -60` addresses RC1, RC3, RC5 or the macOS window close. On macOS, close has always quit the app: before #71033 (8487a3a4a1) it used AppleScript `quit`, and #71033 swapped that for `NSRunningApplication.terminate`. Neither version ever had a window-level close.

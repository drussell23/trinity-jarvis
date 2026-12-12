# RCA: live session 2026-11-25 22:19 (main 1144d6a8c0) — audio / voice faults

Read-only. Sources: supervisor-20261125-221912.log (operator), -221909.log (full),
turn-traces.jsonl, memory-guard-20261125-221952.jsonl, macOS unified log
(`/usr/bin/log show`, pids of jarvis-audiod), source on main. Back logs:
131530/131532, 105120/105121, 20261124-214452/214454.
E = evidence, I = inference.

Ranked by harm to the live goal.

---------------------------------------------------------------------------
## 1. (Highest) Room / TV speech run as commands in the follow-up window

### What happened (E)
- 22:29:41.4 a JARVIS line ended -> follow-up window opened (8 s default).
- 22:29:43.6 turn "she messages she must": no wake word, ASR confidence 0.177,
  min word confidence 0.008, speaker cosine -0.003 vs 0.196 -> REJECTED.
  Log: `[VoiceGate] ... outcome=refuse observed (proceeds) verdict=rejected ... mode=observe`
  (four times: speaker, live_speaker switch_to_app, look_at_screen, open_for_user).
  The brain planned "Open the Messages app ... list the people and conversations"
  and opened Messages (a conversation window in front; its title, a person's name, is withheld here), then looked at the screen.
- 22:29:47 "yeah she is" and 22:29:50 "yeah she is yeah she is" (speaker FAIL
  0.154 / 0.177) arrived while that task ran -> mid_task_intent called them a
  backchannel -> console "heard you following along" + "Done." (not spoken:
  lines sent 0). Those two were handled correctly; the harm was the first one.
- TV also stopped JARVIS: barge-in speaker match "verified" 0.27/0.30 against the
  processed-tap shadow (bar 0.20), e.g. 22:29:38.8 "paused-for onset -> stop".
  Operator's own verified turns scored 0.29-0.48; TV-ish turns 0.15-0.30. The
  calibrated bar (0.196) does not separate them.
- Recurring: 21:44 session has 9 "following along" lines; the 13:15/18:xx
  session answered dozens of TV turns ("the new york times ..." traces 18:08-18:19).

### Root cause (E, code)
- `backend/audio/mac_voice_loop.py:1219`
  `if wake_required() and not self.engaged() and addressed_agent(text) is None:`
  While `engaged()` (`:1202-1204`: a command running, a line speaking, or
  `now < _followup_until`) the addressee test is skipped ENTIRELY: any
  transcript becomes a command. The window is opened by every line end
  (`_voice_ended` `:1163`) and every command end (`:1372`), so with JARVIS
  talking in a room with a TV the window is open most of the time.
  Nothing in that decision uses the evidence that exists at that moment:
  the speaker verdict (ready ~0.6-1.0 s after the turn, before the plan),
  the recogniser's own confidence (#71055: 0.18 / 0.008 here), or the
  turn's wake-word absence. Speaker verification only feeds `voice_gate`.
- `backend/core/voice_gate.py:108` `_DEFAULT_MODE = MODE_OBSERVE`; jarvis/.env
  has no JARVIS_VOICE_GATE_MODE, so a REJECTED speaker "proceeds" for `acts`
  capabilities too. Liveness is "unavailable" for both mics ("no liveness
  evidence through this microphone (EarPods / MacBook Pro)"), so enforce at
  live_speaker would refuse everything — this is why observe is still on.

### Fix direction (root, nothing hardcoded)
- Make "addressed" a decision for EVERY turn, also inside the follow-up window:
  inside the window the name is not required, but the turn must be the owner's
  (speaker verdict from the processed/raw sample, already computed) and must be
  a request to JARVIS. Await the existing verdict future (as `_on_turn` already
  does for barge-ins) before dispatch; a `rejected` verdict inside the window
  = "heard, not for JARVIS". An unknown verdict + low recogniser confidence
  (learned per-mic distribution from settled turns, not a constant) asks
  instead of acting.
- Split voice_gate's observe so that `verdict=rejected` refuses `acts` /
  `reads_personal` even in observe mode (observe stays only for
  `liveness=unavailable`, which is the actual unknown). Rejection is evidence,
  not an unproven gate.
- Barge-in bar: learn it from owner vs non-owner score distributions per
  channel/tap (TV turns are labelled "not for JARVIS" and give the negative
  class), not the single calibrated 0.196.

---------------------------------------------------------------------------
## 2. task_budget_exhausted is NOT a looping plan: a step narrows the whole turn

### What happened (E)
- Reminders turn audiod-b785dd924c5d: cloud calls in order (turn trace):
  brain.fast (DeepSeek, hedge Haiku cancelled), brain.deep (GLM), step planner
  brain.fast, 5 x brain.fast inside step.operate_app (one per hands op: 5
  presses, 2 verified, 3 "verified=False" -> "Reminders did not change after my
  last 3 operations", the hands breaker working as designed), brain.deep
  re-plan = 9 calls. Then step.look_at_screen started (40203 ms) and every later
  call was refused: "has made 9 cloud calls, its limit".
- "she messages" turn: look_at_screen started at 4704 ms; the next call
  (11667 ms) was refused "has made 3 cloud calls, its limit".
- The policy's default is `max_cloud_calls: 40`
  (`brain_selection_policy.yaml:1060`); `screen_question` profile = 3 (`:1064`).

### Root cause (E, code)
- `backend/vision/screen_question.py:78` `task_budget.task_scope(profile="screen_question")`
  inside a voice turn's task -> `backend/core/task_budget.py:104-106`
  `existing.narrow(*limits(profile))`, and `narrow` (`:51-58`) permanently
  min()s the PARENT task's caps. After one look the whole voice turn has a
  3-call cap; it already had 9 (or 3), so everything after the look is
  refused: summary brain, re-plans. The error text ("9 cloud calls, its
  limit") hides that the limit is 3.
- Consequence: the summary call failed -> `backend/core/voice_two_brain.py:1637`
  says `deep.report.outcome(spoken=True)` verbatim: the planner's long step
  goals and the vision answer ("Did not work: Open the Reminders app and read
  all the user's reminder lists, reporting each reminder's title ...") for
  65 s until the operator barged in.

### Secondary (E/I)
- A read ("IntentAudit 0:reads") was planned as `operate_app` (hands loop, 1
  cloud call per op) instead of a look/AX read; 5 of 9 calls went to presses
  that could not change a read-only view. Planner choice, not a loop.

### Fix direction
- A profile on a nested scope must be a CHILD budget: its own cap for the
  calls made inside the scope, counted into the parent, restored on exit —
  never a permanent narrowing of the parent. (`task_scope` yields a fork whose
  `caps` = min(child profile, parent remaining); the parent keeps its own.)
- Name the effective limit in TaskBudgetExhausted.
- The fact fallback should say the step results in short spoken form
  (result_message only, not the planner's goal text), or a fixed honest
  sentence; and planner should route `reads` intents to look/AX, not hands.

---------------------------------------------------------------------------
## 3. Mishearing "set a reminder for four fifteen" -> "jarvis had a reminder for it"

### Evidence
- Trace speech: asr_confidence 0.7465, min_word_conf 0.2805, 6 words, 18
  alternatives (3 per word = the top-k bound), voiced 5048 ms, end_reason
  model p=0.989, endpoint_wait 256 ms, onset_delay 350 ms, preroll 3000 ms,
  not contaminated. Speaker verified 0.47. Processed audio SNR 50.1 dB, 55.6 %
  silence (trimmed 5304 -> 3760 ms).
- The operator said it twice; both recognised identically: 22:25:46
  "turn 039187DD repeats 18019938's words: its command stands
  ('jarvis had a reminder for it')". A deterministic error, not random noise.
- Same session, the word after the wake word is repeatedly wrong:
  "jarvis closed the reminder window" (min word 0.15), "jarvis closed
  messages", "jar was cancelled" (0.64), "jarvis cancel" (0.33).
- WHAT IT NEARLY HEARD IS NOT RECOVERABLE: per-word words/alternatives from
  #71055 are kept only on `Utterance.recognition` in memory; the trace keeps
  numbers only by design (`backend/voice/recognition.py:99-108`), no log line
  carries them, and nothing consumes `Utterance.recognition` yet
  (`backend/core/command_identity.py:164-166` is the only holder). So the
  weakest word (0.28) cannot be named from the logs.
- ~/.jarvis/asr_bias/sightings.json (462 bytes) holds none of
  remind/set/four/fifteen; the daemon's 256-phrase list is not persisted, so
  bias toward "Reminders" (an installed-app name) can neither be confirmed
  nor ruled out. (I)

### Inference
- Word-boundary coarticulation after "Jarvis": "jarvi[s s]et a" -> "had a",
  "close the" -> "closed the" — a recogniser/decoding issue at the wake-word
  junction, consistent across turns; "four fifteen" -> "for it" lost the
  number entirely at low confidence. Acoustics were clean (50 dB SNR, near-field
  EarPods after 22:24), so acoustics do not explain it.

### Fix direction
- Persist per-turn recognition evidence for ADDRESSED turns in an
  operator-local, scrubbed ledger (weakest word index + its alternatives), so
  this question can be answered next time; then act on it: a command whose
  min word confidence is in the learned low tail and whose verb/number slot
  is the weak word gets a confirm-back ("set a reminder for 4:15?") rather
  than a plan.
- Evaluate the wake-word junction: cut the wake word from the decoded span
  (re-decode from after the "jarvis" boundary) or bias the verb set from the
  live capability contracts (not word lists).

---------------------------------------------------------------------------
## 4. Playback gaps: 38 gaps / 30.9 s in 6.8 s; 31 / 12.6 s in 5.1 s

### Measurement is consistent -> the stall is real (E)
- Count: `Mouth.swift:715-717` — a buffer that is owed (mid-line, or queued
  behind a playing line) and arrives after the player ran past
  `nextPlayerFrame` adds `earliest - nextPlayerFrame`.
- 22:27:34 line = 3rd line of audiod-b73eb2fc0b56 (trace: sent 3, finished 2,
  played 873 + 2499 ms; the reply text was complete at 22:26:50.65; line 2
  ended 22:26:55.8). 22:26:55.8 + 6.8 + 30.9 s = 22:27:33.5 ≈ finish
  22:27:34.7. The line truly took ~38 s of wall time.
- 22:29:41 line = 3rd line of audiod-4cc01ba6fae4 (sent 3, finished 2).
  Also 22:31:55: 50 gaps / 21.5 s in 15.8 s (3rd line of audiod-b49102c01baf,
  sent 3 finished 2).
- Unified log of the live daemon (pid 95418): "Created a new in process
  converter 22050 Hz -> 16000 Hz" (Daniel's reference resampled for the ears)
  every ~1-2 s from 22:26:57 to 22:27:34.59 and from 22:29:34 to 22:29:41.37,
  ending within 0.1 s of each speech_finished: Daniel was in the "audible"
  state the whole time.
- Recurring: 18:19 (log 131530) 27 gaps / 4.7 s and 19 gaps / 17.7 s; not seen
  in 10:51 or 21:44 sessions (max 3 gaps / 121 ms).

### Where renders come from (E)
- Daniel in jarvis-audiod: `DanielVoice.swift:110-205` AVSpeechSynthesizer
  `.write` (`@MainActor` SpeechRenderer, shared main actor with
  `AppWatcher.swift:47`) -> AsyncStream -> `AudioDaemon.swift:675`
  `for await piece in await renderer.render(...)` on the AudioDaemon actor ->
  `onControl { mouth.add(buffer:) }` on the ONE audio-control queue — the same
  serial queue every Ears echo-reference read (`AudioDaemon.swift` MouthReference
  -> `Mouth.swift:1113-1135`, per-5-ms chunk, linear `anchors.last(where:)`
  `:819` over up to ~2k anchors) and every `isAudible` probe (Ears.swift:681,
  794, 963, 972, 1140, 1159; once per step) also runs on.

### Ruled out (E)
- Memory: "memory healthy (page-ins 255/s, 281/s)"; host 77-82 %, no trip.
- VPIO re-initialisation: VP "logparams" only at 22:19:53-55 and 22:24:17-24
  (EarPods switch), none during the bad lines.
- The ~32 s `jarvis-audiod devices --json` probes (host_topology.py:195; ~25
  short-lived jarvis-audiod pids) touch HAL/VoiceIO prefs but caused no VP
  re-init in the live daemon. (They do toggle "HAL Voice Isolation support"
  for the same bundle id — worth removing anyway, see below.)

### Cause (I — not provable from current telemetry)
Renders reached the player ~5x slower than real time only on the last line of
multi-line replies. There is no timestamp of when a buffer left the
synthesizer vs when `mouth.add` ran, so "synthesizer slow" and "pump starved
behind the control queue / actor" cannot be separated. The pump shares the
audio-control queue with O(span x anchors) echo-reference reads issued by the
Ears during playback (and at turn end, `Ears.swift:1283`, over a whole turn),
and shares the main actor with AppWatcher (app launch/activation bursts at
22:27 Reminders close, 22:29 Messages launch). Most likely: the pump's
per-buffer hops queue behind the ears' reference work. Confirm with one
measurement before changing anything:
- add to `speech_finished`: per-buffer (rendered host time, scheduled host
  time, player frame) -> max/mean control-queue wait and synthesizer rate.

### Fix direction
- Give the render pump its own path: schedule buffers without waiting behind
  ears work (ears take a snapshot of the reference/anchors and compute off the
  control queue; anchors searched by binary search on host time), and render a
  line ahead into the track before its start is due (schedule start once the
  measured render rate covers the line, from the learned rate, not a constant).

### "say overran the line's bound (voice=Daniel)" 22:20:28, 22:21:25 (E)
- A second speaker: the boot narration `UnifiedVoiceOrchestrator._execute_say_via_afplay`
  (`backend/core/supervisor/unified_voice_orchestrator.py:1195-1206`) runs
  `say -v Daniel -o file` then afplay, outside jarvis-audiod (no echo
  reference, no barge-in). The bound is `3 s + 2 x words/175wpm` (`:1357-1369`,
  policy `speech:` `bound_floor_s 3.0, bound_margin 2.0`) — it treats synthesis
  as proportional to audio length, but at 22:20-22:21 the boot had 2-5 s loop
  stalls and 0.3 GB free, and a cold `say` load is not proportional. Line
  skipped (correctly bounded).
- Leftover: `say -v Daniel ... jarvis_startup_49cydydx.wav "Loading intelligence layer."`
  pid 35673, PPID 1, started 10:52:02, still alive (11 h 47 m) — the 10:52
  boot-hang line whose process group was not reaped. Operator may kill it.
- Fix direction: once jarvis-audiod is up (it was, 22:19:47), boot narration
  speaks through it (one voice, one reference); the `say` path only when the
  daemon is absent.

---------------------------------------------------------------------------
## 5. raw_overwritten (no voice sample) 22:20:23, 22:23:17

### Arithmetic (E)
- The counter is in RAW-ring frames at the raw tap's rate, not 16 kHz:
  `Ears.swift:1279` `lostFrames: r1 - r0` where r0/r1 are `raw.frame(atHostTime:)`.
  Live mic format: "HW Format MIC: 1 ch, 48000 Hz" (unified log, pid 95418).
  - 970881 / 48000 = 20.23 s span; + 6.13 s read lag = 26.36 s > 25.0 s ring.
  - 663552 / 48000 = 13.82 s span; + 12.03 s lag = 25.85 s > 25.0 s ring.
  So: the counter is right (the message should say seconds), the turns were
  long (20.2 s = max_length 20 s + pre-roll), and the read came after
  ring - span seconds. Same in the 18:19 session ("capture gap: lost 960795
  frames", pre-#71053 name raw_lost: 7 in 131530, 2 in 105120).
- Ring size `AudioGraph.swift:215`: `maxUtteranceSeconds (20) + preRollCeiling
  (3) + 2` = 25 s, i.e. a max-length turn has ~4.8 s of headroom for the read.

### Why the read is 6-12 s after the turn end (E + I)
- The read is in the Swift daemon, not Python: `Ears.end()` (`Ears.swift:1160-1205`)
  feeds the rest to STT, runs `stt.finish()` (`:1167`), then
  `completePendingTurn()` -> `rawSample`. Python event-loop stalls (LoopSentinel
  lines) play no part; Python only logs the result.
- `readLagMs = (raw.framesWritten - r1)/rate`: the time the Ears are BEHIND the
  audio when they decide the turn. Turn traces show this lag is routine:
  finalize_ms median ~1.8 s across 409 traced turns, tail 14-37 s; this
  session's short turns 0.77-2.7 s, "end of speech -> words" 2.6-4.3 s.
- Both overwritten turns were TV monologues; the first was a CONTINUATION
  (the operator view shows the same TV text twice, the second longer):
  `Ears.swift:1107-1112` begins the continued turn at `last.start` and
  `begin` resets STT and sets `sttFed = start` (`:1138`), so up to ~20 s of
  audio is re-encoded in one `feedSTT` on the Ears actor, putting the Ears
  further behind real time exactly on the longest spans. (I: no per-step Ears
  lag telemetry exists to show the 6.1/12.0 s split.)

### Fix direction
- Do not depend on the ring outliving decision latency: copy the raw tap's
  span into the utterance as the raw tap delivers it (the ears already keep
  the processed history), so the sample exists at turn end whatever the lag.
- Report the ears' backlog (produced vs wall clock) per turn, and stop the
  continuation from re-decoding the whole previous turn (carry the STT state
  / decoded prefix instead of reset + refeed).
- Message: say the span and lag in seconds.
- Note: for "not for JARVIS" turns the sample is popped unused
  (`mac_voice_loop.py:1231`), so these two drops cost nothing today; the same
  arithmetic would drop a real long command's voiceprint.

---------------------------------------------------------------------------
## Unmerged origin/feat/asr-adaptive-frontend (1518d7a630, PR D-2)
(Local branch feat/asr-adaptive-frontend is at 178a2ae925 = no new commits;
the PR D-2 commit is only on origin.) Adaptive Silero start/continue bars
(asymmetric floor on idle windows, Schmitt hysteresis, near-field bypass),
per-mic quiet baselines, per-turn SNR and clipped_onset in the trace.
- #1 follow-up/TV: no. TV speech is speech to Silero; idle windows are rare
  with a TV on, and the never-deaf ceiling caps the bar. No addressee or
  speaker logic.
- #2 budget: no.
- #3 mishearing: diagnostic only (SNR, clipped_onset would show whether the
  verb after "Jarvis" was clipped); does not change decoding or bias.
- #4 playback: no.
- #5 raw_overwritten: no (ring sizing and ears lag untouched); a raised start
  bar might shorten some far-field turns, not the TV monologues.

## Related merged fixes checked
#71053 (counter + message), #71054 (bias compiler), #71055 (confidence to
Python, numbers only in trace), #71049 (brain told how it heard), #70871/#70913
(approval self-barge-in — not this). None address 1, 2, 4, 5.

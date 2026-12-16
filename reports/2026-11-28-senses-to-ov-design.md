# Senses → O+V: JARVIS improves from what it lives through (design)

Status: APPROVED by the operator 2026-11-28 (all of section 9; safeguards in section 11). Build order: section 8.
Author: trinity-ai-d6, 2026-11-28. Voice parts are for trinity-ai-d3, vision parts for trinity-ai-af.
Evidence: live session `supervisor-20261128-122355.log`, `turn-traces.jsonl`, the voiceprint ledger, and a read of
the O+V paper (§1, §5.1, Part XV, Principle 6) and the code that wires O+V into the kernel.

## 0. What was asked, and what is true today

The operator wants O+V to follow JARVIS's senses while JARVIS is in use, and to improve JARVIS from what they
show: the voice learner, what is on the screen, and the rest. The paper says the same (Part XV, "The Senses→Mind
Bridge"; Principle 6, detect → synthesize → graduate). Today none of it happens:

| Piece | Today | Evidence |
|---|---|---|
| O+V beside a live JARVIS | Not running. Ownership is `ov` by design, so the kernel skips its loop and intake, and nobody starts `ov`. | `lifecycle_ownership.DEFAULT_OWNER`; boot log: controller `mode=DISABLED`, "intake not up yet" |
| Voice → O+V | `VoiceCommandSensor` is mounted only behind a flag, and its envelopes are rejected (no target files). | paper defect 1; `intent_envelope._EMPTY_TARGET_FILES_EXEMPT_SOURCES` |
| Sight → O+V | `VisionSensor` reads a frame file whose only writer was deleted on 2026-11-27. | `b889874d51` |
| Hearing outcomes → O+V | `MishearingSensor` exists, reads the runtime's own ledger, and is the right pattern. It is disabled. | `brain_selection_policy.yaml` `mishearing_sensor.enabled: false` |
| Hands → O+V | `CUExecutionSensor.record()` is called in the kernel; the router lives in the other process. | `cu_execution_sensor.py:273` |
| Live voice learning | Exists in the runtime (`adaptive_enrollment`, one writer, strict guards). It learns only on a channel with an operator-enrolled anchor. | module docstring |
| "Graduate" | Missing. A landed change has no path to the running kernel and no proof it helped. | paper `:1077` |

The live session added the first concrete work for this system (section 4): the owner was rejected on 7 of 15 turns
on the MacBook microphone.

## 1. Two loops, never confused

"Improving in real time" is two different things. Mixing them is how a voiceprint gets poisoned or a running
kernel gets edited under a conversation.

**Loop A, reflex learning: same session, parameters only, inside the runtime.** JARVIS adjusts what it has
*learned* (a voiceprint, recogniser bias, an app's settle time) from evidence that passed that sense's own guard.
It changes no code. It already exists per sense, each with ONE writer and a ledger:
`adaptive_enrollment` (voiceprint), `asr_bias_ledger` / `hearing_outcomes` (words), `app_hands` settle ceilings,
`tap_shadow`. This design adds no second learner. It removes what stops the existing ones from learning
(section 4) and makes each one's ledger readable by Loop B.

**Loop B, structural learning: O+V, code and policy, across sessions.** O+V reads the senses' ledgers while
JARVIS runs, finds what is SYSTEMATIC, and proposes work through the one existing route
(`autonomy/proposal_inbox.route_proposal` → Goal Discovery's gate → the signer). It fixes in its sovereignty
worktree, proves the fix (VALIDATE, Iron Gate, SemanticGuardian, promotion gate), and the change takes effect at
the next start of the kernel, never inside a running one. Then the same ledger that raised the goal says whether
it worked (section 6).

Rules that hold for both loops:

1. **The runtime never imports O+V** (already stated by `MishearingSensor`). Senses write their own ledgers; O+V
   reads. A dead or absent O+V costs the runtime nothing.
2. **One writer per learned thing, one route per proposal.** No sensor writes a ledger; no producer signs a goal.
3. **Evidence, not a single event.** A goal needs recurrence across separate sessions (the mishearing sensor's
   `min_sessions` / `min_recurrence`), so one noisy evening is never a goal.
4. **What the user said and what the screen showed stay private.** A ledger entry is structure and numbers. Words
   appear only under `public_vocabulary`'s rule; names never; frames never leave through a ledger.
5. **A running kernel's code is not changed.** Landing waits for the kernel to stop (section 6).
6. **The guards are not a target.** The voice gate's marks, the voiceprint ledger, consent, the cage and this
   system's own gates are in the protected-zone manifest: O+V may propose a report about them, never a change.

## 2. The sense ledger contract (one engine, declared senses)

`MishearingSensor` already is this system for one sense: read the runtime's ledger → cluster by structure → rank
by recurrence × severity → gate on sessions → propose ONE class of goal through the inbox. Building four more
sensors by copying it would be four copies of the same engine.

- **Extract the engine** from `mishearing_sensor.py` into `intake/sensors/sense_sensor.py`: ledger read (bounded,
  off-loop through `cooperative_fs_io.offload`), clustering by declared key, ranking by declared weights, the
  session/recurrence gate, emission control (`emission_control.py`, shared token bucket), and the proposal call.
  `MishearingSensor` becomes its first declaration; its tests stay and pin the engine.
- **A sense is a declaration** in the policy file (`senses:`), validated like every other section and read through
  `policy_file` (one parse per change):

  ```yaml
  senses:
    mode: observe            # observe | propose | act  (section 5)
    hearing:   { reader: backend.voice.hearing_outcomes:records, cluster_by: [...], weights: {...}, proposes: regression_test }
    identity:  { reader: backend.core.voice_verdicts:records,   cluster_by: [channel, device, reason], proposes: finding }
    sight:     { reader: backend.vision.ghost_observation:records, ... }   # plus look outcomes, from turn_trace
    hands:     { reader: backend.core.causal_ledger:records,    ... }
    body:      { reader: backend.core.turn_trace:records,       ... }   # latency, stalls, spawns, memory
  ```

  Gates (`min_sessions`, `min_recurrence`, per-pass caps) are per sense and have no default in code: a sense whose
  section does not validate proposes nothing and says so once (the mishearing sensor's rule).
- **Readers are the runtime's own functions**, so a ledger's format has one owner. Where a sense today leaves its
  facts only in log lines (voice verdicts, spawn records, look outcomes), the missing piece is a ledger written by
  that sense's existing one-writer thread (the `turn_trace._writer` / `log_scrub` writer pattern), not a parser of
  logs.
- **What a sense may propose is a closed set per sense** (`proposes:`): a regression test, a finding for the
  operator, or a scoped code goal with declared target files (so no envelope is ever target-less; this is the
  root of paper defect 1, fixed at the producer instead of by exempting a source).
- **Event-primary, poll-backed** (the Gap #4 pattern): the ledger's writer publishes "sense ledger changed" on
  the bus O+V already consumes; a settle timer coalesces a conversation into one pass; the poll interval is the
  backstop. O+V absent: nothing queues, the ledger is simply read later.

## 3. Running O+V beside a live JARVIS

- **Ownership does not change.** `ov` owns the loop. The kernel does not grow a second governed loop.
- **The kernel brings O+V up as a sibling**, exactly as it does J-Prime and Reactor:
  `trinity_siblings` gains a declared third sibling (`ov daemon`, headless), so it inherits what Wave 1 built: the
  cross-process start mutex and lease (`sibling_lease`), `tethered_run` (it ends with the kernel), the children's
  ledger, the native spawner, "adopted: already running" when the operator's own `ov` cockpit is up.
- **Admission is the memory authority's** (`memory_budget_broker`, running since L10): O+V starts under a grant
  and is not started when the grant is denied (said once, retried when pressure eases, on the authority's own
  signal, never on a timer). This Mac was swapping at 14.8 of 16 GB; O+V must never be why a turn stalls.
- **It yields to the conversation.** Model lanes already carry priority (the DreamEngine log line: "lane wanted
  by live work — preempting dream"). O+V's work is background on J-Prime and under the goal-wide budget pools of
  PR 5; a spoken turn always preempts. `MemoryPressureGate` already caps its fan-out.
- **Mode is the operator's**, in the policy file: `observe` (sensors read, findings are reported, nothing is
  proposed), `propose` (goals reach the inbox and the cockpit; nothing runs unattended), `act` (the Sentinel's
  existing ceiling applies). The system ships in `observe`.

## 4. The senses

### Hearing: who is speaking (identity). First work item, from today's session.

Measured: MacBook microphone 0.06-0.25 against a mark of 0.196; AirPods 0.26-0.53; the same AirPods scored
0.58-0.82 at enrollment (2026-11-09). Seven of 15 turns were refused.

Root causes, for trinity-ai-d3 to confirm on the recorded samples after JARVIS stops:

1. **The print is keyed by channel, not by microphone** (confirmed by d3 on the ledger). Both enrollments were
   made through the operator's AirPods (the device name, which carries a first name, is withheld); the template is `jarvis-audiod v4` for every device the daemon opens, and
   nothing has been written to the print since 2026-11-09 (ACE has learned nothing, so a wrong device learned
   into it is a risk, not a cause of today's scores). A microphone never enrolled is compared with another
   microphone's print. The fix is the key: (channel, device profile). The ONE definition of a device profile is
   d3's, derived from the daemon's own profile fields (device key, transport, hardware rate; the route's format
   matters to an embedding), and `hearing_outcomes.mic_profile`, wake evidence and the bias calibrations share
   it. `enroll` REPLACES a channel's template today, so the device key lands BEFORE any new enrollment. A device
   without an anchor is said to the operator once, with the enrollment command.
2. **The sample is not the speech.** One refused sample was 84% silence (0.37 s of voice in 2.3 s). The verifier
   must be given the turn's voiced span (the daemon already reports `voiced_ms` and the speech bounds), and a
   sample under the verifier's own minimum is "not enough speech", which is not a rejection of the owner.
3. **Each turn is verified twice** (two identical verifications, two stored samples). One identification per
   utterance is already the rule (`voice_gate.SpeakerCheck`, "asked ONCE"); a second caller bypasses it.
4. **Refused samples are stored and counted as "learning progress"** by the legacy services. If anything reads
   them back, they teach the print the wrong voice. `adaptive_enrollment` is the one writer; the legacy counters
   and stores submit to it or are removed (`test_voiceprint_single_writer.py` extends to samples).
5. **Why the AirPods fell from 0.6-0.8 to 0.3-0.5** is not explained by 1-4. Candidates: the route's capture
   format (24 kHz raw tap today), the echo canceller's seed ("measured on MacBook Pro Microphone, input is
   the operator's AirPods (device name withheld)"), JARVIS's voice in the sample. This needs the samples, not a guess.

Loop A after the fix: each enrolled microphone's print follows the owner on that microphone, under ACE's
existing guards. Loop B: a `voice_verdicts` ledger (per turn: device profile, score, margin to the mark, voiced
fraction, sample window, liveness, outcome; no audio, no words) lets the `identity` sense find what is
systematic: a device with no anchor in regular use, a drifting margin on one device, refusals that cluster on
short samples. It proposes findings and regression tests. It never proposes a threshold or a print.

### Hearing: the words

`MishearingSensor` is enabled (it proposes only regression tests, each acknowledged by the operator). Today's
session heard a name as "drivers" three times; names stay in the private ledger by design, and reach the
recogniser through the runtime's own bias source (`asr_context.corrected_phrases`), which is Loop A.

### Sight (trinity-ai-af; reviewed by af 2026-11-28)

- **What O+V can see is JARVIS's own display, never the user's screen.** Observation scope is `ghost_only`
  (policy `vision_egress.observation.display_scope`, operator decision 2026-11-27). An error on the operator's
  screen is not sensed; it reaches O+V only through a look the operator asked for, as that look's structure.
- **On demand** ("what's on my screen"): the facts are already in the turn trace (`screen.capture`,
  `vision.chat`). Look-outcome records are emitted by `turn_trace`'s existing writer (no second writer): surface,
  latency, and the screen gate's caller, profile and closed reason. These looks run as caller `mind`, whose
  profile is `tainted_fields` only: secure input is NOT refused there, by design (a login screen stays visible
  for a task the user asked for). Whether a look was "used or corrected" is recorded only where a signal exists:
  the next turn is a correction or repeat (`hearing_outcomes`), or the look fed a hands operation whose outcome
  the causal ledger knows. Otherwise it is not claimed.
- **Continuously**: the watch engine and cost ladder (PR2-7, paused, saved at `~/paper-work/pr27-wip`) decide when
  JARVIS looks without being asked, as caller `ghost_watch` (strict profile arrives with PR2-7). "Real time" for
  sight is that engine, in the runtime.
- **O+V's `VisionSensor`** lost its producer. The source is `backend/vision/ghost_observation.Observer`
  (PR2-5a, #71139): the GATED reader. It reads only through `ghost_sight.peek` / `changed_since` (never starts a
  stream), runs the screen gate as caller `vision_sensor` (strict, checked before and after the read), reads text
  in memory through `redact_text`, and returns a frozen `VisualObservation` marked untrusted. The sensor never
  calls `ghost_sight` itself; a structural test pins that, like the no-capture-authority one.
- **The process boundary.** `ghost_sight`'s streams live in the kernel, and O+V is a sibling process, so the
  Observer runs IN THE KERNEL and hands off the way section 2 says (the runtime writes, O+V reads): an
  observations ledger (structure only) plus PR2-5a's retention folder (0700, files 0600, created exclusive and
  renamed into place; bounded by count, size and age; orphans swept). That folder is the replacement for the
  `/tmp` drop, and the retained clean frame is the ONLY pixel hand-off (rule 4's one exception, decision 6).
  The Observer yields only while a stream already runs (JARVIS working or watching on its display); otherwise
  the sensor is idle.
- **One OCR per frame**: the Observer reads through PR2-7's shared `FrameMemo` (same key: display, window, stream
  generation, content sequence), so a watch and the sensor read each frame once.
- **What O+V may make from an observation**: structure only (app bundle, closed reason, counts). Redaction
  removes secrets, not names or message bodies, so observed text never enters a goal, a prompt or a fixture.

### Hands

The causal ledger and `hands.op` spans already say which operation, on what kind of target, with what outcome.
`CUExecutionSensor` keeps its job; what changes is delivery: the kernel writes the hands ledger, the sensor in
O+V's process reads it (section 2), so no record waits on a router that lives elsewhere.

### Speech and body

Turn traces already hold first sound, gaps in playback, interruptions, replies closed early, unnamed time, and
each stage's duration; the stall sampler and the spawn seam hold the loop's and the spawner's. The `body` sense
reads them for regressions against the system's own recent history (a rolling baseline per stage, not a fixed
budget). Today's session gave three, found by reading which thread held the interpreter lock in each stall dump
(not the line the loop was caught on): the recogniser's phrase list re-scrubbing every remembered line after
every turn (2.0 s stall), `vision_intelligence_hub` imported on the loop (0.56 s), and the hot-reload file-hash
walk in `unified_supervisor`. That reading of a dump is itself what the `body` sense must do.

## 5. Privacy, cost and authority

- Ledgers are 0600 under StateDirs, bounded (size and age from the policy), scrubbed by the existing writer
  (`log_scrub`), and never carry audio, frames, message bodies or names.
- What reaches a model prompt from a sense is the cluster's structure and counts. A fixture with words follows
  the mishearing sensor's `public_vocabulary` rule.
- Paid lanes obey `paid_lanes`; each goal draws on PR 5's budget pools; the `senses` section caps proposals per
  pass and per day.
- Risk floors: any goal born from a sense is at least NOTIFY_APPLY; any goal touching voice identity, consent,
  the screen gate or the cage is refused at the producer (protected zones) and can only be a finding.

## 6. Graduation: how a fix reaches JARVIS, and how we know it helped

- **Landing waits for the kernel.** `main_promoter` fast-forwards local `main`, which is the checkout the kernel
  runs from. While a kernel holds that checkout (the supervisor singleton says so), a verified landing stays on
  its accumulation branch and is recorded as "ready". The kernel's own stop and `--restart` path applies ready
  landings before the next start. Nothing is reloaded in a running kernel; O+V's hot reload stays what it is
  (five of its own pure modules).
- **JARVIS says so**: "Two improvements are ready; they take effect when I restart", once, through the existing
  narration path, and in the cockpit (`/senses`).
- **Proof of effect**: each goal carries the sense, the cluster and the measure it was born from. After the
  landing, the same sense's ledger is read over the next sessions: the cluster stopped recurring (effective), or
  did not (the goal is reopened with that evidence; a second failure is a finding for the operator). This is the
  reachability ledger's registered → invoked → effective, applied to self-improvement, and it is the missing
  "graduate".
- **Rollback** is git's: one landing, one commit, revertible; the voiceprint has its own (`adaptive_enrollment.rollback`).

## 7. What can go wrong, and what happens

| Case | Behaviour |
|---|---|
| O+V not running, crashed, or denied memory | The runtime is unaffected; ledgers accumulate within their bounds; read at the next pass |
| Two launchers start O+V | One start (sibling lease); the other adopts it |
| Kernel dies | O+V ends with it (tether); swept at next boot if not |
| A ledger is corrupt or half-written | Lines are appended atomically by one writer; an unreadable line is skipped and counted, never fatal |
| A burst of one failure in one evening | Below `min_sessions`: no goal |
| A sense's declaration is invalid | That sense proposes nothing, said once; others unaffected |
| O+V's fix does not help | Detected by the sense's own ledger; reopened once, then a finding |
| A fix would touch a guard | Refused at the producer and again by the protected-zone gates |
| Landing while JARVIS runs | Held as "ready"; applied at restart |
| Paid lane out of credit | `economic_state` ends the op honestly; senses keep recording |
| Conversation needs the model lane | O+V is preempted |
| The operator's own `ov` cockpit is open | Adopted; the kernel starts no second one |

## 8. Order of work

Each item is its own PR, with mutation testing, a same-order comparison against main, and a live check.

1. **Voice identity root causes** (d3): device-keyed prints and anchors, voiced-span samples, one verification per
   utterance, no legacy sample store. Enrollment of the MacBook microphone and EarPods by the operator.
2. **Loop stalls from today** (d6): the voice coordinator's health check and the vision hub import, off the loop.
3. **The sense engine** (d6): extract from `MishearingSensor`; `senses:` policy section; `observe` mode; `/senses`.
4. **Ledgers the senses lack** (d3 voice verdicts; d6 body and look outcomes, both from `turn_trace`'s writer).
5. **O+V as a sibling** (d6): `trinity_siblings` declaration, memory admission, tether, adoption.
6. **Held landings and proof of effect** (d6): `main_promoter` waits for the kernel; restart applies; effect check.
7. **VisionSensor on the Observer** (af): after PR2-7 (the `ghost_watch` caller and shared memo) and PR2-5b (the
   Observer's caller in the kernel and the hand-off).
8. **Modes `propose`, then `act`**, each switched on by the operator after a live session in the mode before.

## 9. Decisions for the operator

1. **Starting mode.** Recommended: `observe` for the first live sessions, then `propose`.
2. **What may land without asking, in `act`.** Recommended: tests and documentation; all production code asks.
3. **O+V starts with JARVIS.** Recommended: yes, when the memory authority grants it; otherwise it stays down and
   says so.
4. **Enroll each microphone** (MacBook, EarPods) once the device-keyed print is in. Recommended: yes; it is what
   lets live learning work on them.
5. **Order.** Recommended as in section 8: the voice root causes first, so nothing learns from bad samples.

6. **May O+V's vision model read a retained frame of JARVIS's display?** Recommended (af): text first; pixels only
   under the sensor's daily cap, and only the gate-cleared retained frame.

7. **Claude Opus for O+V's hard phases** (operator's direction, 2026-11-28). The phase tiers of PR 5 decide which
   model each phase uses; the policy names Claude Haiku 5.5 and Sonnet 5.5 today and no Opus. Recommended: add
   Claude Opus 5.5 (`claude-opus-5-5`, $4 / $20 per million tokens) as the tier for PLAN, hard GENERATE and
   repair of sense-born goals; keep Sonnet 5.5 / Haiku 5.5 / J-Prime for exploration, triage and bulk reading;
   prompt caching on the stable prefix; every op inside PR 5's goal-wide budget. Opus 5.5 rejects requests the
   older models accept (a disabled or budgeted thinking setting, forced `tool_choice`, sampling parameters), and
   `providers.py` has 43 lines that mention one of them: the tier lands after those calls are checked against
   it, as a migration with its own tests, not as a changed model name.

**The end state (operator, 2026-11-28):** O+V does this work, not a Claude Code session. Mode `act` is the
target; `observe` is a one-session check of the ledgers. The operator is asked only about the guards (rule 6);
everything else lands under the Sentinel's ceiling, is proven by the sense's own ledger afterwards, and is
reverted when it did not help. The senses also raise capability goals (what the user asked for that JARVIS
could not do), not only defects.

## 10. Not yet verified

- Which bus direction exists today between kernel and O+V (the boot log shows O+V → kernel only).
- Whether the legacy sample stores are read back anywhere (root cause 4).
- The cause of the AirPods' fall from enrollment scores (root cause 5).
- Whether `CUExecutionSensor` records are lost under `ov` ownership or delivered late.
- The Observer has no caller on main; the kernel-to-O+V hand-off for observations is unbuilt; the `ghost_watch`
  caller is not in the policy until PR2-7 lands.

## 11. Safeguards the operator locked in at approval (2026-11-28)

1. **No kernel → O+V channel.** The runtime only appends to its 0600 StateDirs ledgers (atomic, one writer
   each). O+V's sense engine wakes on file-system events for those ledgers (the existing `fs.changed.*` watch
   that the Gap #4 sensors use; kqueue/FSEvents underneath), with a settle timer and the policy's poll as the
   backstop. O+V stopped or denied memory: no queue, no cost. This settles section 10's bus question: none is built.
2. **Model capability profiles, not model-name checks.** Each model's request contract is declared in the policy
   file (`thinking_protocol`, `supports_forced_tool_choice`, `supports_sampling_params`,
   `supports_prompt_caching`, ...). Every outbound call passes ONE pure `normalize_request_for_profile` seam in
   the client factory. Table-driven contract tests cover `claude-opus-5-5`, `claude-sonnet-5-5`,
   `claude-haiku-5-5` and J-Prime, plus prompt caching and PR 5's per-goal and daily ceilings. This lands before
   mode `act`.
3. **A landing can never brick JARVIS.** Before `--restart` applies ready landings it records
   `last_known_good_sha` in StateDirs. A restarted kernel that crashes or fails its health check inside the
   policy's startup window is rolled back to that commit, restarted, and reported as a finding. Each landing is
   stamped (goal, sense, cluster key, baseline measure, target files). A proof-of-effect revert is first dry-run
   (`git revert --no-commit`) in an isolated worktree and applied only when it is clean and the affected tests
   pass; otherwise it becomes a repair goal or a finding.
4. **O+V yields mid-session, not only at start.** `ov daemon` follows the memory authority's live pressure
   signal (`kern.memorystatus_vm_pressure_level` underneath) and the opening of a voice turn: at warn/critical or
   on a live turn it starts no new worktree test run and its model lanes are preempted.
5. **Capability goals carry their safety contract.** A capability goal needs recurrence across sessions or the
   operator's explicit confirmation (never one low-confidence turn, never a rejected speaker), and declares its
   plan-audit effect tier and `data_impact` (#71091). Guards stay finding-only at the producer and at the
   protected-zone gates.

Acceptance for every PR of this rollout: unit and adversarial tests, every non-equivalent mutant killed (the
equivalent ones listed with the reason), and a same-order comparison against main.

## 12. Carried over from the retired UAE (2026-12-16)

The Unified Awareness Engine family (`backend/intelligence/unified_awareness_engine.py`, `uae_*`,
`backend/autonomy/uae_context_manager.py`, the UAE Control Center clicker) was retired on the operator's word
on 2026-12-16: nothing live depended on it (its one reached output, the front app and window, came from
`backend/core/desktop_watch.py`; its runner hooks were broken; its reasoning graph's only caller named a
method that did not exist; its clicker moved the real cursor). (Not O+V's own `UnifiedAwarenessEngine` in
`backend/core/ouroboros/consciousness/`, which stays.) Two of its aims are worth keeping, built on today's parts:

1. **One shared "what is happening now".** Front app and window, what is on the screen, what the operator just
   said, fused for whoever acts. This is the sense ledger of section 2: each sense writes its own ledger, O+V and
   the runner read them; built on `desktop_watch` and the sight pipeline, not a separate engine.
2. **Remembering where things are in apps, for the hands.** Kept by a control's accessibility identity (its
   role, title and window binding), never by screen pixels, which a moved window makes wrong; and acted on by
   the cursor-free click (`CGEventPostToPid` into the window), never by moving the operator's cursor.

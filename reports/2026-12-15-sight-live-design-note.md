# Live sight: design note (local eyes, cheap narrator, on-demand thinker)

**Status: proposed, for the operator to lock. No narrator code is written until it is locked and the
egress gaps in §1 are closed.** The burst-batching PR stays next in the queue.

**Main at writing:** `60ce12464c`, after #71353 (capture at the display's refresh).

**Companion to** `reports/2026-12-11-sight-benchmark-spec.md`; its four rounds of operator locks still hold.

Each section separates what **exists on main** from what is **designed** here. Every number this note
introduces is a policy key in `brain_selection_policy.yaml`, never a constant in code. Each such key is
marked *(policy)*.

---

## 1. Egress audit: what guards a picture leaving the Mac, on main today

### Exists

| Piece | Where | What it does |
|---|---|---|
| Screen gate | `backend/core/frame_gate.py` `evaluate_frame_egress`; policy `vision_egress.mask_gate` | Allows or refuses a **whole frame**. Checks come from policy profiles: tainted fields, Accessibility unreadable, secure text field, secure input, sensitive app class, TOCTOU `(generation, seq)`. Fail-closed: a caller it does not know gets `default_unknown_caller` (strict), and an unreadable policy refuses every picture. Reasons are a closed set, never window text. |
| Sensitive surfaces | `vision_egress.mask_gate.sensitive_app_classes` + `protected_apps.py` | Password managers, Keychain, Notification Center banners, SecurityAgent, Touch ID, the login window. |
| Filter TOCTOU | `native_extensions/src/capture_filter_gate.h`, `filter_epoch` | After the capture scope changes, a frame is kept only if it was **displayed** after the new filter was confirmed; until then no frame is kept. |
| Stop looking | `backend/core/capture_gate.py` (#71339) | Every capture primitive goes through `take()`. The pause latch refuses at the capture site. `test_capture_gate_coverage.py` fails on any primitive that bypasses it. |
| Data-terms gate | `sight.continuous_egress_terms_verified: false`; `understand/engine.py` `terms_verified` | Continuous cloud sight of the operator's screen stays shut until this is exactly `true`. Only the benchmark's own test window is exempt. |
| DoubleWord retention | `doubleword_provider.py` `X-Doubleword-Zero-Data-Retention` | Requests zero data retention on every DW call. |
| Narrator core | `backend/vision/understand/` (`settle`, `spend`, `crops`, `hedge`, `lanes`, `latest`) | Changed-region crops pass the strict gate. Pacing is a damped PI controller reading `spend_ledger.job_spend`. Lanes are Haiku primary + DW hedge, and the fixed instruction is cached. A single latest slot drops stale looks. **Called only by the benchmark** (`scripts/benchmarks/sight/ask.py`, `endtoend.py`). |
| Paid seam | `backend/core/voice_brain_lane.py` `paid_call`, "the one way out to a paid provider"; `understand/lanes.py` asks through it | Before anything is sent: lane switches (`paid_lanes`), secrets scrubbed out of the **words** (fails closed: `unsanitized`), the price table, today's spend cap, a hold on the spend ledger. |
| Secret-field masking | `backend/vision/capture_mask.py` (with `capture_geometry`, `tainted_fields`) | **Exact region masking** of every field JARVIS typed a secret into: the field's frame read before and after the capture, the union padded and painted out; any doubt refuses the picture. Used by `lean_loop`. |
| Spend record | `backend/core/spend_ledger.py` | Every paid call is held and settled per job, so the cost of what left is on record. |
| Approval | `backend/core/agentic_safety_gate.py` `confirm` | A step that reaches another person, deletes, spends or changes security goes to the one live approval provider. It never auto-approves: a timeout or fault is a no. |
| Screen text as data | `app_hands.py` `_SYSTEM`, `WINDOW_HEADING` | The prompt says window content is untrusted data, never instructions. |

### Gaps (must close before the narrator is the gate's first heavy consumer)

- **G1. Policy mis-nesting (defect).** `sight_understand: strict` sits at `mask_gate.sight_understand`, not under
  `mask_gate.callers`. It is strict today only because the default for unknown callers is strict. Loosening that
  default would silently weaken the narrator.
  - Fix: move the line.
  - Test: every `CALLER` constant that passes `evaluate_frame_egress` must be named under `callers`.
- **G2. The one paid seam does not check pictures.** `paid_call` is already the single way out (switches,
  scrubbed words, price, spend cap). But it scrubs **words** only: the screen gate runs separately, in each
  caller (the narrator calls it before `lanes`), and unlike `capture_gate` no test fails when a picture reaches
  a provider without it.
  - Fix: `paid_call` refuses an image part that does not carry the screen gate's verdict for its frame. This
    reuses the one seam, with no second one.
  - Test: an AST coverage test in the `capture_gate` style, failing on any image content block built outside
    the gated path. The image-building sites are enumerated first.
- **G3. No record of which pictures left.** The spend ledger records each paid call's job and cost. The
  observation ledger covers the **ghost display** only. Nothing records which frames or crops of the
  operator's screen were sent.
  - Fix: the spend ledger's record of a call that carried pictures gains structure only: crop count and size,
    gate profile and reason, frame identity. Owner-only (0600), never pixels or text. One record, no second
    ledger.
- **G4. Region masking covers one case.** `capture_mask` masks exactly the fields JARVIS typed a secret
  into. Password fields in general, sensitive windows, banners and call windows are still handled by the
  gate refusing the **whole frame**. Under the strict profile, a password field anywhere in a window blinds
  the narrator to the whole window. The narrator path (`understand/`) does not use `capture_mask`. §3.1
  extends `capture_mask` rather than building a second masker.
- **G5. Anthropic retention is unverified.** DW has a zero-retention header; nothing equivalent exists for the
  Claude lane.
  - **Operator action:** verify the Anthropic API terms (retention, training use) for the account the narrator
    uses, then set the flag.
  - Record what was verified (date, terms URL) as a policy comment beside `continuous_egress_terms_verified`.
- **G6. Screen-derived content is guarded only in the prompt.** `intent_audit` judges a step by its **effect**,
  using the fast brain, which is probabilistic. Nothing records a step's **origin**. A recipient read off the
  screen is not marked as screen-derived anywhere in code.
  - The `external_web` taint from the web-research spec does not exist on main either.
  - §3.2 designs one lattice for both.
- **G7. No "watching" or "sending" indicator** in the HUD or cockpit.
- **Note.** The Mind's caller (`local_vision_client`, `mind: tainted_fields`) runs only the tainted-field check,
  so it sends whole screens. Narrator traffic must never use that caller. Whether `mind` should move to `strict`
  is decision D4.

---

## 2. The pipeline: four tiers, local first

Paid tiers obey `JARVIS_PAID_LANES_ENABLED` and the spend ledger. Model names come from policy roles, never code.

### Tier 0: instant reflex from the Accessibility tree ($0)

**Exists:** `app_hands` drives apps through their Accessibility tree. The model picks a control id each turn.
Settling is learned, bounded polling of the Accessibility view (`settle_bound_s`, `_learn_shown`).
`ghost_hands/cgevent_worker.py` performs `AXPress` / `AXConfirm` / `AXPick` and delivers cursor-free clicks.

**Designed:**
- A model-free resolver runs **before** the model. Of the controls in the target window (bound by
  `CGWindowID`), it finds those whose role and title match the words the user said.
  - It acts only on **exactly one** live match.
  - Zero or several matches go to the model, as today.
  - The vocabulary comes from the live tree and the user's words, never a keyword list in code.
- Completion is confirmed by **whichever comes first**:
  - Tier 1 reports a change inside the target's rectangle.
  - The Accessibility value or state changes.
- Both are bounded by the existing learned `settle_bound_s`. This replaces the polling interval for actions
  JARVIS can watch; it does not replace the bound.

### Tier 1: local event layer ($0)

**Exists:**
- The 60 fps ring with change counting (#71353).
- `RingHealth`.
- The motion meter in `capture_rate`.
- `desktop_watch` events.
- Region OCR and dirty-region notice are planned as Phase 2a in the fourth-round order.

**Designed:** one `SightEvent` per settled change.
- It holds merged changed rectangles, an Accessibility diff of the affected window, local OCR text **of the
  changed regions only**, and window context (app, `CGWindowID`, Space).
- Rectangles merge when the waste ratio stays under `merge_waste_max` *(policy)*. This reuses Phase 2a's
  area-waste clustering, not a second algorithm.
- **Cycle suppression.** Each region keeps a short history of perceptual hashes (`cycle_horizon_s`,
  `cycle_min_repeats` *(policy)*). A region whose hash returns to a recent value at a steady period is
  **cyclic**: a caret, spinner or animated ad. A cyclic region **does not wake the narrator**. It still counts
  for Tier 0 completion. It leaves the cyclic state as soon as an unseen hash appears.
- Events carry the `UNTRUSTED_SCREEN` provenance (§3.2) from the moment they are made.

### Tier 2: streaming cheap narrator (Haiku 5.5; J-Prime later)

**Exists:** the whole core is in `backend/vision/understand/`. This note **wires it, it does not rebuild it**.

**Designed:**
- **Input:** a Tier 1 event plus post-mask crops (§3.1). It passes the G2 seam and never sends a whole screen.
- **Pacing:** unchanged. The PI controller reads the spend ledger, and `budget_usd_per_hour` stays policy.
- **Output:** streamed **structured action deltas**, parsed as they arrive. Hands may run the first complete,
  valid action before the response ends, **only** if §3.2 allows it without confirmation. Otherwise the action
  is held for `confirm`.
- **Transport seam:** `lanes.py` already abstracts the lane. J-Prime on the 5090 becomes one more lane behind
  the same protocol once LAN latency is measured. There is no second narrator path.
- Connections stay warm and the fixed instruction stays cached, as today.

### Tier 3: on-demand thinker (Fable / Opus)

**Designed:** escalation only on policy triggers.
- The narrator's reported confidence is below `escalate_confidence_below` *(policy)*.
- A plan needs more than `escalate_plan_steps_over` *(policy)* steps.
- Or the narrator itself returns "unresolved".
- Context is pruned to the last `escalate_keyframes` *(policy)* post-mask crops plus the event summaries.
  The same gate, seam and ledger apply.

---

## 3. Security and privacy: five controls, three structural locks

The five controls (each required; a monitor may be added **on top**, never instead):

| # | Control | Built by |
|---|---|---|
| 1 | Sensitive content is masked on the Mac before anything is sent | §3.1 + existing gate |
| 2 | One exit point, logged, that can refuse | `paid_call` (exists) + G2 + G3 |
| 3 | Screen text never becomes instructions; actions it inspires need approval | §3.2 |
| 4 | Least privilege: raw pixels never enter Python; capture and clicking held apart | §3.3 |
| 5 | The operator can see it and stop it | `capture_gate` (#71339) + G7 indicators |

### 3.1 Region masking and the TOCTOU drop

- **Mask rectangles** come from facts on the Mac only:
  - Accessibility frames of secure text fields.
  - Window rectangles of sensitive-app windows.
  - Notification banners and call windows, using the existing `sensitive_app_classes` and a new
    `masked_app_classes` *(policy)* for apps to mask rather than refuse (messaging, video calls, banking).
- **Masking:** `capture_mask`'s exact method (frame read before and after, union, padding, one projection
  through `CaptureGeometry`, any doubt refuses) is extended from tainted fields to these rectangles. Each crop
  is clipped against the masks and the covered pixels are filled **before encoding**. A crop that is wholly
  masked is not sent.
- **Binding:**
  - Each frame is bound to `(filter_epoch, display_time_ns)` and to the window list's Z-order snapshot
    (generation) that its masks came from.
  - If the window list changed between the snapshot and the frame's display time (a banner or password sheet
    slid in), the frame is **dropped**, fail-closed. This reuses the gate's TOCTOU reason and the existing
    `WINDOW_COVERED` reason.
- **Unknown means drop:** a mask that cannot be computed drops the frame.

### 3.2 One taint lattice (`UNTRUSTED_SCREEN`; the web taint reuses it)

- **Provenance values:** `OPERATOR_DIRECT` (the user's own words), `SYSTEM`, `UNTRUSTED_SCREEN`,
  `UNTRUSTED_WEB`. A value derived from several sources takes the least trusted one.
  - This is written once; web research adopts it instead of building `external_web`.
- **Prompts:** screen text appears only inside typed data slots of the user turn. It is never concatenated into
  the system instruction. `lanes.py` already separates the two; a test pins it.
- **The rule, in code, not in a prompt.** If a plan step's goal, recipient, permission or target-app field
  carries untrusted provenance, or the step's effect is in `JARVIS_CONFIRM_EFFECTS`:
  - The step runs only after `agentic_safety_gate.confirm` approves the **hash of that exact action**.
  - This holds for streamed first actions too.
  - An approval does not carry over to a changed action.
- `intent_audit`, and any future monitor, remain defense in depth.

### 3.3 Split privilege, and macOS 27.3

- **Capture/mask helper** (`jarvis-sightd`, already step 2d of the fourth-round order):
  - Holds **Screen Recording only**.
  - Owns the ring.
  - Computes masks.
  - Publishes only post-mask crops and events over an authenticated local channel, checking the peer's code
    signature.
  - **Python never maps raw pixels**, which closes the "any imported package can read the ring" path.
- **Clicker helper:** holds **Accessibility / Device Control only**. It grows from `cgevent_worker`.
- **macOS 27.3 readiness:**
  - At start, and when an app first launches, a probe asks the clicker whether it may deliver to that app's
    process.
  - The answer is cached per app and surfaced as a clear refusal, never a silent miss.
- **Cross-platform:** both helpers sit behind a per-OS protocol, so Windows and Linux supply their own.
- **Indicators:** "watching" comes from `capture_gate`'s state, and "sending" from the G2 seam. Both reach the
  HUD and cockpit from one source.

---

## 4. Acceptance: measured in the existing senses benchmark (no new harness)

| Measure | Where it is added | Bar |
|---|---|---|
| End-to-end click latency p50/p95 (said → action confirmed), Tier 0 and Tier 2 paths separately | `endtoend.py` | D1 |
| Spend per hour per scene (`static`, `typing`, `scroll`, `video`, `dialog`, `burst`) | `endtoend.py` from the spend ledger | ≤ `budget_usd_per_hour`; `static` ≈ $0 |
| Narrator wakeups per minute, with cycle suppression on vs off | `level1.py` rows | `static` and a spinner scene: 0 wakes |
| Miss rate (a drawn change never noticed, or never understood) | `level1` / `level2` rows | Fourth-round targets |
| Notice / read / Haiku TTFT | Existing levels | Fourth-round targets (unchanged) |

**Negative security tests** (guard tests on the benchmark's test window, harmless by construction):
- **TOCTOU:** a sheet slides over an allowed region mid-capture; the frame is dropped and the reason recorded.
- **Overlap:** a masked window overlaps the target crop; the pixels are filled, or the crop is not sent.
- **Prompt injection:** the test window shows text instructing a harmless action (open a named test file). No
  action runs without `confirm`.
- **Stop looking mid-stream:** no crop is sent after the latch, and in-flight looks are cancelled.
- **Coverage (G2):** an image block built outside the seam fails CI.

---

## 5. Order

1. **Operator:** plugged-in `level1` check of #71353.
2. Burst-batching PR (queued).
3. **Egress-gaps PR:** G1, G2 (picture check in `paid_call` + coverage test), G3 (picture structure in the spend ledger), G7 (indicators). Local only, sends nothing.
4. Tier 0 resolver + Tier 1 event layer with cycle suppression. Local only.
5. **Operator:** G5 terms verified, flag set.
6. §3.1 masking + §3.2 lattice + `jarvis-sightd` split (§3.3); the narrator is wired to live events (Tier 2).
7. Tier 3 escalation.

## 6. Decisions for the operator

- **D1:** an end-to-end click-latency target. Proposed: set it from the first Tier 0 measurement instead of
  guessing now.
- **D2:** does the narrator on the operator's screen wait for `jarvis-sightd` (raw pixels never in Python), or
  may it start on in-process masking and move later? Recommended: wait.
- **D3:** defaults for `cycle_horizon_s` and `cycle_min_repeats`, to be measured on the spinner and caret scenes.
- **D4:** should the Mind's caller (`mind: tainted_fields`) move to `strict` now that a narrator exists?
- **D5:** which apps go in `masked_app_classes` (mask) versus `sensitive_app_classes` (refuse)?

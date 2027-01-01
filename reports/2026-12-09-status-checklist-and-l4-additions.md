# JARVIS and O+V: status checklist

Started 2026-12-09 · last updated 2027-01-01, main `3042586096`

**How to read it**
- **Status:** ✅ merged on main (not the same as tried live) · 🟡 built, not merged · 🟠 partly done · 📝 designed, no code · ❌ not started · 💡 an idea, not counted until you OK it
- **Dates:** the line under an item is its newest note and the day it was written. An item without one reads as it did on 12-29, when all 285 were checked against the code. On 01-01 only the items touched by the 42 pull requests merged since were checked again.
- **Older notes** and the lists of merged work are in `reports/2026-12-09-status-checklist-history.md`.

---

## ⭐ What comes next: the priority list (2027-01-01)

In order. Get one real job finished first, because it shows what is really in the way. Then give O+V less memory to carry. Then give it more work.

**1. Get one real job finished**
1. 🟡 **The Claude cutoff.** A $0.075 limit built into the code cut three Claude answers short on 12-31, and $0.27 of $0.33 was wasted. The fix is written and in testing.
2. 🟡 **The new cockpit.** It shows what O+V is doing, with which provider and model. You approved the look on 01-01. In testing; then v2 is switched on.
3. 🟡 **The 60-second quit.** O+V did not stop when asked and was force-closed. The fix is committed locally.
4. ❌ **One live run with one small job,** plugged in and with Low Power Mode off. Fix whatever stops it, and repeat until a job lands.

**2. O+V's memory** (Memory Sovereign, section 13)
5. 🟡 **Share one search model** instead of a copy in each place. Built; waits for the voice change.
6. 🟠 **Move the code map into its own program** that closes when idle. Started. Then code search by meaning comes back on.
7. ❌ **Ask before loading anything big,** and wait if there is no room.
8. ❌ **Give memory back while waiting** for Claude or DoubleWord to answer.
9. 🟠 **Use no memory when there is no work:** save its place, close, and come back. Being written.
10. ❌ **A memory limit for JARVIS and O+V** that every change must pass before it is merged.

**3. More and better work**
11. ❌ **Split big jobs** into smaller ones.
12. 🟠 **Let the senses suggest work,** one sense at a time. They may propose since 12-31; no run has shown it yet. Hearing comes later.
13. ❌ **Earn more freedom** as O+V's work proves reliable.

**What would change the order:** if memory is what stops the live run, part 2 moves up. If the first job is too big, step 11 moves up.

**Side gaps:** some DoubleWord models have no price yet (you confirm them), and the documentation sensor (DocStaleness) stays off for now.

## 📊 Where things stand

| Part | Items | ✅ merged | 🟡 built | 🟠 partly | 📝 design | ❌ not started |
|---|---|---|---|---|---|---|
| 📋 Product PRD | 19 | 1 | 0 | 11 | 1 | 6 |
| 🧠 Memory Sovereign | 77 | 29 | 0 | 23 | 7 | 18 |
| 👁️ Live sight | 27 | 12 | 0 | 11 | 3 | 1 |
| 🧭 North Star | 54 | 28 | 0 | 14 | 4 | 8 |
| 🖥️ O+V cockpit | 108 | 41 | 0 | 38 | 13 | 16 |
| **All** | **285** | **111** | **0** | **97** | **28** | **49** |

**Merged but not proven live:** the spending limits, the questions about money, the senses' proposals and O+V landing its own work have passed tests, not a real run. The newest O+V landing found on main is from 2026-10-22.

## ✋ Waiting for you

- **Product PRD:** P1 first-sound target · P2 footprint budget · P3 which senses get autonomy first · P4 which senses ship in consumer v1
- **Live sight:** the data terms (G5) are yours to verify. D1 and D3 wait for a first live measurement.
- **Cockpit:** may the "words kept" half of the turn-block privacy item be dropped? You decided on 12-12 that the quote line is a summary, never the exact words.
- **Windows:** your own check of #71326.

Settled since the last version: D2 (wait for `jarvis-sightd`), D4 (covered by the sending rule), D5 (sensitive apps stay refused), the cockpit's quote line (a summary) and quiet senses (one dim line). #71311 is closed.

---

## 🎯 The longer road: five senses together on the 16 GB Mac

Written 12-16; it is the order for the senses, and the priority list above comes first. Steps 2–4 are partly done since (see Sight and Memory Sovereign).

1. **Measure first.** The plugged-in level-1 run of #71353 (now). Then 💡 Capture 4 (Memory Sovereign), so the next memory work is ranked by data.
2. **Sight, local first:**
   - the burst-batching PR;
   - the egress gaps G1–G3 and G7;
   - Tier 0 (Accessibility reflex) and Tier 1 (event layer);
   - you verify the data terms;
   - masking, the taint lattice and `jarvis-sightd`;
   - then the narrator.
3. **One helper per boundary, shared by every sense (DRY):**
   - the live-sight note's capture/mask helper (`jarvis-sightd`) is Memory Sovereign's **B3** (OCR and JPEG from the frame ring) and five-senses change **(5)**;
   - its clicker helper is **B4** / **(9)** (one Swift hands helper). Build each once.
4. **Memory:**
   - Phase A's rest (A3 the loop only decides, A4 budgets and QoS, A5 one owner each, A6 events and stretching timers, A7 O+V standby);
   - then the tiers (Tier 0 in `protected_zones.yaml`, the ladder in policy, one truth file, 0 MB standby, the kernel footprint budget).
5. **Hearing:** ECAPA to Core ML inside audiod (five-senses change (3), B2). Then hearing back on (North Star).
6. **Together:** the senses benchmark's "together" run on this Mac: all five senses at once, measured against each one's budget. Then the Ghost Workspace.
7. **Autonomy:** North Star money and trust, then cockpit L4 (§18.3), per sense.

---

## 📋 Product PRD (2026-12-16): 19 requirements, proposed, for you to lock

What the five senses together on the 16 GB Mac must do, and the one measured run that accepts it: `reports/2026-12-16-product-prd-five-senses.md`. The PRD holds no statuses, so nothing is kept twice.

✅ 1 · 🟠 11 · 📝 1 · ❌ 6

**Hearing**
- 🟠 H1 a voice turn never affected; the voice path is Tier 0 (Tier 0 is declared; nothing acts on its list yet)
  - *12-29:* The tier0 zone naming the voice path is on main and O+V gives way to a live voice turn, but no shed ladder reads the zone's components, and no run has measured that a voice turn is unaffected.
- ❌ H2 the speaker check in Core ML inside `audiod` (Memory Sovereign (3), B2)
- ❌ H3 hearing back on as a sense (North Star)
- ❌ H4 a time-to-first-sound target set from measurement, and met (no bound set; measured p50 2.9 s, worst 7.0 s)

**Sight**
- 🟠 S1 capture at the display's refresh; a still screen nearly free (#71353)
  - *12-29:* The rate envelope is on main; the capture core was measured at 56.4 of 60 fps and 0.03 fps still on 12-13, before #71353, but the re-run on #71353's production path and the engine's still-screen wake-ups are not measured.
- 🟠 S2 the fourth-round targets (2 of 7 met, per the sight spec's progress)
  - *12-27:* #71355 removed the burst livelock, but target 6 (burst freshness) stays unmet at `flow.max_in_flight: 1`; no measured run since 12-15. Targets 3, 4 and 7 are unmeasured; target 4 also needs the 2c reader, which is not built.
- 🟠 S3 live sight only under the five controls (live-sight note)
  - *01-01:* The sight helper `jarvis-sightd` and the sending rule are merged (#71448), and screen text is sealed as "seen" for the voice brain and voice memory (#71430). The reader of places that must stay hidden is merged but nothing starts it (#71462).
- 🟠 S4 data terms verified before continuous cloud sight (live-sight G5)
  - *12-29:* The gate that holds the continuous stage shut is on main, but the providers' terms are not verified, and ghost_watch's repeated paid looks do not ask that gate.

**Hands**
- 🟠 K1 never take the cursor: cursor-free clicks measured for AppKit windows
  - *12-27:* Chrome pages (take a background click), Electron and Safari pages (drop it, so the Accessibility press goes first) were measured 2026-11-21 (`backend/ghost_hands/pid_click.py`). Catalyst and SwiftUI are not measured, and seven cursor-taking files are still fenced in `tests/core/test_nothing_takes_the_cursor.py`
- ✅ K2 risky steps need approval, and silence is a no (`agentic_safety_gate`)
- 📝 K3 the Accessibility reflex without a model (live-sight Tier 0)
- ❌ K4 one hands helper holding only Accessibility (Memory Sovereign (9)/B4)

**Body**
- 🟠 B1 one memory authority in tiers (Phase A: A1, A2 merged; tiers and the ladder not built)
  - *01-01:* The one truth file and its four readers are merged (#71326). The ladder is not built.
- ❌ B2 a JARVIS + O+V footprint budget set from the baseline, as a merge bar
- 🟠 B3 no steady-state loop freeze (K1–K3, K6 merged; 107 stalls in the third capture)
  - *01-01:* #71465 took a 1.2–1.6 s freeze out of the start, in tests; not yet tried in a real start. No steady-state lag limit is in policy yet.
- 🟠 B4 the user's apps observed and suggested, never touched
  - *12-27:* "never touched" is now enforced at every kill site (#71386); "suggest" is not built.

**Promise**
- 🟠 P1 said-versus-running mismatches reported (`promise_sense` declared; senses run in `propose` mode)
  - *01-01:* The senses may now propose work (`senses.mode: propose`, #71460); `act` stays locked.

**Together**
- ❌ T1 the five senses at once, in one measured run on the 16 GB Mac
- 🟠 T2 see and stop each sense ("stop looking" for sight is merged; the other senses have none)

---

## 🧠 Memory Sovereign (2026-12-03): 77 items

Design: `reports/2026-12-03-memory-sovereign-design.md`. Its section 13 holds the plan for O+V's own memory (steps 5–10 of the list above).

✅ 29 · 🟠 23 · 📝 7 · ❌ 18

**Nine root causes**
- 🟠 RC1 leases: nothing runs without a reader. Sight's streams merged (#71285); the event bus, intake and pools are on leases since Fix 2 merged (12-27: #71309, 12-12); the speaker model, the embedders and the hands helpers are not leased yet
  - *12-28:* confirmed: `trinity_event_bus`, the intake service and O+V's pools hold leases through `core/shared_resources.py`. The speaker model is still touched every 20 s (`voice_unlock/model_pinning.py`).
- ❌ RC2 facts cross, bytes stay
  - *12-28:* one fact crosses today: what changed, without a pixel (`ShmFrameReader.changes_since`, counted under A2). Recognition and encode from the ring, and the audio copies, are untouched.
- 🟠 RC3 three planes; the loop only decides
  - *01-01:* Google's cloud library is no longer imported on the event loop (#71465). The purity test still does not cover the kernel, and some image encodes remain on the loop.
- 🟠 RC4 declared budgets, enforced twice
  - *12-28:* what exists: heavy loads declare a measured cost (`memory_sovereign.loads.measured_mb`, read by `core/load_costs.py`). Nothing holds a component to a budget at runtime, and no test does at merge.
- 📝 RC5 small stoppable services
- 🟠 RC6 one owner each, with a one-loader test
  - *01-01:* The four memory judges read one verdict (#71326), and a test allows no new place to load a text model (`tests/core/test_one_embedder_loader.py`, #71458). The speaker model, capture and the desktop watcher have no such test.
- ❌ RC7 QoS classes per component (the native thread-class call now exists in #71275, but no component uses it yet)
  - *12-28:* confirmed: no component declares a class in policy.
- 🟠 RC8 events first, timers that stretch
  - *12-29:* 24 non-test modules import adaptive_poll at 38 import sites (AST count, module itself excluded); the 20 s speaker-model touch remains.
- ✅ RC9 the collector walks the heap

**Kernel defects**
- 🟠 K1 one boot memory rule (#71249)
  - *12-29:* the 20 GB constant is gone and both boot loaders ask `may_load`; `voice_unlock/ml_engine_registry.py` still judges memory by its own thresholds.
- ✅ K2 the idle gate reads facts (#71244)
- ✅ K3 hot reload only on request (#71247)
- 📝 K4 backend app out of the kernel
- 🟠 K5 step 1: load on first use (still during boot)
  - *01-01:* The in-kernel O+V engine is gone (#71435). On 12-27 AGI OS, the visual pipeline, `MetaCognitiveEngine` and `OuroborosDaemon` were still built at boot with no lease; not checked again.
- 📝 K5 step 2: move it out
- ✅ K6 recurring failures visible (#71245)
- 🟠 K7 one CPU reading (kernel done; 12-27: 78 calls in 57 files remain elsewhere, down from 84 in 62)
  - *01-01:* 37 calls may still bypass the one reader, down from 79 (#71444, `tests/core/cpu_percent_baseline.json`). Outside sight none of them makes the caller wait.
- 🟠 K8 hygiene (3 of 4)
  - *12-28:* the three small ones are merged and tested (`tests/core/test_kernel_hygiene.py`); the fourth is the line below.
- ❌ K8 remove the ~29,000 default-off lines
  - *01-01:* Zones 4.9–4.20 are still there, about 28,000 lines; the kernel is 89,337 lines.

**Five-senses changes**
- ✅ (1) release the main-display stream (#71285: a lease, 30 s linger)
- ✅ (2) stop per-frame copies (#71285: copied only when the frame changed; the unread queue is gone)
- ❌ (3) ECAPA to Core ML inside audiod
  - *12-28:* confirmed: no speaker-model code in Swift or native. The Wave 2 spec was drafted on 12-27; no code.
- 🟠 (4) JPEG encode off the loop (#71285: `GhostEyes.look` and the local vision client)
  - *12-29:* ocr_processor's encode is now on main off the loop (#71409), but claude_vision_analyzer_main still encodes JPEG inside two coroutines (lines 2981 and 5354).
- ❌ (5) OCR natively from the ring
  - *12-28:* confirmed: text recognition is only in the Swift bridge and the pyobjc paths, not in the capture extension.
- ✅ (6) capture rate from policy: first 15 fps (#71285), now one envelope up to the display's refresh (#71353)
  - *12-16:* #71353 replaced it with one envelope (the display's refresh up to 60 fps, 30 only under sustained motion on battery, Low Power Mode or heat; unchanged frames skipped, so a still screen costs next to nothing)
- ✅ (7) log subscriber failures (#71285: said once, then debug)
- ✅ (8) fail loudly without the Rust DSP
  - *12-29:* Merged in #71411: the kernel warns once at boot for each native part that is not built, the DSP core included.
- ❌ (9) one Swift hands helper
  - *12-28:* confirmed: only `AppWatcher.swift` exists.
- ✅ (10) fix VisionCortex before enabling it
  - *12-29:* Merged in #71411: VisionCortex leases the owner's stream and starts no second pipeline; it has not been verified live on Windows.

**Measurement and the 12-06 orders**
- 🟠 baseline and capture list
  - *12-29:* The measured-run harness and attribution are now on main (#71404) and armed by the kernel; no newer baseline results or completed capture list are in the repo.
- ✅ memory recorder
- ✅ GC timing
- ✅ per-thread CPU (#71268)
- ✅ atomic JSON and a floor on learned costs
- ✅ Docker, gcloud and swift spawn fixes
- ✅ one `GcGovernor` (#71263)
- ✅ O+V money and state (veto before paying, `samefile`)
- ✅ cheap lane for light goals (#71273, Step 3A)
- ✅ Oracle re-index budget (#71274, Step 3B)
- 🟠 organic acknowledgements and a Tier-0 reflex path
  - *12-29:* Stock lines are off in the voice loop and the model writes its own (on main via #71404), but the web command path still says 'On it.' after 2.5 s, and there is no Tier-0 reflex path.
- 🟠 embedder out of boot
  - *12-29:* The kernel names no embedder and the graph loads on first use, but the voice loop warms the spatial router's embedder, so it still loads at start-up.

**Phase A**
- ✅ A1 lease primitive (`backend/core/leases.py`, #71285)
- ✅ A2 no per-frame copies; capture rate in policy (#71285)
- 🟠 A3 the loop only decides
  - *12-28:* see RC3: the purity test does not cover the kernel yet.
- ❌ A4 budgets and QoS in policy
  - *12-28:* confirmed: `memory_sovereign` in policy holds `loads` and `observer` only.
- 🟠 A5 one owner each
- 🟠 A6 events, stretching timers, the collector
- 🟠 A7 O+V standby at safe points
  - *01-01:* The safe-resume fix is merged (#71413). A fix for the 60-second quit is committed locally, and the code that saves O+V's place and closes it is being written. Step 9 of the list.

**Phases B and C**
- ❌ B1 Swift governor daemon
  - *12-28:* confirmed: nothing in the Swift tree.
- ❌ B2 speaker check in Core ML
- ❌ B3 OCR and JPEG from the frame ring
- ❌ B4 one Swift hands helper
- ❌ C prediction and learning

**Tiers and governor**
- ✅ Tier 0 declared in `protected_zones.yaml`
  - *12-29:* The tier0 zone is on main (#71411) and its paths are enforced by the zone gate; its component list has no reader until the ladder is built.
- ❌ Tier 1 shed
  - *12-28:* confirmed: no `madvise` call anywhere.
- 🟠 Tier 2 pause on the governor's word
  - *12-28:* what exists: `core/ov_sibling.py` stops O+V at the authority's pressure and brings it back below `resume_below`, without yo-yo. There is no governor to give the word.
- 🟠 Tier 3 true 0 MB standby
  - *01-01:* Being written as part of A7: O+V saves its place and closes.
- ❌ `memory_sovereign.ladder` in policy
  - *12-28:* confirmed: no ladder; the section holds `loads` and `observer`.
- ✅ one truth file, `sovereign_state.json`
  - *01-01:* Merged 12-30 (#71326). Your own Windows check is still open.
- 🟠 one shared embedder service
  - *01-01:* The helper process and its client are merged (#71458, #71466), but nothing uses them yet. O+V's side is committed locally and waits for the voice side. Step 5 of the list.
- ✅ hysteresis and minimum dwell for tiers
  - *01-01:* Merged 12-30 (#71326).
- 🟠 your apps: observe and suggest, never touch
  - *12-27:* "never touch" is enforced (#71386); "suggest" is not built.
- ✅ rate-of-change trigger
  - *01-01:* Merged 12-30 (#71326).
- ❌ standby, wake forecast, owner goal during standby
- ❌ kernel footprint budget
  - *01-01:* None in policy. The kernel held 2.24 GB through the 12-31 run. Step 10 of the list.

**Decisions, languages, standards**
- 📝 Decision 1: governor stops non-Tier-0 children
- 📝 Decision 2: four heavy domains become siblings
- 📝 governor forecasts from rates of change
- ✅ C/C++ for portable hot paths (now recorded in `native/README.md` and the distribution spec §4.4)
- ✅ C++ guardrails: `-Werror`, clang-tidy, sanitizers, fuzzing, pre-push gate, `native_cpp` zone (#71275). Only the `native_cpp` trust category is left, and it waits for TrustLedgerCore
- 📝 Swift for the macOS boundary
- ❌ per-component budgets asserted at merge
  - *12-28:* confirmed: none.
- ❌ merge bars and targets
  - *12-28:* `footprint_watch.py` lives in `~/.jarvis/tools`, outside the repo, and nothing under `.github` runs a bar.
- 🟠 30-line rule (Python only, local hooks only; clang-tidy now applies the same limit to C++)
  - *12-28:* confirmed: the ratchet runs in `scripts/hooks/pre-commit.project`; nothing under `.github` runs it.
- 🟠 counted-work tests, mutants, strict comparison (12-10: test sessions start in half the time, #71281; comparison sizing, #71284; reusing main's results across merges, #71289)
- ✅ 12-03 order: receipt, North Star doc, fixes
- ✅ per-OS observer backends
  - *01-01:* macOS, Linux and Windows backends are merged (#71326, #71455).

---

## 👁️ Sight: the live-sight design note (2026-12-15): 27 items

Design: `reports/2026-12-15-sight-live-design-note.md`. The sight spec (`reports/2026-12-11-sight-benchmark-spec.md`) keeps its own progress table and is not counted here.

✅ 12 · 🟠 11 · 📝 3 · ❌ 1

**On main today (the egress audit, §1)**
- ✅ the screen gate: policy profiles, fail-closed, closed reasons, TOCTOU check (`frame_gate.evaluate_frame_egress`)
- ✅ the native filter gate: frames kept only after a confirmed filter change (`capture_filter_gate.h`, `filter_epoch`)
- ✅ stop looking: every capture primitive through one gate, with a coverage test (#71339)
- ✅ the data-terms gate holds continuous cloud sight shut (`sight.continuous_egress_terms_verified: false`)
- 🟠 DoubleWord calls ask for zero data retention
  - *12-29:* The header is wired at the provider's request sites but only when JARVIS_DW_ZDR_ENABLED is set, whose default is false and which nothing in the repo turns on; the header name is also still marked as awaiting DoubleWord's confirmation (a private .env was not read).
- ✅ the one paid seam: lane switches, secrets scrubbed from the words, price, spend cap (`voice_brain_lane.paid_call`)
- ✅ exact region masking of fields JARVIS typed a secret into (`capture_mask`)
- ✅ every paid call held and settled per job in the spend ledger
- ✅ approval of risky steps through one live provider, never automatic (`agentic_safety_gate.confirm`)
- 🟠 the narrator core (`backend/vision/understand/`) exists
  - *12-27:* its ask path, lanes and hedge are live since #71358 (`vision_brain.ask`), while the continuous stage is still built only by the benchmark
- 🟠 screen text is marked untrusted only in the prompt, not in code
  - *01-01:* Text read off the screen is now sealed in code for the voice brain and voice memory (#71430). Other readers were not checked.

**Gaps before the narrator goes live (§1)**
- ✅ G1 `sight_understand` is mis-nested in the policy (outside `callers:`): strict today only by the default
  - *12-27:* fixed (#71355): named under `callers` as strict. The test only checks "strict", which the default also gives; a stronger test is in flight.
- ✅ G2 the paid seam checks words, not pictures: it should refuse an image without the screen gate's verdict, with a coverage test
  - *12-27:* fixed (#71356): `backend/core/image_egress.py`, enforced in the voice lane and held by `tests/core/test_image_egress_ratchet.py`.
- ✅ G3 which pictures left: crop structure added to the spend ledger's record (never pixels or text)
  - *12-27:* fixed (#71356): spend ledger schema 5, `image_sends`.
- 🟠 G4 region masking beyond secret fields: password fields, sensitive windows, banners (extend `capture_mask`)
  - *01-01:* The reader of hidden places is merged, but nothing starts it (#71462). Finding password boxes is committed locally.
- ❌ G5 Anthropic data terms verified (your action), then the flag set
- 🟠 G6 provenance in code: a screen-derived recipient or goal is not marked anywhere
  - *01-01:* Screen text carries its origin as a type (`backend/core/screen_text.py`, #71430). A recipient or goal taken from it is still not marked.
- ✅ G7 "watching" and "sending" indicators
  - *12-27:* fixed (#71356): `sight_indicator.py`, shown in the HUD and the cockpit's truth header.

**The pipeline (§2)**
- 📝 Tier 0: a model-free reflex from the Accessibility tree, completion confirmed by the event layer
- 🟠 Tier 1: the local event layer, with cycle suppression for carets, spinners and ads
  - *01-01:* Changed and settled events, without carets and spinners (#71454), and which button or field changed (#71457), are merged. Nothing in JARVIS reads the events yet, and they have not run on a real screen.
- 📝 Tier 2: the existing narrator wired to live events, streaming actions, a J-Prime lane later
- 📝 Tier 3: the thinker, on policy triggers only

**Security locks (§3)**
- 🟠 3.1 region masking and the TOCTOU drop
  - *12-29:* TOCTOU drops exist (filter epoch in the stream, generation check on JARVIS's own display); the general region masking and the binding to a window Z-order snapshot do not.
- 🟠 3.2 one taint lattice; tainted or risky steps need approval of the exact action
  - *12-29:* Risky steps need explicit approval, and a combined consent receipt is bound to a step's exact content; there is no taint lattice, so an untrusted origin never forces approval.
- 🟠 3.3 split privilege (`jarvis-sightd` for Screen Recording, a clicker for Accessibility); the macOS 27.3 probe
  - *01-01:* `jarvis-sightd` is merged (#71448), not run on a real screen. The separate clicker is not built.

**Acceptance (§4)**
- 🟠 benchmark measures: click latency, spend per scene, wake-ups, miss rate
  - *12-29:* The operator-run benchmark records cost per look by scene and steps never noticed or understood; click latency, hourly spend against budget and narrator wake-ups are not measured.
- 🟠 negative security tests: TOCTOU, overlap, prompt injection, stop looking, coverage
  - *12-29:* Coverage, stop-looking and changed-security-state tests exist; the overlap-masking and prompt-injection tests do not, and the TOCTOU test is not the sliding-sheet case.

---

## 🧭 North Star autonomy (2026-12-03): 54 items

✅ 28 · 🟠 14 · 📝 4 · ❌ 8

**Fix series and baseline**
- ✅ F1 hermetic test guard (#71240)
- ✅ F2 reservation by prediction (#71237)
- ✅ F3 owner immunity, lanes, dormancy seam (#71239)
- ✅ F4 redaction freeze and O+V starvation (#71236)
- ✅ F5 one active-model catalog (#71238)
- ✅ baseline memory capture
- 🟠 Memory Sovereign Phase A (12-10: A1 and A2 merged in #71285)

**Money**
- ✅ allowance envelopes in Aegis (per day, hour, op, month)
  - *01-01:* One `allowance` table over every provider: day, hour, job and month, checked in the spend ledger before a call leaves; Aegis takes its hourly cap from it (#71440).
- ✅ owner's reserve
  - *01-01:* $2 of each $5 day is kept for you, over all providers (#71440).
- ❌ fold `spend_pools` into the envelopes
  - *01-01:* `spend_pools` is still its own table beside `allowance`.
- 🟠 `/budget` shows the envelopes and proposes changes
  - *01-01:* It shows every limit and what is spent (#71441) and the jobs waiting for your yes (#71445). It does not propose changes.
- 🟠 remove the session budget as a separate judge
- 🟠 Opus and Fable need owner-direct or a roadmap grant (gated per job, not per who asked)
- 📝 signed roadmap with a key O+V can't read

**Safety and autonomy**
- ✅ protected zones, Tier 0 included
  - *12-29:* The tier0 zone is on main and enforced before planning and before commit and promotion with the other zones; the shed ladder that would read its component names is a separate, unbuilt item.
- ✅ zero-push air-gap
- ✅ autonomous `act` locked behind Item 6 (off by default only)
  - *12-29:* A declared act is now capped at propose in code because no owner scope can be verified; note that landing approvals themselves are stamps, not signed.
- 🟠 value-of-information allocator (first slice only)
- 🟠 one gate for money and memory together (two separate gates today)
- 🟠 expected cost to complete; stop after an identical failure
  - *01-01:* When the limits refuse a job it now waits, tries a cheaper model, or asks you (#71443, #71445).
- ❌ split a goal that is too large
- 🟠 one `LaneDescriptor` for every endpoint
  - *12-29:* LaneDescriptor is on main and used by one ranking of DoubleWord against Claude; it has no capabilities field, J-Prime is not described, and other routing does not use it.

**Senses and trust**
- ✅ same-sense effect check (runs on every pass)
  - *12-29:* Every sense pass runs the effect check, in observe mode too, but it has nothing to judge until a sense-born change lands.
- ❌ blast-radius attribution and bisect
- ❌ Bayesian `TrustLedgerCore`
- ❌ trust visible in the cockpit
- ✅ one dormancy seam at intake
- ✅ owner work first, with the express slot
- ❌ `OrganismCorrelationWindow` (one incident from many senses)
- ✅ a landing that breaks boot is undone (but not quarantined)
  - *12-29:* A failed boot, or an exit inside the 300 s hold, is rolled back and its batch set aside until /landings approve; bisecting the batch is line 313.

**Cockpit**
- ✅ `CockpitViewModel` (#71299)
- 🟠 inline rendering in the normal buffer (#71299)
  - *12-29:* The append-only v2 renderer is on main but opt-in, and `ov` takes the alternate screen by default whatever the mode; the normal buffer needs JARVIS_BIPARTITE_FULLSCREEN=0.
- 🟠 the "After" cockpit (no Loop A/B tags or next-step chips)
- 🟠 live feed of both loops
- ❌ Loop A writes a finding when it hits its ceiling

**Senses roadmap**
- 🟠 event-driven senses (20 s settle, no 2 s target)
- ✅ `senses.mode: propose`
  - *01-01:* On since 12-31 (#71460). Not yet run live.
- ❌ hearing back on

**Decisions**
- 🟠 Item 6a–6e: 6e, the plan gate fails closed, merged (#71283); plan-digest binding merged (#71288);
  - *12-29:* 6e, the plan-digest binding (#71288, merged 12-29) and 6a-0 are on main; the signer, principal, signed approvals, intake check and dedup (6a-1 to 6d) have no code.
- 📝 roadmap scopes widen toward L5
- ✅ §6.1 envelope values ($5 / $1.50 / $1 / $50–75)
  - *01-01:* All of them are in policy: $5 a day, $1.50 an hour, $1 a job, $50 / $75 a month (#71440).
- ✅ §6.2 ask only when nothing fits
  - *01-01:* Cheaper model first, then wait, then ask (#71442, #71443, #71445). Not tried with a real paid call.
- 🟠 §6.3 trust bars
  - *12-29:* The observe-to-propose bar (5 findings, 2 runs) is in policy and shown by /senses shadow but decides nothing; the propose-to-act bar has no code.
- ✅ §6.4 signed-off cockpit mockup (partial)
  - *12-27:* the mockup is signed off in the North Star report and nothing of it is unmerged; building it is the "After" cockpit line above.
- ✅ §6.5 dormant admits `OWNER_DIRECT` only
- ✅ §6.6 owner's reserve of $2
  - *01-01:* In the `allowance` table (#71440). A job that is getting closer may use up to $0.50 of it once without asking (#71463).

**After the doc**
- ✅ autonomy Stage 1 at `approval_required`
- ✅ Stage 1 follow-up (#71297)
- 📝 Stages 2–4
- 📝 standing budget grant
- ✅ cockpit wiring switch (#71299)
- ✅ PR W waveform (#71302)
- ✅ PR R web research
  - *01-01:* Merged 12-29 (#71428).
- ✅ the other staged fixes (#71292–#71298)

---

## 🖥️ O+V cockpit spec (2026-12-07): 108 items

Spec: `reports/2026-12-07-ov-cockpit-spec.md`. The new look (v2) is merged but still switched off: `cockpit.mode` is `shadow`.

✅ 41 · 🟠 38 · 📝 13 · ❌ 16

**Slices**
- ✅ Slice 1: event stream with shared IDs; the supervisor log writes from it
- ✅ Slice 2: `CockpitViewModel`, pure `render()`, golden tests (#71299)
- ✅ Option 1 seam: `cockpit.mode: legacy|shadow|v2` and `ov --cockpit=` (#71299)
- ✅ Slice 3: op blocks, `Task(…)` blocks, tool calls, spinner, snake (#71300)
- 🟠 Slice 4: agent list and hint states are built; five-senses turn blocks are not (designed in §18.1 as slice 4b; 12-10: §18.1 build steps 1–2, turn names and turn events on the spine, merged in #71286; 12-11: the agent list and hint states merged in #71301)
  - *01-01:* The turn block (#71410) joins the agent list and hint states. The "JARVIS is answering" spinner line and O+V's reading under a turn are not built.
- 🟠 Slice 5: talk and steer, inline decisions, away summary, undo, budget states
  - *01-01:* Away summary (#71437), `/undo o-N` (#71432) and budget states (#71441) are merged. Talk and steer are not built.
- 🟠 Slice 6: attach `view` frame, then removing the old frames
- ❌ Slice 7: commands at L5

**Layout and theme (§2–§3)**
- 🟠 §2 grid contract (columns, wrapping, one dim echo) (#71299)
  - *12-29:* Columns and wrapping hold, but echo() has no production caller: the live echo is a bright ❯ line from ov.py, not the grid's dim one.
- 🟠 §2.1 tool-call and shell formatting (#71300)
  - *12-29:* Call lines are drawn, but tool_block (output, errors) and diff_lines (the gutter) are called only by tests, and no exit code is ever published, so output, errors and diffs never show.
- ✅ §3 ⏺ colour carries meaning; O+V spinner verbs; accent frame (#71300)
- ✅ §3 snake: moves while working, amber ball when it needs you, still when idle (#71300)
- ❌ §3 O+V mark shown once, at first launch

**Op blocks (§4)**
- 🟠 each block opens with the sense that noticed and why it acted
  - *01-01:* An op a sense proposed starts under that sense's name; why it acted is not said. Senses may propose since #71460.
- ✅ several ops at once, one `Task(…)` block each (#71300)
- 🟠 self-undo journaled when a landing makes a sense worse
- 🟠 every landing shows `/undo o-N`, every decision `/why o-N`
  - *01-01:* A finished block offers `/undo o-N` (#71432). `/why` on every decision is not built.
- ❌ every block states its autonomy level
- ❌ North Star tier A–D in the attach line and `/organism`
- ✅ "while you were away" block on return
  - *01-01:* Merged 12-29 (#71437), with `/away` for the list. Not tried live.
- ✅ finished-op block: steps with durations, totals line, typed outcome (#71300)

**Hint line and agents (§5–§6)**
- ✅ hint-line states, priority and truncation (#71301)
  - *01-01:* Away and budget now have live sources too (#71437, #71441), and the full-screen cockpit draws them (#71438).
- ✅ typing `/` opens the command list
  - *12-29:* The list opens under the input on the full-screen surface, and in the split-plane toolbar in legacy and v2 alike (#71409).
- ✅ shift+tab cycles autonomy (two different shift+tab bindings on main)
  - *12-27:* one binder on both surfaces sends `/trust cycle` (#71327). The dial is clamped toward stricter and does not wrap, while spec §5 shows a loop: the spec text needs reconciling.
- ✅ agent list under the prompt (#71301)
- 🟠 arrow into the list, Enter for transcript, steer/pause/stop, Esc back
  - *12-29:* The legacy deck has a list (ctrl+x ctrl+l, arrows, Enter to focus an op's transcript, Esc back); the v2 tree has no cursor, pause_targets has no caller, and there is no steer, pause or stop inside an agent.

**Talk, steer, approve (§7)**
- ❌ talk: one classifier from capability contracts, streamed answers
- ❌ steer: talk naming an op; `esc` opens a steer prompt
- ❌ autonomy by talk ("be more careful"), echoed
- ✅ pasted text collapses to `[Pasted text #1 +N lines]`
- ❌ graded interruptions 1–4
- 🟠 approve in line: chips under the diff, Tab prefills, never a bare Enter
  - *12-29:* A gate shows numbered answers in line and a bare Enter picks nothing unless a prompt declares it; chips under the diff and Tab to prefill are not built.
- 📝 approval by voice, after Item 6's signed token

**Senses and events (§8–§10)**
- ✅ five-senses turn block (one `⎿` per sense); design in §18.1
  - *12-29:* A spoken turn is one block with a line per sense that spoke and one dim line for the quiet ones; the ctrl+o timeline is written but nothing sets `expanded`.
- 🟠 `/senses` full table
- ✅ the cockpit never shows or stores raw audio or pixels (no test found)
  - *12-29:* The model, the wire and the events can hold only text and numbers, and a test (#71411) now holds them to it.
- 🟠 senses, findings, incidents, ops, landings, undos and budget as typed events (op and backlog events, and 12-10: turn events since #71286; findings are not published yet)
  - *01-01:* Findings are now events under their own `f-N` (#71439). Incidents are not built.
- ✅ the supervisor log writes the same events, searchable by ID
- 🟠 the backlog is one queue
- ❌ one supervisor line at attach; boot detail behind `/organism`
- 🟠 view-model fields (missing conversation, decisions, sense_turns, budget)
- 🟠 one `render()` for both the in-process REPL and `ov attach` (the REPL doesn't use v2 yet)
  - *12-27:* `ov attach` v2 draws its transcript and live region from the renderer; the in-process REPL draws only the transcript from it.
- ✅ prompt_toolkit plus Rich, no full-screen app (#71299)

**The seven fixes (§11)**
- 🟠 fix 1: one mode, cycled with shift+tab
  - *12-27:* done in v2 and for the key (#71327); the legacy surface still shows other mode words until slice 6.
- ✅ fix 2: one spend source (`SpendTally` merged in #71299; `s2_predictive_budget` and `soak_circuit_breaker` still read the open-only total)
  - *12-27:* #71327: the governor keeps settled spend, and `s2_predictive_budget` and `soak_circuit_breaker` read the growing total.
- ✅ fix 3: op count never 0 while an op runs (#71299)
- ✅ fix 4: no false stale-binary warning (it still tells you to `pip install -e`)
  - *12-27:* #71327: compared with `samefile`, one line, no install advice.
- 🟠 fix 5: typed input echoed once
  - *12-29:* The attach client echoes once and no code found prints the old second `you:` echo; it is not the dim `> ` echo, the view model's echo() has no caller, and no live run confirms it.
- ✅ fix 6: raw op id replaced by the totals line (#71300)
- 🟠 fix 7: grid, no boxes, width-aware hint line, relative paths
  - *12-27:* done in v2 with golden tests; the legacy surface goes with slice 6.

**Decisions, budget, features (§12–§15)**
- ✅ golden tests at 60/80/120/200 columns (#71299)
- ✅ decision 1: layout with two purple rules, snake on the top rule (#71299)
- 📝 decision 2: `esc` steers; pause at the next phase seam
- 📝 decision 3: rejection needs a policy category
- 📝 decision 4: spoken away summary, gated by presence and quiet hours
- 📝 standing budget grant (P0/P1, ≤ $20/month)
- 🟠 owner reserve; `/budget raise` by operator key only
  - *01-01:* The reserve is enforced, and `/budget yes`, `wait` and `drop` answer one job (#71445). `/budget raise` and an operator-key check do not exist.
- 🟠 account credit: never buy, forecast from the ledger
- 🟠 grant, ceiling and credit hint states (drawn since #71301; no live budget source yet)
  - *01-01:* The ceiling states are live (#71441). Grant and credit have no source yet.
- ✅ feature 1: the snake is the five senses (#71300)
- ❌ feature 2: announce, then act ("starts in 10s · esc to hold")
- 🟠 feature 3: tab title shows state; one notification when it needs you
- ❌ feature 4: daily brief at the first attach of the day
- ✅ feature 5: `/replay <id>`
  - *12-29:* /replay <id> lists every kept event of an op or a spoken turn (o-, v-, f-, i-), and ops now carry tools, diffs and undos; its help text does not mention v-N.
- 🟠 feature 6: thinking shown on ctrl+o (ctrl+o isn't bound live)

**Commands (§16)**
- ❌ plain-words router; the chosen command is echoed
- ❌ looking commands surfaced automatically
- ❌ housekeeping commands run by O+V itself
- ❌ operator powers offered as chips
- ❌ remove commands that surfacing covers

**Locks (§17; first written L1–L6, renamed 12-11 so "L" means only the autonomy levels)**
- 🟠 Lock 1: every budget figure comes from named policy envelopes
  - *01-01:* `/budget` and the hint line read the `allowance` table (#71441). Other budget figures were not checked.
- 📝 Lock 2: four-level `esc` stack
- ✅ Lock 3: snake driven by semantic state; timers off when idle (#71300)
- 🟠 Lock 4: one event spine that every reader reads
- ✅ Lock 5: the live region is capped and reflows on resize (12-11: the cap merged in #71300)
  - *12-29:* The share of rows is policy (#71409), and rows and width are read at every redraw, so a resize reflows it. On the default full-screen `ov attach` surface the live region is not drawn even in v2 (only in the split-plane fallback).
- 📝 Lock 6: prompt-injection isolation for the router

**Related**
- 📝 Slice 6 flips the default to v2 and deletes the old frames
- ✅ PR W waveform (#71302)
- ✅ autonomy Stage 1 (#71272)
- ✅ Stage 1 follow-up (#71297)
- ✅ PR R governed web research
  - *01-01:* Merged 12-29 (#71428).

### §18: turn blocks, the improvement loop, L4 and L5 (27)
**Why the turn blocks aren't built (§18.1, found in the code)**
- ✅ no sense or turn event reaches the cockpit. Turn events now do (#71286); sense findings (step 3) still don't
  - *01-01:* Both now do: a spoken turn is drawn as one block (#71410), and findings are events the cockpit reads (#71439). Not seen live.
- ✅ the snake's five segments never light (Slice 3 bug): every event's `who` is `JARVIS` or `O+V`, never a sense. Fixed in #71300: a segment lights for an event whose speaker is that sense
- ✅ one turn has three IDs; the hands and Sight ledgers have none. Fixed in #71286: one `v-N` name per turn, stamped by the hands, observation and hearing ledgers
- ✅ the senses are listed twice: `cockpit.senses` beside `senses.declared`. Fixed in #71300: the cockpit's copy is deleted, a second list is refused, and a guard test fails if a cockpit module spells a sense name
- ✅ "usually" was learned only inside `body_sense`. Fixed in #71286: one learned baseline (`sense_baseline.py`), used by body and hands

**Turn-block design (§18.1, slice 4b)**
- ✅ turn IDs on the spine; ledger writers stamp the ambient turn from the contextvar (#71286; named `v-N` because `t-N` was already taken by `/expand` and `/cancel`)
- ✅ kernel publishes `turn.opened/milestone/look/act/settled`, structure only (#71286)
- ✅ `Sense.turn_line()`: each sense writes its own line; snake segments from `sense_registry`, `cockpit.senses` deleted
  - *12-29:* Each sense's line is published per settled turn and drawn, segments come from sense_registry and cockpit.senses is gone; it was built as policy-declared lines in sense_turns, not a Sense.turn_line() method, and Promise has no line.
- 🟠 one learned-baseline service per (sense, stage, context); "usually" only when surprising. The service exists and two senses use it (#71286); context keys and "only when surprising" are not built
  - *12-27:* context keys and "usually only when surprising" merged in #71320; the baseline covers a sense's whole span, not each stage, and nothing draws it until 4b part 2.
- 🟠 `SenseSensor` publishes `finding.opened` with its turn IDs; each sense publishes under its own name; reading block joins t → f → o
  - *01-01:* `finding.opened` and `finding.closed` are published with the turns that formed them, and an op carries its finding (#71439). The block that joins turn, finding and op is not built.
- 🟠 adaptive commit: a block leaves the live region once its senses settle or their learned p95 passes
  - *12-29:* A turn block leaves the live region when all its sense lines are in, or after a fixed 5 s wait; the learned p95 settle time is not built.
- 🟠 ctrl+o stage timeline per sense (the only view with clock times)
  - *12-29:* The per-sense stage timeline and its live data exist, but no production code ever sets vm.expanded, so ctrl+o cannot show it; only tests do.
- ✅ edge cases: interrupted turn, unverified speaker, attach mid-turn with lost count, turns among ops, kernel restart → `unfinished`
  - *12-29:* All five cases are handled in the live fold (default mode shadow); limits: a turn cut by a kernel restart closes as unfinished only when the next run's turn opens, not after a learned length, and turns before the daemon's cockpit started are not replayed.
- 🟠 privacy: words never on the spine or supervisor log (✅ #71286, tested); only the owner's cockpit reads them, when `words_kept` (not built)
  - *12-27:* the second half looks retired by the 12-12 decision that the quote line is derived and never the words: your confirmation needed.

**The improvement loop (§18.2)**
- 🟠 one chain, one block per step: finding → announce → plan → code → test → shadow → land at restart → prove → keep or undo
  - *01-01:* Findings can start work since #71460. The cockpit has no announce, shadow, prove or keep step.
- 🟠 the `Task(…)` block shows reads, ctrl+o thinking, diffs, tests and the shadow replay
  - *12-29:* Task blocks show live tool calls and diff summaries (default mode shadow); nothing supplies thinking or the ctrl+o state, tests show only as tool calls, and no shadow replay is shown (only an offline hearing-threshold replay report exists).
- 🟠 the result is measured on the finding's own ledger (before → after), held for restart
  - *01-01:* Counted before and after on the finding's own ledger, and held for restart. No before-and-after result is shown, and no sense-born change has landed yet.
- 🟠 proof after the restart from real turns; trust per sense and kind of change; the finding closes
  - *01-01:* A finding now closes after five quiet runs (#71439). Earned trust per sense and kind is not built.
- 🟠 every landing is checked against all the senses; a regression in any sense undoes it with the reason
  - *12-29:* A sense-born landing that did not help has a revert prepared and held with its reason, but it is judged only by the sense it came from, never against all the senses.
- 📝 agent rows show a protected-zone change as `needs you · consent`
- 📝 spinner and hint line while measuring in shadow

**L4 and L5 (§18.3)**
- 📝 L5 = a roadmap signed each quarter; O+V picks its own goals inside it
  - *12-29:* only older, default-off roadmap code exists (`roadmap_reader.py`, `layer4_roadmap_authority.py`); nothing is quarterly or signed with the owner's key.
- 📝 levels per sense (Sight at L5 while Hearing is at L4); hint line `L5 · Sight, Body · L4 · Hearing, Hands`
- 🟠 shift+tab steps down freely; stepping up needs the operator's signature (the recursion bound)
  - *12-29:* Shift+tab steps only toward stricter and does not wrap; a looser rung is set by name with /trust and no signature.
- 🟠 human at every level: protected zones, its own ceiling, the kill switch, its own authority
  - *12-29:* Protected zones (its own authority and the policy file included), daily spend caps and /stop are enforced on main; the levels do not exist, and neither does the standing-grant monthly ceiling.
- 📝 L5 daily brief: per-sense lines, roadmap progress, `/roadmap`
- 🟠 path: 4b → Item 6 → quarantine + persistent trust → signed domains (L4) → roadmap (L5)
  - *12-29:* 4b's turn block and the landing quarantine (#71422) are on main and Item 6 has only decisions and a pinned-signer reader; persistent trust, signed domains and the quarterly roadmap are not built.

---

## 🎚️ What L4 means for O+V

**Names (12-11):** L4 and L5 are rungs of one autonomy ladder; L5 is reached through L4, sense by sense. The cockpit spec's §0 maps them to the North Star tiers and separates them from autonomy stages (capability gates), the §17 locks (now Lock 1–6) and memory tiers.

**L4:** O+V finds, plans, builds, checks, lands and undoes its own work without asking. It asks you only for a **closed list of critical classes**, declared in policy and enforced by the mechanisms O+V already has: `review_demands`, the Sentinel floor, the protected zones and the air-gap.

**Critical classes (human always required):**
1. Protected zones, the cage, Order-2 self-modification, governance files, and its own guards (hooks, audits, ratchets).
2. Anything BLOCKED, or with a hard SemanticGuardian finding.
3. Plans tainted by outside text (web, MCP telemetry, screen, email) that would raise O+V's own autonomy.
4. Money above the envelope; its own ceiling or credits (standing grant rule).
5. Publishing: push, PRs, messages to people (air-gap and send policy).
6. Irreversible acts: deletions, purchases, anything that can't be rewound.
7. Tier 0 memory and voice unlock; `native_cpp` until trust is earned.
8. Low trust: an area where TrustLedgerCore's posterior is below the §6.3 bar.

**How you're asked at L4 (not like Claude Code):**
- Rarely, and never blocking other work.
- Bound to the diff hash.
- With the counterfactual: what happens if you say no.
- Graded by the attention budget.
- By voice once Item 6's signed token lands.
- If you don't answer, the default is always to **not act**.

**What L4 still needs (in dependency order):**
1. 🟠 Item 6: the plan gate fails closed (#71283), an approval is bound to its plan's digest (#71288), and the owner-authority zone is merged (#71310). Signed approval, 6a–6d, is 📝.
2. ✅ Allowance envelopes and the owner reserve (#71440).
3. 💡 Taint from every sense.
4. 💡 Approvals bound to the diff hash; escape-code stripping.
5. ❌ TrustLedgerCore, plus 💡 regret signal and calibration report.
6. ❌ Blast-radius bisect, plus 💡 dependency-aware rewind.
7. 💡 Degraded-mode ladder and global stop.
8. 🟠 `senses.mode: propose` is on (#71460); `act` is not.
9. 📝 the signed per-sense domains that are L4 (§18.3). Autonomy stages 2–4 are capability gates (the swarm, workspace promotion, GRPO training), not this rung; the 12-09 note "stage 4 = L4" was wrong.

## 🔁 Claude Code compared with O+V (32 rows, 12-09)

On 12-09 I checked the code before writing this table. O+V already has more of Claude Code's features than my first list said: rewind, plan mode, hooks, skills, sessions, permissions, `/compact`, `/model`, `@file`, ctrl+r and `/btw` all exist as modules. The real gap is that many of them are **off by default, not reachable from the cockpit, or driven only by you**. At L4, each feature needs four things:
- **O+V uses it on its own;**
- **you can override it;**
- **every use is an event on the spine;**
- **a policy bound limits it.**

Status for O+V today: ✅ exists and on · 🟠 exists but off, partly done, or not in the cockpit · ❌ missing · ❔ not checked

| # | Claude Code | O+V today | L4 conversion | Human stays for |
|---|---|---|---|---|
| 1 | Checkpoints, `/rewind` | 🟠 12-27: `/rewind` and an Esc-Esc menu exist and end in `/undo N` (files only); `checkpoint_rewind.py` is built but nothing calls it; no conversation rewind | Every landing is checkpointed. O+V rewinds itself when the same-sense check says a landing made things worse. A rewind that a later landing depends on is refused, and that landing is named | rewinding anything already published or written by a person |
| 2 | Plan mode | 🟠 12-27: the policy plan gate (on for complex ops), `/plan` approval, `/show_plan`; the `plan_mode.py` dry run is built but never called | O+V puts itself in plan mode when the value-of-information allocator says uncertainty is high or the blast radius is large | plans that touch a critical class (L4 boundary below) |
| 3 | Auto-compaction, `/compact` | ✅ Gap #8 and `/compact` | A context meter in the cockpit. Compaction can never drop evidence an approval relies on | — |
| 4 | Todo list | ❌ (plan.1 already holds the ordered changes) | The task list is derived from plan.1 and ticked by landing events | — |
| 5 | `@` mentions | ✅ `@filepath` · ❌ `@o-N`, `@f-N`, `@sight` | One reference resolver for files, ops, findings and senses | — |
| 6 | `!` shell mode | ✅ 12-27: exists and on in `ov attach`: a client-side subprocess with a 30 s limit, not yet through Venom's sandbox | Goes through Venom's `bash` sandbox and the protected zones | commands in a critical class |
| 7 | Queue or interrupt while working | ✅ `/btw`, esc cancels · ❌ steer | Talk that names an op becomes a steer; anything else queues visibly | — |
| 8 | ctrl+r history | ✅ FileHistory | Extend to `/search` over the event spine | — |
| 9 | `/resume`, continue, fork | 🟠 12-27: `/session` is the foreground conversation (resumable while the daemon lives), `/resume` replays orphaned ops, `session_continuity` is behind a flag; the session browser's verb is not routed; no fork | The organism never stops, so a session is just a view of it. A fork runs a what-if in a worktree | — |
| 10 | `/export` | ❌ | Redacted markdown generated from the event spine | — |
| 11 | Hooks | 🟠 lifecycle hooks on phase boundaries (on); Venom tool hooks (off by default) | Hooks only watch or veto, never approve. After repeated rejections of the same kind, O+V proposes a hook | adding or changing a hook (it is a guard on O+V itself) |
| 12 | Skills | ✅ skill registry and the Venom bridge | O+V drafts a skill from patterns that worked repeatedly | adopting a new skill (Order-2) |
| 13 | Plugins | 🟠 12-27: `backend/core/ouroboros/plugins/` with `/plugins` (off by default, unsigned); `plugin_manifest.py` is imported by nothing | Signed manifests only | installing a plugin |
| 14 | Custom commands | 🟠 auto-discovered `*_repl.py` (code only, no markdown commands) | Markdown commands in the same palette | — |
| 15 | Permission modes, `/permissions` | ✅ risk tiers and Sentinel · 🟠 `inline_permission` (off), `tool_permissions` (off), `permission_classifier` (12-27: built, never consulted) | Remembered permissions mean fewer questions but never widen into a critical class. The mode is the autonomy stage | widening any permission |
| 16 | `/model`, effort | ✅ `/model`, route-based | Chosen by the budget envelope and value of information; refused outside the envelope | going above the envelope |
| 17 | Subagents, `/agents` | ✅ EXPLORE/REVIEW/PLAN/GENERAL and L3 worktrees (the fan-out layer, not a level) | An agent list in the cockpit with steer, pause and stop | — |
| 18 | MCP | ✅ sterile sandbox, telemetry guard | Taint follows MCP output into plans | ops that read untrusted telemetry (already enforced) |
| 19 | Web fetch and search | ✅ tools · ✅ governed research (#71428) | Structured research first; each hop is checked for SSRF | — |
| 20 | Memory (CLAUDE.md, `/memory`) | ✅ 12-27: `UserPreferenceMemory`, extraction after rejections, and `/memory list|add|rm|show|search`, `/remember`, `/forget` | O+V shows each memory it writes; you can edit it or say "forget this" | memories that change the rules O+V follows |
| 21 | Status line | ✅ 12-27: live status line; `JARVIS_STATUSLINE_CMD` adds an operator segment (legacy line only), and the v2 hint order is in policy | Fields come from the view model, set in policy | — |
| 22 | Output styles | ✅ 12-27: `/narrate` with four levels (the v2 renderer does not honour it yet) | Detail adapts to what you expand | — |
| 23 | Vim mode, keybindings file, multiline input | ✅ 12-27: all three exist and are on: `JARVIS_EDITOR_MODE=vim`, `.jarvis/keybindings.json` with hot reload and `/keys`, alt+enter | prompt_toolkit already supports them; needs a policy file | — |
| 24 | Headless `-p`, stream-json | 🟠 `--headless`, SSE `/observability/stream` | Stream the view model as JSON | — |
| 25 | Background tasks (ctrl+b) | ✅ (the organism always runs in the background) | Shown in the agent list | — |
| 26 | IDE integration | ✅ ReviewBranch, VS Code and JetBrains extensions (read-only) | Approve from the IDE, bound to the diff hash | the approval itself |
| 27 | Notifications | 🟠 OSC title; feature 3 partly done | Graded by the attention budget | — |
| 28 | `/cost`, `/status`, `/doctor` | ✅ `/spend`, `ov status`, `ov doctor` | Folded into the hint line and `/organism` | — |
| 29 | `/review`, `/security-review` | ✅ REVIEW subagent, SemanticGuardian | Verbs that run on any diff, including yours | — |
| 30 | Scheduled tasks, `/loop` | ✅ ScheduledTrigger sensor, `/schedule` | Proposed by O+V; runs inside the envelopes | — |
| 31 | Thinking on ctrl+o | 🟠 feature 6 | Bind ctrl+o; thinking is never stored when it contains sense data | — |
| 32 | Image paste | ✅ `/attach` | Images pass through the mask gate first | — |

**Where O+V already goes beyond Claude Code, but it isn't visible:** `/causal`, `/forecast` (predictor off by default), `/anticipate`, `/why`, `/replay`, `/posture`, `/governor`, `/senses`, `/trust`. The first job is surfacing them, not rebuilding them.

---

## 💡 Proposed: 49 ideas, not counted until you OK them

### 🧠 Memory Sovereign (9)
The doc already covers swap, the compressor, true footprint, memory held by system processes, and recording thermal state. These are the gaps.

- 💡 **Sleep, wake and display off.** Capture streams are released when the lid closes or the display sleeps, and rebuilt on wake, with a wake forecast so the first frame isn't late.
- 💡 **Leak watch per component.** Each component's footprint slope over time is tracked; a sustained climb files a finding with a heap snapshot attached. It comes from the same derivatives the governor already reads, so nothing is computed twice. 12-28: a first form exists locally for the kernel: per-turn attribution (8b8aefa239) and the two-tier tracer (uncommitted). It found one leak, since fixed locally (the lexicon cache: 24.5 → 0.7 MB a turn, 4fe41c14e3).
- 💡 **GPU and Neural Engine share.** Unified-memory GPU and ANE use is counted per component (Core ML, Metal and capture), so the governor isn't blind to the memory it can't see in RSS.
- 💡 **Thermal and battery as inputs, not just records.** Under thermal pressure or on battery, the ladder lowers capture fps and pauses background work first.
  - 12-16: seed: #71353's cadence governor drops capture to 30 fps under sustained motion on battery, Low Power Mode or serious heat (below 30 only under critical heat or memory pressure, said through K6). Pausing background work first is not built.
- 💡 **Warm workers instead of spawning per check.** (12-10: measured 12-10 for test runs: a fork-from-warm worker saves about 0.5 s per file, about 6 minutes per full comparison. It is built and kept off.) Each `python -m` check costs a full interpreter start. Long-lived workers serve checks over the existing sibling protocol.
- 💡 **Shared-memory rings between processes.** The SPSC queue from #71275 extended across processes (`shm_open` and IOSurface), so frames and audio cross without a copy. That's rule 3's zero-copy ring, and RC2's "bytes stay".
- 💡 **The `native_cpp` trust category.** Once TrustLedgerCore exists: O+V earns `act` on C++ only through a run of clean landings, and loses it instantly on any sanitizer finding or crash.
- 💡 **Fuzzing that grows.** The fuzz corpus is kept between runs, coverage is tracked, and the sanitizer presets also run on the Linux and Windows hosts, not only this Mac.
- 💡 **Capture 4.** A live measurement after the GC changes, so the next round of work is ranked by data rather than by the 12-03 numbers. 12-28: taken locally on 12-27 and 12-28 (baseline, 40-minute soak, attribution run); the harness is not on `main`.

### 🧭 North Star (9)
- 💡 **Envelope edge cases.** A price that changes mid-op, cached-token discounts, refunds of failed calls, the per-day boundary in your timezone (not UTC), two reservations racing for the last dollar, and accounting for a call that half-completed.
- 💡 **Taint from every sense.** Text O+V read from the screen, an email or a web page carries a taint that follows it into any plan. A tainted plan can't raise its own autonomy, which closes prompt injection through the senses. This extends PR R's `external_web` cap to all five senses.
  - 12-16: designed for sight as one lattice (`UNTRUSTED_SCREEN`, `UNTRUSTED_WEB`, `OPERATOR_DIRECT`) in the live-sight note §3.2. The `external_web` cap it would extend was never built (not on main).
- 💡 **Signed landings.** Every autonomous commit is signed with O+V's own key, so "O+V wrote this" is verifiable rather than just a trailer.
- 💡 **Chaos drills.** Scheduled, harmless fault injection proves undo, quarantine and the global stop still work, and records how long each took.
- 💡 **Regret as a signal.** Your rejections, undos and edits of O+V's work feed TrustLedgerCore as outcomes, not just successful landings.
- 💡 **A degraded-mode ladder.** What O+V does when J-Prime is down, the network is down, the disk is full or credit is gone: each step declared in policy and shown in the cockpit.
- 💡 **Forgetting.** Retention limits and a "forget this" command for sense ledgers and transcripts, honoured by the redactor and the replay ring.
- 💡 **Goal-level counterfactuals.** Before a large goal starts, estimate its effect on each sense and its cost; afterwards, compare the estimate with what happened, and learn from the gap.
- 💡 **Calibration report.** How often O+V's confidence matched reality, per area. It's what lets the trust bars (§6.3) be set from evidence.

### 🖥️ Cockpit: edge cases (17)
- 💡 **Escape-sequence injection.** Text from models, tools, screen OCR and the web has terminal control codes stripped (CSI, OSC, and OSC 52 clipboard writes especially) before it reaches `render()`. Today a model could print an escape code that rewrites your clipboard or the window title.
- 💡 **Approval bound to the exact diff.** (12-10: seed: #71288, open, binds a plan approval to the plan's digest.) An approval names the diff's hash. If the change differs from what you saw by even one byte, the approval is void and you're asked again (no time-of-check/time-of-use gap).
- 💡 **Two cockpits attached at once** (terminal and voice, or two terminals). Only one holds the approval lease at a time; the others see a read-only view and a line naming who holds it.
- 💡 **Reconnect without loss.** After a daemon restart, sleep and wake, or a network drop, the cockpit resumes from the last event ID it saw (the replay ring) and shows a single "reconnected, N events" line. A clock jump never reorders events.
- 💡 **The cockpit can't take the organism down.** A cockpit crash never touches O+V. An O+V crash shows as one line with its last events, and the cockpit waits for it to come back.
- 💡 **Event floods** (1,000 ops at once) are coalesced, and the frame rate adapts. The loop never waits on the screen.
- 💡 **Huge or odd output.** Diffs and logs over a size bound collapse with exact counts; binary files and minified lines get a one-line summary.
- 💡 **Terminal capability detection.** `NO_COLOR`, `TERM=dumb`, 16 versus 256 versus true colour, no-Unicode fallback glyphs, widths under 60, tmux and screen, SSH latency, Windows Terminal (ConPTY).
- 💡 **Accessibility.** A screen-reader mode (linear text, no animation), reduced motion, meaning never carried by colour alone, and a high-contrast theme.
- 💡 **Character width.** Emoji, CJK and combining characters are measured with wcwidth, so the grid never breaks.
- 💡 **Input nuances.** Bracketed paste, IME composition, and pasting a 10 MB file. One ctrl+c cancels the current input, two leave the cockpit, and neither ever stops O+V.
- 💡 **Secrets at every exit.** The redactor runs on screen, scrollback, `/export`, copy and the notification text, not only on model calls.
- 💡 **Clean copy.** Copying a block gives plain text without the `⏺` and `⎿` glyphs.
- 💡 **Time.** Durations use the monotonic clock; times are relative ("2m ago") with the timezone in the hover/expand.
- 💡 **Power.** On battery or under thermal pressure, the cockpit lowers its frame budget; when idle it draws nothing (Lock 3 already).
- 💡 **Stale approvals.** An approval request whose op was cancelled, superseded or timed out disappears with a reason, never left as a dead chip.
- 💡 **Proof for the ❔ row.** A test that fails if any raw audio or pixel buffer is ever reachable from the view model.

### 🖥️ Cockpit: the alien-technology layer (14)
Claude Code has none of these.

- 💡 **Predictive timeline** (🟠 seed: `/forecast`, predictor off by default). A "next 10 minutes" strip: what O+V will most likely do next, with time and cost to complete and a confidence band, forecast from the spend ledger and settled-turn telemetry.
- 💡 **Counterfactual before you approve.** Beside every approval: the blast radius, and what happens if you reject (which sense stays worse, and for how long).
- 💡 **Causal `/why`** (🟠 seed: `/causal` and `/why` exist; the tree view is new). The whole chain as a tree: sense → finding → goal → plan → landing → effect. Each node links to its evidence and event ID.
- 💡 **Time-travel scrubber.** `/replay` gets a scrubber over the event spine, and you can diff the organism's state between any two moments.
- 💡 **Learned next action** (🟠 seed: `/anticipate`). The hint line offers your most likely next command, learned from your own settled turns (never a keyword list).
- 💡 **Adaptive detail.** How much each op kind shows is learned from what you actually expand and read; there are no fixed verbosity levels.
- 💡 **Attention budget.** Interruptions spend from an attention envelope, like money. The grade (dim, full, amber, spoken) comes from presence (Item 7's addressee, typing elsewhere, away), so O+V never interrupts you twice for the same thing.
- 💡 **Trust-calibrated friction.** The amount of confirmation in each area follows TrustLedgerCore's posterior for that area: more where O+V has been wrong, less where it has earned it.
- 💡 **Self-checking screen.** The cockpit compares each live frame with what its view model says should be there, and files a finding when they differ. It reports its own render bugs.
- 💡 **Live organism map.** `/organism` as a live topology: senses, both loops, lanes, memory tiers and budget envelopes, each with its health and the event that last changed it.
- 💡 **One session across surfaces.** The same session continues across terminal, voice and a read-only web or phone view, with a handoff line ("continued from voice, 14:02").
- 💡 **Speculative pre-render.** The views you're most likely to open next are ready before you ask.
- 💡 **Reviewer-grade summaries.** Every landing comes with a summary pitched to its risk: one line for a safe test, a full review brief for anything orange.
- 💡 **Global stop.** One key and one spoken phrase halt all autonomy within a measured bound, and the cockpit shows the measured time.

---

## 🧰 Small fixes still to do (not counted)

Found 12-11 to 12-15 and not checked again since:
- the semantic index's background build outlives a stopped router, leaving a `git log` child (also on main before Wave 2). It needs a build that can be abandoned, on Fix 2's `owned_work`; 12-12: Fix 2 is merged (#71309), so it can be built now
- the comparison engine rewrites its 84 MB timing file after every batch
- the audio daemon's package says it builds with Swift 6.0 or later (`swift-tools-version: 6.0`), but the Xcode 16 compiler rejects two lines that newer Swift accepts (`Models.swift:175` sends a non-Sendable stream; `Diagnostics.swift:184` is too slow to type-check). Either the declared version rises or the two lines change
- the ONNX Runtime archive comes from a mirror until Microsoft's `download.onnxruntime.ai` serves a certificate for its own name; the URL then points back and the checksum stays (`VENDORED.md`)
- GitHub's native build job reports one result for both trees; it should report the branch and the base separately, so a broken base never reads as a broken branch
- On GitHub's Linux machines `test_stop_looking` fails to import (it looks for portaudio at import time) and `test_global_hotkey` times out; `test_sight_bench_core` needs a skip on Macs without Quartz. Next PR
- `scripts/install_live_fire_soak_cron.sh` creates the live log folder even on `--launchd-dry-run`, so its test errors on a fresh tree's first run
- in the Mac subset, pytest hangs at exit after its summary: a test leaves a thread running

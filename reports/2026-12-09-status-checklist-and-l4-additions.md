# Design-doc checklist, with proposed additions (2026-12-09, updated 2026-12-10, 2026-12-11, 2026-12-12, 2026-12-14, 2026-12-15 and 2026-12-16)

The operator · December 9th, 2026 · updated December 10th, 11th, 12th, 14th, 15th and 16th, 2026

**🔷 Names (12-11):** L4 and L5 are rungs of one autonomy ladder; L5 is reached through L4, sense by sense. The cockpit spec's §0 maps them to the North Star tiers and separates them from autonomy stages (capability gates), the §17 locks (now Lock 1–6) and memory tiers.

**Key:** ✅ merged on main · 🟡 built, not merged · 🟠 partly done · 📝 decided, design only · ❌ not started · ❔ unverified · 🆕 changed since 12-08 · 🔄 changed 12-10 · 🔷 changed 12-11 · 🔶 changed 12-12 · 🟢 changed 12-14 · 🔵 changed 12-15 · 🟣 changed 12-16 · 💡 PROPOSED, not yet in any doc: needs your OK before it counts

Totals below count only items already in the docs. 💡 items are listed separately in each section and counted at the end.

---

## 🎯 The goal: the five senses together, running smoothly on the 16 GB Mac

🟣 **Reorganised 12-16 around this goal** (operator, 12-15: not a race; the five senses together on the 16 GB Mac first, then the Ghost Workspace). The sections now run in the order the work has to happen:

0. **📋 The product PRD:** what "done" means for the five senses together on 16 GB, and how it is measured.
1. **🧠 Memory Sovereign:** the 16 GB foundation. Every sense lives inside its budget.
2. **👁️ Sight:** the sense furthest along. It now includes the live-sight design note.
3. **🧭 North Star**, then **🖥️ the cockpit:** autonomy and the operator's view, which ride on the first two.
4. **Appendix:** merges outside the docs, work in flight, testing, follow-ups.

Every old line is kept word for word, except those marked 🟣, which were stale.

### 🟣 Critical path to five senses on 16 GB (a reading of the items below; not counted)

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

## 📋 Product PRD (2026-12-16): 19 requirements, 📝 proposed, for you to lock

`reports/2026-12-16-product-prd-five-senses.md`: what the five senses together on the 16 GB Mac must do, and
the one measured run that accepts it. Statuses below come from the sections they cite. The PRD holds none, so
nothing is kept twice.

✅ 2 · 🟡 0 · 🟠 7 · 📝 2 · ❌ 8

**Hearing**
- ❌ H1 a voice turn never affected; the voice path is Tier 0 (Tier 0 is not yet declared in `protected_zones.yaml`)
- ❌ H2 the speaker check in Core ML inside `audiod` (Memory Sovereign (3), B2)
- ❌ H3 hearing back on as a sense (North Star)
- ❌ H4 a time-to-first-sound target set from measurement, and met (no bound set; measured p50 2.9 s, worst 7.0 s)

**Sight**
- ✅ S1 capture at the display's refresh; a still screen nearly free (#71353)
- 🟠 S2 the fourth-round targets (2 of 7 met, per the sight spec's progress)
- 📝 S3 live sight only under the five controls (live-sight note)
- ❌ S4 data terms verified before continuous cloud sight (live-sight G5)

**Hands**
- 🟠 K1 never take the cursor: cursor-free clicks measured for AppKit windows; Chromium and others not yet measured
- ✅ K2 risky steps need approval, and silence is a no (`agentic_safety_gate`)
- 📝 K3 the Accessibility reflex without a model (live-sight Tier 0)
- ❌ K4 one hands helper holding only Accessibility (Memory Sovereign (9)/B4)

**Body**
- 🟠 B1 one memory authority in tiers (Phase A: A1, A2 merged; tiers and the ladder not built)
- ❌ B2 a JARVIS + O+V footprint budget set from the baseline, as a merge bar
- 🟠 B3 no steady-state loop freeze (K1–K3, K6 merged; 107 stalls in the third capture)
- 🟠 B4 the user's apps observed and suggested, never touched

**Promise**
- 🟠 P1 said-versus-running mismatches reported (`promise_sense` declared; senses run in `observe` mode)

**Together**
- ❌ T1 the five senses at once, in one measured run on the 16 GB Mac
- 🟠 T2 see and stop each sense ("stop looking" for sight is merged; the other senses have none)

**Open for you (not counted):** P1 first-sound target · P2 footprint budget · P3 which senses get autonomy first · P4 which senses ship in consumer v1 · P5 the live-sight D1–D5

---

## 🧠 Memory Sovereign (2026-12-03): 77 items (+ 💡 9 proposed)

✅ 23 · 🟡 0 · 🟠 18 · 📝 8 · ❌ 28 (unchanged 12-11; 🔄 was ✅ 17 · 🟡 0 · 🟠 16 · 📝 8 · ❌ 36)

**Nine root causes**
- 🟠 🔄 RC1 leases: nothing runs without a reader. Sight's streams merged (#71285); the event bus, intake and pools are built on leases in Fix 2 (not merged)
- ❌ RC2 facts cross, bytes stay
- 🟠 RC3 three planes; the loop only decides
- 🟠 RC4 declared budgets, enforced twice
- 📝 RC5 small stoppable services
- 🟠 RC6 one owner each, with a one-loader test
- ❌ RC7 QoS classes per component (the native thread-class call now exists in #71275, but no component uses it yet)
- 🟠 RC8 events first, timers that stretch
- ✅ RC9 the collector walks the heap

**Kernel defects**
- ✅ K1 one boot memory rule (#71249)
- ✅ K2 the idle gate reads facts (#71244)
- ✅ K3 hot reload only on request (#71247)
- 📝 K4 backend app out of the kernel
- 🟠 K5 step 1: load on first use (still during boot)
- 📝 K5 step 2: move it out
- ✅ K6 recurring failures visible (#71245)
- 🟠 K7 one CPU reading (kernel done; 84 calls remain elsewhere)
- 🟠 K8 hygiene (3 of 4)
- ❌ K8 remove the ~29,000 default-off lines

**Five-senses changes**
- ✅ 🔄 (1) release the main-display stream (#71285: a lease, 30 s linger)
- ✅ 🔄 (2) stop per-frame copies (#71285: copied only when the frame changed; the unread queue is gone)
- ❌ (3) ECAPA to Core ML inside audiod
- 🟠 🔄 (4) JPEG encode off the loop (#71285: `GhostEyes.look` and the local vision client)
- ❌ (5) OCR natively from the ring
- ✅ 🔄 🟣 (6) capture rate from policy: #71285 set 15 fps; 🟣 #71353 replaced it with one envelope (the display's refresh up to 60 fps, 30 only under sustained motion on battery, Low Power Mode or heat; unchanged frames skipped, so a still screen costs next to nothing)
- ✅ 🔄 (7) log subscriber failures (#71285: said once, then debug)
- ❌ (8) fail loudly without the Rust DSP
- ❌ (9) one Swift hands helper
- ❌ (10) fix VisionCortex before enabling it

**Measurement and the 12-06 orders**
- 🟠 baseline and capture list
- ✅ memory recorder
- ✅ GC timing
- ✅ per-thread CPU (#71268)
- ✅ atomic JSON and a floor on learned costs
- ✅ Docker, gcloud and swift spawn fixes
- ✅ one `GcGovernor` (#71263)
- ✅ O+V money and state (veto before paying, `samefile`)
- ✅ 🆕 cheap lane for light goals (#71273, Step 3A)
- ✅ 🆕 Oracle re-index budget (#71274, Step 3B)
- ❌ organic acknowledgements and a Tier-0 reflex path
- 🟠 embedder out of boot

**Phase A**
- ✅ 🔄 A1 lease primitive (`backend/core/leases.py`, #71285)
- ✅ 🔄 A2 no per-frame copies; capture rate in policy (#71285)
- 🟠 A3 the loop only decides
- ❌ A4 budgets and QoS in policy
- 🟠 A5 one owner each
- 🟠 A6 events, stretching timers, the collector
- ❌ A7 O+V standby at safe points

**Phases B and C**
- ❌ B1 Swift governor daemon
- ❌ B2 speaker check in Core ML
- ❌ B3 OCR and JPEG from the frame ring
- ❌ B4 one Swift hands helper
- ❌ C prediction and learning

**Tiers and governor**
- ❌ Tier 0 declared in `protected_zones.yaml`
- ❌ Tier 1 shed
- 🟠 Tier 2 pause on the governor's word
- ❌ Tier 3 true 0 MB standby
- ❌ `memory_sovereign.ladder` in policy
- ❌ one truth file, `sovereign_state.json`
- ❌ one shared embedder service
- ❌ hysteresis and minimum dwell for tiers
- 🟠 your apps: observe and suggest, never touch
- ❌ rate-of-change trigger
- ❌ standby, wake forecast, owner goal during standby
- ❌ kernel footprint budget

**Decisions, languages, standards**
- 📝 Decision 1: governor stops non-Tier-0 children
- 📝 Decision 2: four heavy domains become siblings
- 📝 governor forecasts from rates of change
- ✅ 🆕 C/C++ for portable hot paths (now recorded in `native/README.md` and the distribution spec §4.4)
- ✅ 🆕 C++ guardrails: `-Werror`, clang-tidy, sanitizers, fuzzing, pre-push gate, `native_cpp` zone (#71275). Only the `native_cpp` trust category is left, and it waits for TrustLedgerCore.
- 📝 Swift for the macOS boundary
- ❌ per-component budgets asserted at merge
- ❌ merge bars and targets
- 🟠 30-line rule (Python only, local hooks only; clang-tidy now applies the same limit to C++)
- 🟠 counted-work tests, mutants, strict comparison (🔄 test sessions start in half the time, #71281; comparison sizing, #71284; reusing main's results across merges, #71289)
- ✅ 12-03 order: receipt, North Star doc, fixes
- 📝 per-OS observer backends

### 💡 Proposed: what the doc doesn't cover yet (9)
The doc already covers swap, the compressor, true footprint, memory held by system processes, and recording thermal state. These are the gaps.

- 💡 **Sleep, wake and display off.** Capture streams are released when the lid closes or the display sleeps, and rebuilt on wake, with a wake forecast so the first frame isn't late.
- 💡 **Leak watch per component.** Each component's footprint slope over time is tracked; a sustained climb files a finding with a heap snapshot attached. It comes from the same derivatives the governor already reads, so nothing is computed twice.
- 💡 **GPU and Neural Engine share.** Unified-memory GPU and ANE use is counted per component (Core ML, Metal and capture), so the governor isn't blind to the memory it can't see in RSS.
- 💡 **Thermal and battery as inputs, not just records.** Under thermal pressure or on battery, the ladder lowers capture fps and pauses background work first.
  - 🟣 seed: #71353's cadence governor drops capture to 30 fps under sustained motion on battery, Low Power Mode or serious heat (below 30 only under critical heat or memory pressure, said through K6). Pausing background work first is not built.
- 💡 **Warm workers instead of spawning per check.** (🔄 measured 12-10 for test runs: a fork-from-warm worker saves about 0.5 s per file, about 6 minutes per full comparison. It is built and kept off.) Each `python -m` check costs a full interpreter start. Long-lived workers serve checks over the existing sibling protocol.
- 💡 **Shared-memory rings between processes.** The SPSC queue from #71275 extended across processes (`shm_open` and IOSurface), so frames and audio cross without a copy. That's rule 3's zero-copy ring, and RC2's "bytes stay".
- 💡 **The `native_cpp` trust category.** Once TrustLedgerCore exists: O+V earns `act` on C++ only through a run of clean landings, and loses it instantly on any sanitizer finding or crash.
- 💡 **Fuzzing that grows.** The fuzz corpus is kept between runs, coverage is tracked, and the sanitizer presets also run on the Linux and Windows hosts, not only this Mac.
- 💡 **Capture 4.** A live measurement after the GC changes, so the next round of work is ranked by data rather than by the 12-03 numbers.

---

## 👁️ Sight: the sight spec (2026-12-11) and the live-sight design note (2026-12-15)

The sight spec (`reports/2026-12-11-sight-benchmark-spec.md`) keeps its own progress table and is not counted here. The live-sight note (`reports/2026-12-15-sight-live-design-note.md`) is counted below.

### 🟢 Sight merged 12-12 to 12-16 (detail in the sight spec's "Merged 2026-12-14" and "Merged 2026-12-15")
- ✅ 🟢 #71314 sight Step 1b part 1: the protected-web-page rules (merged 12-12)
- ✅ 🟢 #71330 the benchmark's test window stops crashing (fonts made once, no App Nap); the harness never loads a stale capture build
- ✅ 🟢 #71331 the Phase 1 baseline results (in the sight spec)
- ✅ 🟢 #71333 pictures reach Claude through the lane; each job's `max_tokens` bounds its requests
- ✅ 🟢 #71335 one supervisor owns each capture stream's liveness and restarts (no silent blindness)
- ✅ 🟢 #71336 notice from the capture's dirty regions; the dHash motion gate deleted (it missed 99% of typing and scrolling)
- ✅ 🟢 #71337 Phase 2b: understand the changed regions (Haiku first, DoubleWord hedged, latest wins, spend budget); benchmark only until the data terms are verified
- ✅ 🟢 #71339 "stop looking": one capture gate for all 58 capture sites, every sight lease revoked, audit + confirmation, global hotkey (helper process)
- ✅ 🟢 #71340 the voice-unlock lock probe no longer overwrites the clipboard with a screenshot
- ✅ 🟢 #71332 a window's identity is the window server's exact id (hands, desktop watcher and sight)
- ✅ 🔵 #71342 a window named by its exact id is found whatever its kind, so 2b runs live: the first live run understood the dialog 3 of 3 (0.88 s median answer) and the burst 2 of 11 (up to 2.1 s behind)
- ✅ 🔵 #71343 the desktop engine imports no O+V again (the streaming quantile moved to core, DoubleWord's body through the voice lane); two other red tests
- ✅ 🔵 #71347 main's last 9 red tests: daily caps back to $5.00, the state-folder resolver imported the either-name way at every site, contract-checked test doubles
- 🔵 The sight spec is about **59% done** (7.65 of 13 milestones; 2 of 7 targets met): the table is in its "Progress"
- 🔵 🟣 Owed at the Mac: ~~the live 2b run~~ (done 12-15), the level-1 re-run (🟣 now on #71353: notice p95, CPU, ring laps and retries), still-screen wake-ups, repeated end-to-end runs; the comparisons for #71333–#71337
- ✅ 🟣 #71353 capture at the display's refresh under one rate envelope (`vision_loop.capture.envelope`: 60 fps on a 60 Hz display, was 15). The rate changes in place on display changes. A hysteresis governor steps to 30 only under sustained motion plus battery, Low Power Mode or heat. Ring health counted. 92/92 mutants

### 🟣 Live-sight design note (2026-12-15): 27 items, 📝 proposed, for you to lock

✅ 9 · 🟡 0 · 🟠 2 · 📝 9 · ❌ 7

**On main today (the egress audit, §1)**
- ✅ the screen gate: policy profiles, fail-closed, closed reasons, TOCTOU check (`frame_gate.evaluate_frame_egress`)
- ✅ the native filter gate: frames kept only after a confirmed filter change (`capture_filter_gate.h`, `filter_epoch`)
- ✅ stop looking: every capture primitive through one gate, with a coverage test (#71339)
- ✅ the data-terms gate holds continuous cloud sight shut (`sight.continuous_egress_terms_verified: false`)
- ✅ DoubleWord calls ask for zero data retention
- ✅ the one paid seam: lane switches, secrets scrubbed from the words, price, spend cap (`voice_brain_lane.paid_call`)
- ✅ exact region masking of fields JARVIS typed a secret into (`capture_mask`)
- ✅ every paid call held and settled per job in the spend ledger
- ✅ approval of risky steps through one live provider, never automatic (`agentic_safety_gate.confirm`)
- 🟠 the narrator core (`backend/vision/understand/`) exists, but only the benchmark calls it
- 🟠 screen text is marked untrusted only in the prompt, not in code

**Gaps before the narrator goes live (§1)**
- ❌ G1 `sight_understand` is mis-nested in the policy (outside `callers:`): strict today only by the default
- ❌ G2 the paid seam checks words, not pictures: it should refuse an image without the screen gate's verdict, with a coverage test
- ❌ G3 which pictures left: crop structure added to the spend ledger's record (never pixels or text)
- ❌ G4 region masking beyond secret fields: password fields, sensitive windows, banners (extend `capture_mask`)
- ❌ G5 Anthropic data terms verified (your action), then the flag set
- ❌ G6 provenance in code: a screen-derived recipient or goal is not marked anywhere
- ❌ G7 "watching" and "sending" indicators

**The pipeline (§2)**
- 📝 Tier 0: a model-free reflex from the Accessibility tree, completion confirmed by the event layer
- 📝 Tier 1: the local event layer, with cycle suppression for carets, spinners and ads
- 📝 Tier 2: the existing narrator wired to live events, streaming actions, a J-Prime lane later
- 📝 Tier 3: the thinker, on policy triggers only

**Security locks (§3)**
- 📝 3.1 region masking and the TOCTOU drop
- 📝 3.2 one taint lattice; tainted or risky steps need approval of the exact action
- 📝 3.3 split privilege (`jarvis-sightd` for Screen Recording, a clicker for Accessibility); the macOS 27.3 probe

**Acceptance (§4)**
- 📝 benchmark measures: click latency, spend per scene, wake-ups, miss rate
- 📝 negative security tests: TOCTOU, overlap, prompt injection, stop looking, coverage

**Open for you (not counted):** D1 click-latency target · D2 narrator waits for `jarvis-sightd` · D3 cycle defaults · D4 the Mind's caller to strict · D5 masked versus refused apps

---

## 🧭 North Star autonomy and cockpit (2026-12-03): 54 items (+ 💡 9 proposed)

✅ 18 · 🟡 2 · 🟠 12 · 📝 8 · ❌ 14 (🔷 was ✅ 12 · 🟡 8 · 🟠 12 · 📝 8 · ❌ 14 on 12-10, and ✅ 12 · 🟡 8 · 🟠 11 · 📝 9 · ❌ 14 before that)

**Fix series and baseline**
- ✅ F1 hermetic test guard (#71240)
- ✅ F2 reservation by prediction (#71237)
- ✅ F3 owner immunity, lanes, dormancy seam (#71239)
- ✅ F4 redaction freeze and O+V starvation (#71236)
- ✅ F5 one active-model catalog (#71238)
- ✅ baseline memory capture
- 🟠 Memory Sovereign Phase A (🔄 A1 and A2 merged in #71285)

**Money**
- ❌ allowance envelopes in Aegis (per day, hour, op, month)
- ❌ owner's reserve
- ❌ fold `spend_pools` into the envelopes
- ❌ `/budget` shows the envelopes and proposes changes
- 🟠 remove the session budget as a separate judge
- 🟠 Opus and Fable need owner-direct or a roadmap grant (gated per job, not per who asked)
- 📝 signed roadmap with a key O+V can't read

**Safety and autonomy**
- 🟠 protected zones (no Tier 0 list yet)
- ✅ zero-push air-gap
- 🟠 autonomous `act` locked behind Item 6 (off by default only)
- 🟠 value-of-information allocator (first slice only)
- 🟠 one gate for money and memory together (two separate gates today)
- ❌ expected cost to complete; stop after an identical failure
- ❌ split a goal that is too large
- ❌ one `LaneDescriptor` for every endpoint

**Senses and trust**
- ✅ same-sense effect check (exists, but never runs while senses only observe)
- ❌ blast-radius attribution and bisect
- ❌ Bayesian `TrustLedgerCore`
- ❌ trust visible in the cockpit
- ✅ one dormancy seam at intake
- ✅ owner work first, with the express slot
- ❌ `OrganismCorrelationWindow` (one incident from many senses)
- 🟠 a landing that breaks boot is undone (but not quarantined)

**Cockpit**
- ✅ 🔷 `CockpitViewModel` (#71299)
- ✅ 🔷 inline rendering in the normal buffer (#71299)
- 🟠 the "After" cockpit (no Loop A/B tags or next-step chips)
- 🟠 live feed of both loops
- ❌ Loop A writes a finding when it hits its ceiling

**Senses roadmap**
- 🟠 event-driven senses (20 s settle, no 2 s target)
- ❌ `senses.mode: propose` (still `observe`)
- ❌ hearing back on

**Decisions**
- 🟠 🔄 Item 6a–6e: 6e, the plan gate fails closed, merged (#71283); plan-digest binding open (#71288); 🔶 6a-0, the owner-authority zone (signer, build, gates and pin protected), merged (#71310); 6a–6d design only
- 📝 roadmap scopes widen toward L5
- 📝 §6.1 envelope values ($5 / $1.50 / $1 / $50–75)
- 📝 §6.2 ask only when nothing fits
- 📝 §6.3 trust bars
- 🟡 §6.4 signed-off cockpit mockup (partial)
- ✅ §6.5 dormant admits `OWNER_DIRECT` only
- 📝 §6.6 owner's reserve of $2

**After the doc**
- ✅ autonomy Stage 1 at `approval_required`
- ✅ 🔷 Stage 1 follow-up (#71297)
- 📝 Stages 2–4
- 📝 standing budget grant
- ✅ 🔷 cockpit wiring switch (#71299)
- ✅ 🔷 PR W waveform (#71302)
- 🟡 PR R web research
- ✅ 🔷 the other staged fixes (#71292–#71298)

### 💡 Proposed: edge cases and the alien-technology layer (9)
- 💡 **Envelope edge cases.** A price that changes mid-op, cached-token discounts, refunds of failed calls, the per-day boundary in your timezone (not UTC), two reservations racing for the last dollar, and accounting for a call that half-completed.
- 💡 **Taint from every sense.** Text O+V read from the screen, an email or a web page carries a taint that follows it into any plan. A tainted plan can't raise its own autonomy, which closes prompt injection through the senses. This extends PR R's `external_web` cap to all five senses.
  - 🟣 designed for sight as one lattice (`UNTRUSTED_SCREEN`, `UNTRUSTED_WEB`, `OPERATOR_DIRECT`) in the live-sight note §3.2. The `external_web` cap it would extend was never built (not on main).
- 💡 **Signed landings.** Every autonomous commit is signed with O+V's own key, so "O+V wrote this" is verifiable rather than just a trailer.
- 💡 **Chaos drills.** Scheduled, harmless fault injection proves undo, quarantine and the global stop still work, and records how long each took.
- 💡 **Regret as a signal.** Your rejections, undos and edits of O+V's work feed TrustLedgerCore as outcomes, not just successful landings.
- 💡 **A degraded-mode ladder.** What O+V does when J-Prime is down, the network is down, the disk is full or credit is gone: each step declared in policy and shown in the cockpit.
- 💡 **Forgetting.** Retention limits and a "forget this" command for sense ledgers and transcripts, honoured by the redactor and the replay ring.
- 💡 **Goal-level counterfactuals.** Before a large goal starts, estimate its effect on each sense and its cost; afterwards, compare the estimate with what happened, and learn from the gap.
- 💡 **Calibration report.** How often O+V's confidence matched reality, per area. It's what lets the trust bars (§6.3) be set from evidence.

---

## 🖥️ O+V Cockpit spec (2026-12-07): 108 items (+ 💡 31 proposed + 🔁 32-row Claude Code table)

✅ 30 · 🟡 1 · 🟠 25 · 📝 28 · ❌ 23 · ❔ 1 (🆕 27 items from §18, added 12-09; 🔷 was ✅ 8 · 🟡 23 · 🟠 24 · 📝 28 · ❌ 24 · ❔ 1 on 12-10, and ✅ 4 · 🟡 22 · 🟠 22 · 📝 32 · ❌ 27 · ❔ 1 before that)

**Slices**
- ✅ Slice 1: event stream with shared IDs; the supervisor log writes from it
- ✅ 🔷 Slice 2: `CockpitViewModel`, pure `render()`, golden tests (#71299)
- ✅ 🔷 Option 1 seam: `cockpit.mode: legacy|shadow|v2` and `ov --cockpit=` (#71299)
- ✅ 🔷 Slice 3: op blocks, `Task(…)` blocks, tool calls, spinner, snake (#71300)
- 🟠 Slice 4: agent list and hint states are built; five-senses turn blocks are not (🆕 designed in §18.1 as slice 4b; 🔄 §18.1 build steps 1–2, turn names and turn events on the spine, merged in #71286; 🔷 the agent list and hint states merged in #71301)
- ❌ Slice 5: talk and steer, inline decisions, away summary, undo, budget states
- 🟠 Slice 6: attach `view` frame, then removing the old frames
- ❌ Slice 7: commands at L5

**🔷 Wave 2 landed 12-11 (notes; not counted)**
- 12-10: #71284 comparison sizing, #71283 plan gate fails closed, #71286 turn spine, #71285 sight leases, #71287 screen privacy, #71289 comparison base reuse, #71290 Order-2 manifest and fail-closed floor.
- 12-11: #71292 Fix 1 (invariant fact cache), then #71293 attachments.
- 12-11, on the operator's decision: the nine remaining branches were compared once, together, as one stacked tree against main (2,906 test files: 0 branch-only, 0 changed failures), then merged in order as #71294–#71302. Main is `228c008665`, and its tree is the one that was compared.
- 🔶 Since: Fix 2 (hermetic intake) merged as #71309. The comparison slot ledger's policy is #71311, open: it waits on your answer about `max_stale_merges`. PR R (web research) is a local branch (`feat/ov-governed-web-research`), not yet a PR.
- 🔶 No cockpit PR merged on 12-12, so the cockpit items below are as they were on 12-11.

**Layout and theme (§2–§3)**
- ✅ 🔷 §2 grid contract (columns, wrapping, one dim echo) (#71299)
- ✅ 🔷 §2.1 tool-call and shell formatting (#71300)
- ✅ 🔷 §3 ⏺ colour carries meaning; O+V spinner verbs; accent frame (#71300)
- ✅ 🔷 §3 snake: moves while working, amber ball when it needs you, still when idle (#71300)
- ❌ §3 O+V mark shown once, at first launch

**Op blocks (§4)**
- ❌ each block opens with the sense that noticed and why it acted
- ✅ 🔷 several ops at once, one `Task(…)` block each (#71300)
- 🟠 self-undo journaled when a landing makes a sense worse
- ❌ every landing shows `/undo o-N`, every decision `/why o-N`
- ❌ every block states its autonomy level
- ❌ North Star tier A–D in the attach line and `/organism`
- 🟠 "while you were away" block on return
- ✅ 🔷 finished-op block: steps with durations, totals line, typed outcome (#71300)

**Hint line and agents (§5–§6)**
- ✅ 🔷 hint-line states, priority and truncation (#71301; only "needs you" has a live source so far)
- 🟠 typing `/` opens the command list
- 🟠 shift+tab cycles autonomy (two different shift+tab bindings on main)
- ✅ 🔷 agent list under the prompt (#71301)
- ❌ arrow into the list, Enter for transcript, steer/pause/stop, Esc back

**Talk, steer, approve (§7)**
- ❌ talk: one classifier from capability contracts, streamed answers
- ❌ steer: talk naming an op; `esc` opens a steer prompt
- ❌ autonomy by talk ("be more careful"), echoed
- ✅ pasted text collapses to `[Pasted text #1 +N lines]`
- ❌ graded interruptions 1–4
- ❌ approve in line: chips under the diff, Tab prefills, never a bare Enter
- 📝 approval by voice, after Item 6's signed token

**Senses and events (§8–§10)**
- ❌ five-senses turn block (one `⎿` per sense); 🆕 design in §18.1
- 🟠 `/senses` full table
- ❔ the cockpit never shows or stores raw audio or pixels (no test found)
- 🟠 senses, findings, incidents, ops, landings, undos and budget as typed events (op and backlog events, and 🔄 turn events since #71286; findings are not published yet)
- ✅ the supervisor log writes the same events, searchable by ID
- 🟠 the backlog is one queue
- ❌ one supervisor line at attach; boot detail behind `/organism`
- 🟠 view-model fields (missing conversation, decisions, sense_turns, budget)
- 🟠 one `render()` for both the in-process REPL and `ov attach` (the REPL doesn't use v2 yet)
- ✅ 🔷 prompt_toolkit plus Rich, no full-screen app (#71299)

**The seven fixes (§11)**
- 🟠 fix 1: one mode, cycled with shift+tab
- 🟠 🔷 fix 2: one spend source (`SpendTally` merged in #71299; `s2_predictive_budget` and `soak_circuit_breaker` still read the open-only total)
- ✅ 🔷 fix 3: op count never 0 while an op runs (#71299)
- 🟠 fix 4: no false stale-binary warning (it still tells you to `pip install -e`)
- ❌ fix 5: typed input echoed once
- ✅ 🔷 fix 6: raw op id replaced by the totals line (#71300)
- 🟠 fix 7: grid, no boxes, width-aware hint line, relative paths

**Decisions, budget, features (§12–§15)**
- ✅ 🔷 golden tests at 60/80/120/200 columns (#71299)
- ✅ 🔷 decision 1: layout with two purple rules, snake on the top rule (#71299)
- 📝 decision 2: `esc` steers; pause at the next phase seam
- 📝 decision 3: rejection needs a policy category
- 📝 decision 4: spoken away summary, gated by presence and quiet hours
- 📝 standing budget grant (P0/P1, ≤ $20/month)
- 📝 owner reserve; `/budget raise` by operator key only
- 🟠 account credit: never buy, forecast from the ledger
- 🟠 🔷 grant, ceiling and credit hint states (drawn since #71301; no live budget source yet)
- ✅ 🔷 feature 1: the snake is the five senses (#71300)
- ❌ feature 2: announce, then act ("starts in 10s · esc to hold")
- 🟠 feature 3: tab title shows state; one notification when it needs you
- ❌ feature 4: daily brief at the first attach of the day
- 🟠 feature 5: `/replay <id>`
- 🟠 feature 6: thinking shown on ctrl+o (ctrl+o isn't bound live)

**Commands (§16)**
- ❌ plain-words router; the chosen command is echoed
- ❌ looking commands surfaced automatically
- ❌ housekeeping commands run by O+V itself
- ❌ operator powers offered as chips
- ❌ remove commands that surfacing covers

**Locks (§17; first written L1–L6, renamed 12-11 so "L" means only the autonomy levels)**
- 📝 Lock 1: every budget figure comes from named policy envelopes
- 📝 Lock 2: four-level `esc` stack
- ✅ 🔷 Lock 3: snake driven by semantic state; timers off when idle (#71300)
- 🟠 Lock 4: one event spine that every reader reads
- 🟠 Lock 5: the live region is capped and reflows on resize (🔷 the cap merged in #71300)
- 📝 Lock 6: prompt-injection isolation for the router

**Related**
- 📝 Slice 6 flips the default to v2 and deletes the old frames
- ✅ 🔷 PR W waveform (#71302)
- ✅ autonomy Stage 1 (#71272)
- ✅ 🔷 Stage 1 follow-up (#71297)
- 🟡 PR R governed web research

### 🆕 §18: turn blocks, the improvement loop, L4/L5 (27, added 12-09)
**Why the turn blocks aren't built (§18.1, found in the code)**
- 🟠 🔄 no sense or turn event reaches the cockpit. Turn events now do (#71286); sense findings (step 3) still don't
- ✅ 🔷 the snake's five segments never light (Slice 3 bug): every event's `who` is `JARVIS` or `O+V`, never a sense. Fixed in #71300: a segment lights for an event whose speaker is that sense
- ✅ 🔄 one turn has three IDs; the hands and Sight ledgers have none. Fixed in #71286: one `v-N` name per turn, stamped by the hands, observation and hearing ledgers
- ✅ 🔷 the senses are listed twice: `cockpit.senses` beside `senses.declared`. Fixed in #71300: the cockpit's copy is deleted, a second list is refused, and a guard test fails if a cockpit module spells a sense name
- ✅ 🔄 "usually" was learned only inside `body_sense`. Fixed in #71286: one learned baseline (`sense_baseline.py`), used by body and hands

**Turn-block design (§18.1, slice 4b)**
- ✅ 🔄 turn IDs on the spine; ledger writers stamp the ambient turn from the contextvar (#71286; named `v-N` because `t-N` was already taken by `/expand` and `/cancel`)
- ✅ 🔄 kernel publishes `turn.opened/milestone/look/act/settled`, structure only (#71286)
- 📝 `Sense.turn_line()`: each sense writes its own line; snake segments from `sense_registry`, `cockpit.senses` deleted
- 🟠 🔄 one learned-baseline service per (sense, stage, context); "usually" only when surprising. The service exists and two senses use it (#71286); context keys and "only when surprising" are not built
- 📝 `SenseSensor` publishes `finding.opened` with its turn IDs; each sense publishes under its own name; reading block joins t → f → o
- 📝 adaptive commit: a block leaves the live region once its senses settle or their learned p95 passes
- 📝 ctrl+o stage timeline per sense (the only view with clock times)
- 📝 edge cases: interrupted turn, unverified speaker, attach mid-turn with lost count, turns among ops, kernel restart → `unfinished`
- 🟠 🔄 privacy: words never on the spine or supervisor log (✅ #71286, tested); only the owner's cockpit reads them, when `words_kept` (not built)

**The improvement loop (§18.2)**
- 📝 one chain, one block per step: finding → announce → plan → code → test → shadow → land at restart → prove → keep or undo
- 📝 the `Task(…)` block shows reads, ctrl+o thinking, diffs, tests and the shadow replay
- 📝 the result is measured on the finding's own ledger (before → after), held for restart
- 📝 proof after the restart from real turns; trust per sense and kind of change; the finding closes
- 📝 every landing is checked against all the senses; a regression in any sense undoes it with the reason
- 📝 agent rows show a protected-zone change as `needs you · consent`
- 📝 spinner and hint line while measuring in shadow

**L4 and L5 (§18.3)**
- 📝 L5 = a roadmap signed each quarter; O+V picks its own goals inside it
- 📝 levels per sense (Sight at L5 while Hearing is at L4); hint line `L5 · Sight, Body · L4 · Hearing, Hands`
- 📝 shift+tab steps down freely; stepping up needs the operator's signature (the recursion bound)
- 📝 human at every level: protected zones, its own ceiling, the kill switch, its own authority
- 📝 L5 daily brief: per-sense lines, roadmap progress, `/roadmap`
- 📝 path: 4b → Item 6 → quarantine + persistent trust → signed domains (L4) → roadmap (L5)

**Open for you (not counted):** the quote line (exact words or a derived summary); quiet senses hidden or folded. (Decided 12-09 and done in #71300: the dark snake is fixed.)

### 🔁 Claude Code → O+V, converted for L4 (32 rows; corrected 12-09)
On 12-09 I checked the code before writing this table. O+V already has more of Claude Code's features than my first list said: rewind, plan mode, hooks, skills, sessions, permissions, `/compact`, `/model`, `@file`, ctrl+r and `/btw` all exist as modules. The real gap is that many of them are **off by default, not reachable from the cockpit, or driven only by you**. At L4, each feature needs four things:
- **O+V uses it on its own;**
- **you can override it;**
- **every use is an event on the spine;**
- **a policy bound limits it.**

Status for O+V today: ✅ exists and on · 🟠 exists but off, partly done, or not in the cockpit · ❌ missing · ❔ not checked

| # | Claude Code | O+V today | L4 conversion | Human stays for |
|---|---|---|---|---|
| 1 | Checkpoints, `/rewind` | 🟠 `checkpoint_rewind.py` (git refs, files only; used by the loop, no `/rewind` verb, no conversation rewind) | Every landing is checkpointed. O+V rewinds itself when the same-sense check says a landing made things worse. A rewind that a later landing depends on is refused, and that landing is named | rewinding anything already published or written by a person |
| 2 | Plan mode | 🟠 `plan_mode.py` dry run, `/plan` approval, `/show_plan` | O+V puts itself in plan mode when the value-of-information allocator says uncertainty is high or the blast radius is large | plans that touch a critical class (L4 boundary below) |
| 3 | Auto-compaction, `/compact` | ✅ Gap #8 and `/compact` | A context meter in the cockpit. Compaction can never drop evidence an approval relies on | — |
| 4 | Todo list | ❌ (plan.1 already holds the ordered changes) | The task list is derived from plan.1 and ticked by landing events | — |
| 5 | `@` mentions | ✅ `@filepath` · ❌ `@o-N`, `@f-N`, `@sight` | One reference resolver for files, ops, findings and senses | — |
| 6 | `!` shell mode | ❔ | Goes through Venom's `bash` sandbox and the protected zones | commands in a critical class |
| 7 | Queue or interrupt while working | ✅ `/btw`, esc cancels · ❌ steer | Talk that names an op becomes a steer; anything else queues visibly | — |
| 8 | ctrl+r history | ✅ FileHistory | Extend to `/search` over the event spine | — |
| 9 | `/resume`, continue, fork | 🟠 `/session`, `session_browser`, `session_continuity` (behind a flag) | The organism never stops, so a session is just a view of it. A fork runs a what-if in a worktree | — |
| 10 | `/export` | ❌ | Redacted markdown generated from the event spine | — |
| 11 | Hooks | 🟠 lifecycle hooks on phase boundaries (on); Venom tool hooks (off by default) | Hooks only watch or veto, never approve. After repeated rejections of the same kind, O+V proposes a hook | adding or changing a hook (it is a guard on O+V itself) |
| 12 | Skills | ✅ skill registry and the Venom bridge | O+V drafts a skill from patterns that worked repeatedly | adopting a new skill (Order-2) |
| 13 | Plugins | 🟠 `plugin_manifest.py` | Signed manifests only | installing a plugin |
| 14 | Custom commands | 🟠 auto-discovered `*_repl.py` (code only, no markdown commands) | Markdown commands in the same palette | — |
| 15 | Permission modes, `/permissions` | ✅ risk tiers and Sentinel · 🟠 `inline_permission` (off), `tool_permissions`, `permission_classifier` | Remembered permissions mean fewer questions but never widen into a critical class. The mode is the autonomy stage | widening any permission |
| 16 | `/model`, effort | ✅ `/model`, route-based | Chosen by the budget envelope and value of information; refused outside the envelope | going above the envelope |
| 17 | Subagents, `/agents` | ✅ EXPLORE/REVIEW/PLAN/GENERAL and L3 worktrees (the fan-out layer, not a level) | An agent list in the cockpit with steer, pause and stop | — |
| 18 | MCP | ✅ sterile sandbox, telemetry guard | Taint follows MCP output into plans | ops that read untrusted telemetry (already enforced) |
| 19 | Web fetch and search | ✅ tools · 🟡 PR R governed research | Structured research first; each hop is checked for SSRF | — |
| 20 | Memory (CLAUDE.md, `/memory`) | 🟠 `UserPreferenceMemory` and extraction after rejections; no verb to view or edit | O+V shows each memory it writes; you can edit it or say "forget this" | memories that change the rules O+V follows |
| 21 | Status line | 🟠 live status line, not configurable | Fields come from the view model, set in policy | — |
| 22 | Output styles | 🟠 `/narrate` levels | Detail adapts to what you expand | — |
| 23 | Vim mode, keybindings file, multiline input | ❔ | prompt_toolkit already supports them; needs a policy file | — |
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

### 🎯 L4: what it means for O+V, and where you stay in the loop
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
1. 🟠 🔄 Item 6: the plan gate fails closed (6e ✅ #71283); an approval is bound to its plan's digest (🟡 #71288, open); 🔶 6a-0, the owner-authority zone, merged (#71310), and the plan re-made against main (#71307); signed approval 6a–6d 📝.
2. ❌ Allowance envelopes and the owner reserve.
3. 💡 Taint from every sense.
4. 💡 Approvals bound to the diff hash; escape-code stripping.
5. ❌ TrustLedgerCore, plus 💡 regret signal and calibration report.
6. ❌ Blast-radius bisect, plus 💡 dependency-aware rewind.
7. 💡 Degraded-mode ladder and global stop.
8. ❌ `senses.mode: propose`, then act.
9. 📝 the signed per-sense domains that are L4 (§18.3). Autonomy stages 2–4 are capability gates (the swarm, workspace promotion, GRPO training), not this rung; the 12-09 note "stage 4 = L4" was wrong.

### 💡 Proposed: edge cases and nuances the spec doesn't name (17)
- 💡 **Escape-sequence injection.** Text from models, tools, screen OCR and the web has terminal control codes stripped (CSI, OSC, and OSC 52 clipboard writes especially) before it reaches `render()`. Today a model could print an escape code that rewrites your clipboard or the window title.
- 💡 **Approval bound to the exact diff.** (🔄 seed: #71288, open, binds a plan approval to the plan's digest.) An approval names the diff's hash. If the change differs from what you saw by even one byte, the approval is void and you're asked again (no time-of-check/time-of-use gap).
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

### 💡 Proposed: the alien-technology layer (14)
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

## Appendix: merged outside the docs, in flight, testing, follow-ups

### 🟣 Merged 12-15 outside the docs
- ✅ 🟣 #71351 the research paper's §116 (related work: OpenAI's Skydive)
- ✅ 🟣 #71352 docs: JARVIS and the Industry, a timeline rendered from sourced facts

### 🔄 Merged 12-09 to 12-11 outside the docs
- ✅ #71280 one machine-wide commit-grant ledger
- ✅ #71281 test sessions start in about half the time; the comparison engine's policy
- ✅ #71284 comparison sizing: DOC_ONLY, FOCUSED and FULL tiers from the diff
- ✅ #71289 comparison base reuse: a verified branch's results become main's after its merge, and earlier main results are carried when their inputs are unchanged, with an audit sample and a drift stop
- ✅ #71287 privacy: one screen authority, and no capture of the user's screen during CONTEXT_EXPANSION (§114.8 defects 1 and 3)
- ✅ #71290 the Order-2 manifest is tracked again, and it, the GATE seam and the boundary floor fail closed (§114.8 defects 2 and 14)

- ✅ 🔷 #71292 Fix 1, invariant fact cache: the heaviest invariant tests go from 4–10 minutes to about 1
- ✅ 🔷 #71293 attachments: one admission authority for every producer; the type is read from the bytes; bounded and checked at send; J-Prime sends images (§114.8 defects 4, 5, 7–13)
- ✅ 🔷 #71294 one route-gate contract for the Iron Gate and tool masking
- ✅ 🔷 #71295 six §114.8 paper defects: graduation offer, compaction caller, DoubleWord pricing, flow-mode rescan, the attachment live-fire test's pass rule, stale names
- ✅ 🔷 #71296 tests that leaned on live state, stale fakes, and one real hedge bug
- ✅ 🔷 #71298 green-main hygiene: no loop spins, no work on a dead loop, a failed start lets go of its port
- ✅ 🔷 comparison engine (tools, outside the repo): only pytest's own failure lines count as failures; results kept under the old rule are read by today's rule

- ✅ 🔶 #71304 spine tests start from the policy's own section, so a new required key can't break them
- ✅ 🔶 #71305 exercise 15.5 teaches the admission authority (type from the bytes, send rules per provider)
- ✅ 🔶 #71306 names: one autonomy ladder; "L" means only L4/L5; the cockpit spec's locks are Lock 1–6
- ✅ 🔶 #71307 Item 6 re-planned against main (four findings change the 12-02 plan)
- ✅ 🔶 #71309 Fix 2: a stopped intake leaves nothing running; one hermetic intake fixture for tests
- ✅ 🔶 #71310 Item 6a-0: the owner-authority zone (signer, build, gates and pin protected)
- ✅ 🔶 #71308 the sight benchmark spec (`reports/2026-12-11-sight-benchmark-spec.md`)
- ✅ 🔶 #71312 sight Step 1a: capture only allowed apps; protected apps' windows never captured
- ✅ 🔶 #71313 sight Phase 0: the instrument fixes and the benchmark harness core
- ✅ 🔶 #71316 comparisons sized by what a test reaches, not by package or file name
- ✅ 🔶 #71317 the O+V work follower ends with its O+V and never answers its own answer

**In flight (not counted)**
- 🟡 #71288 an approval binds to one plan, and every wait is on the spine (open)
- 🟡 🔶 #71311 the comparison slot ledger's policy (open; waits on your `max_stale_merges` answer). The ledger code itself is reviewed (173 of 173 mutants killed) and not installed
- 🟡 🔶 #71318 every input a native build needs is declared and fetchable: the ONNX Runtime archive from a checksum-pinned mirror (Microsoft's host serves the wrong certificate), pybind11 declared. Proven on a clean GitHub Mac: all three native parts built (open; its comparison is next)
- 🟡 PR R, governed web research: a local branch, rebased after Wave 2, not yet a PR
- 🟡 🔶 the comparison tool's next version (follows child processes, carries unchanged branch results): its suite passes; its 75 mutants run on GitHub (`trinity-cmp-tools`) before it is installed
- 🔷 Withdrawn: the `JARVIS_PROJECT_ROOT` scan fix. #71296 fixes the same pin, with an identical scan over all 3,939 backend files

**🔶 Testing moved to GitHub (12-12; not counted)**
- Public snapshot repos (`trinity-jarvis`, `-prime`, `-reactor`: text only, no history; the originals stay private) run every comparison on GitHub: about 2,900 files on Linux machines, and the files Linux cannot judge on up to 5 GitHub Macs with the Mac's own Xcode (27.2), within GitHub's 20 machines at once. Machines per pool are chosen per run from measured times.
- The Mac stays the merge gate until GitHub's verdicts match its own: no false green, no unjudged file, and a run of exact matches. The first pairs (#71317, #71313) count as diagnostic only, not toward the switch.
- 🔵 **Your decision, 12-14 evening:** GitHub is the gate, and the Mac runs only the files GitHub cannot judge (the parity plan's Stage 1 subset). First used for #71347: GitHub run 49453606436 (Linux 3,052 and macOS 240 files, no new failures) and a Mac subset of 334 files (nothing new, 7 fixed). Each such PR also counts as a parity pair.

**🔷 Follow-ups found during Wave 2 (not counted)**
- the semantic index's background build outlives a stopped router, leaving a `git log` child (also on main before Wave 2). It needs a build that can be abandoned, on Fix 2's `owned_work`; 🔶 Fix 2 is merged (#71309), so it can be built now
- ✅ 🔶 paper exercise 15.5 taught attachments typed by extension: fixed in #71305
- ✅ 🔶 three spine test files hard-coded every `event_spine` setting: fixed in #71304
- the comparison engine rewrites its 84 MB timing file after every batch

**🔶 Follow-ups found 12-12 (not counted)**
- the audio daemon's package says it builds with Swift 6.0 or later (`swift-tools-version: 6.0`), but the Xcode 16 compiler rejects two lines that newer Swift accepts (`Models.swift:175` sends a non-Sendable stream; `Diagnostics.swift:184` is too slow to type-check). Either the declared version rises or the two lines change
- the ONNX Runtime archive comes from a mirror until Microsoft's `download.onnxruntime.ai` serves a certificate for its own name; the URL then points back and the checksum stays (`VENDORED.md`)
- GitHub's native build job reports one result for both trees; it should report the branch and the base separately, so a broken base never reads as a broken branch

**🔵 Follow-ups found 12-14 and 12-15 (not counted)**
- On GitHub's Linux machines `test_stop_looking` fails to import (it looks for portaudio at import time) and `test_global_hotkey` times out; `test_sight_bench_core` needs a skip on Macs without Quartz. Next PR
- `scripts/install_live_fire_soak_cron.sh` creates the live log folder even on `--launchd-dry-run`, so its test errors on a fresh tree's first run
- in the Mac subset, pytest hangs at exit after its summary: a test leaves a thread running

---

## Totals

| Doc | In the doc | 💡 Proposed | Total if all accepted |
|---|---|---|---|
| 🖥️ Cockpit | 108 | 31 (17 edge cases · 14 alien layer) + 🔁 32 Claude Code rows (✅ 16 · 🟠 12 · ❌ 2 · ❔ 2 in O+V today) | 139 + table |
| 🧭 North Star | 54 | 9 | 63 |
| 🧠 Memory Sovereign | 77 | 9 | 86 |
| 👁️ Live-sight note | 27 | 0 | 27 |
| 📋 Product PRD | 19 | 0 | 19 |

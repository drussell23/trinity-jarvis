# Design-doc checklist, with proposed additions (2026-12-09, updated 2026-12-10, 2026-12-11, 2026-12-12, 2026-12-14, 2026-12-15, 2026-12-16, 2026-12-27, 2026-12-28 and 2026-12-29)

The operator · December 9th, 2026 · updated December 10th, 11th, 12th, 14th, 15th, 16th, 27th, 28th and 29th, 2026

**🔷 Names (12-11):** L4 and L5 are rungs of one autonomy ladder; L5 is reached through L4, sense by sense. The cockpit spec's §0 maps them to the North Star tiers and separates them from autonomy stages (capability gates), the §17 locks (now Lock 1–6) and memory tiers.

**Key:** ✅ merged on main · 🟡 built, not merged · 🟠 partly done · 📝 decided, design only · ❌ not started · ❔ unverified · 🆕 changed since 12-08 · 🔄 changed 12-10 · 🔷 changed 12-11 · 🔶 changed 12-12 · 🟢 changed 12-14 · 🔵 changed 12-15 · 🟣 changed 12-16 · 🟤 changed 12-27 · ⚫ re-checked against the code 12-28 · ⚪ re-checked against the code 12-29 (all 285 lines, `main` b7f249b6ae; read, not run) · 💡 PROPOSED, not yet in any doc: needs your OK before it counts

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

✅ 1 · 🟡 0 · 🟠 11 · 📝 1 · ❌ 6 (⚪ every line re-checked against the code on 12-29; was ✅ 2 · 🟡 0 · 🟠 7 · 📝 2 · ❌ 8 before)

**Hearing**
- 🟠 H1 a voice turn never affected; the voice path is Tier 0 (Tier 0 is not yet declared in `protected_zones.yaml`) ⚪ The tier0 zone naming the voice path is on main and O+V gives way to a live voice turn, but no shed ladder reads the zone's components, and no run has measured that a voice turn is unaffected.
- ❌ H2 the speaker check in Core ML inside `audiod` (Memory Sovereign (3), B2)
- ❌ H3 hearing back on as a sense (North Star)
- ❌ H4 a time-to-first-sound target set from measurement, and met (no bound set; measured p50 2.9 s, worst 7.0 s)

**Sight**
- 🟠 S1 capture at the display's refresh; a still screen nearly free (#71353) ⚪ The rate envelope is on main; the capture core was measured at 56.4 of 60 fps and 0.03 fps still on 12-13, before #71353, but the re-run on #71353's production path and the engine's still-screen wake-ups are not measured.
- 🟠 S2 the fourth-round targets (2 of 7 met, per the sight spec's progress) 🟤 #71355 removed the burst livelock, but target 6 (burst freshness) stays unmet at `flow.max_in_flight: 1`; no measured run since 12-15. Targets 3, 4 and 7 are unmeasured; target 4 also needs the 2c reader, which is not built.
- 🟠 S3 live sight only under the five controls (live-sight note) ⚪ The one checked and logged exit, the indicators and stop looking are on main and in use; masking covers only fields JARVIS typed secrets into, screen text is not marked in code, and jarvis-sightd does not exist.
- 🟠 S4 data terms verified before continuous cloud sight (live-sight G5) ⚪ The gate that holds the continuous stage shut is on main, but the providers' terms are not verified, and ghost_watch's repeated paid looks do not ask that gate.

**Hands**
- 🟠 K1 never take the cursor: cursor-free clicks measured for AppKit windows; 🟤 Chrome pages (take a background click), Electron and Safari pages (drop it, so the Accessibility press goes first) were measured 2026-11-21 (`backend/ghost_hands/pid_click.py`). Catalyst and SwiftUI are not measured, and seven cursor-taking files are still fenced in `tests/core/test_nothing_takes_the_cursor.py`
- ✅ K2 risky steps need approval, and silence is a no (`agentic_safety_gate`)
- 📝 K3 the Accessibility reflex without a model (live-sight Tier 0)
- ❌ K4 one hands helper holding only Accessibility (Memory Sovereign (9)/B4)

**Body**
- 🟠 B1 one memory authority in tiers (Phase A: A1, A2 merged; tiers and the ladder not built) 🟤 the one truth file and the four judges are built in #71326 (🟡 open, conflicting with main; waits on the Windows check).
- ❌ B2 a JARVIS + O+V footprint budget set from the baseline, as a merge bar
- 🟠 B3 no steady-state loop freeze (K1–K3, K6 merged; 107 stalls in the third capture) 🟤 the last capture is still 12-06; no steady-state lag bound is in policy yet.
- 🟠 B4 the user's apps observed and suggested, never touched 🟤 "never touched" is now enforced at every kill site (#71386); "suggest" is not built.

**Promise**
- 🟠 P1 said-versus-running mismatches reported (`promise_sense` declared; senses run in `observe` mode)

**Together**
- ❌ T1 the five senses at once, in one measured run on the 16 GB Mac
- 🟠 T2 see and stop each sense ("stop looking" for sight is merged; the other senses have none)

**Open for you (not counted):** P1 first-sound target · P2 footprint budget · P3 which senses get autonomy first · P4 which senses ship in consumer v1 · P5 the live-sight D1–D5

---

## 🧠 Memory Sovereign (2026-12-03): 77 items (+ 💡 9 proposed)

✅ 25 · 🟡 4 · 🟠 20 · 📝 8 · ❌ 20 (⚪ every line re-checked against the code on 12-29; was ✅ 22 · 🟡 6 · 🟠 20 · 📝 8 · ❌ 21 before; ⚫ re-checked against the code on 12-28; 🟤 was ✅ 23 · 🟡 3 · 🟠 18 · 📝 8 · ❌ 25 on 12-27; ✅ 23 · 🟡 0 · 🟠 18 · 📝 8 · ❌ 28 on 12-16; 🔄 before that ✅ 17 · 🟡 0 · 🟠 16 · 📝 8 · ❌ 36)

**⚫ Re-check of 2026-12-28.** Every item below was looked for in the code on `main` (820ac33ad7) and on the local branch `feat/body-bench`. A ⚫ note says what was found; for an item with no ⚫ note, nothing in the code or in the merges since 12-16 changes its mark. Not traced line by line: the Docker, gcloud and swift spawn fixes, O+V money and state, and the counted-work tests.
- **Moved:** K1 ✅ → 🟠 (four loaders outside the kernel still use the 20 GB constant). Changes (8) and (10) and Tier 0 ❌ → 🟡 (built in a local commit, untested). Organic acknowledgements ❌ → 🟠 (half, local).
- **Not on `main`, so nothing here counts it as merged:**
  - `feat/body-bench`, 13 commits: the measured-run harness, per-turn memory attribution, Wave 1 and 1.5 (loop freezes, a stop under 5 s), the microphone fix, no stock spoken lines, the lexicon leak fix.
  - the checklist pass of 12-27, three commits (b525beba1f, 733ecaab10, f8049ff465): committed, never tested, never pushed.
  - the two-tier attribution tracer: uncommitted, in its last mutant run.
  - #71326 (the one memory verdict): open, conflicting with `main`, last updated 12-17, waiting on the Windows check.
- **Nothing under `.github` runs the function-length check or a footprint bar.** Both are local only.

**Nine root causes**
- 🟠 🔄 RC1 leases: nothing runs without a reader. Sight's streams merged (#71285); the event bus, intake and pools are on leases since Fix 2 merged (🟤 #71309, 12-12); the speaker model, the embedders and the hands helpers are not leased yet ⚫ confirmed: `trinity_event_bus`, the intake service and O+V's pools hold leases through `core/shared_resources.py`. The speaker model is still touched every 20 s (`voice_unlock/model_pinning.py`).
- ❌ RC2 facts cross, bytes stay ⚫ one fact crosses today: what changed, without a pixel (`ShmFrameReader.changes_since`, counted under A2). Recognition and encode from the ring, and the audio copies, are untouched.
- 🟠 RC3 three planes; the loop only decides ⚫ `tests/governance/test_event_loop_purity.py` does not cover the kernel yet. Wave 1 and 1.5 (loop freezes) are local, on `feat/body-bench`. ⚪ Wave 1 and 1.5 loop-freeze fixes are now on main (#71404), but the purity test still does not cover the kernel, and image encodes remain on the loop.
- 🟠 RC4 declared budgets, enforced twice ⚫ what exists: heavy loads declare a measured cost (`memory_sovereign.loads.measured_mb`, read by `core/load_costs.py`). Nothing holds a component to a budget at runtime, and no test does at merge.
- 📝 RC5 small stoppable services
- 🟠 RC6 one owner each, with a one-loader test 🟤 the four-judges half is built in #71326 (🟡 open); no "exactly one loader" test exists yet for the embedder, speaker model, capture or desktop watcher.
- ❌ RC7 QoS classes per component (the native thread-class call now exists in #71275, but no component uses it yet) ⚫ confirmed: no component declares a class in policy.
- 🟠 RC8 events first, timers that stretch ⚫ `adaptive_poll` has 31 callers and K3's polling walk is gone; the 20 s model touch remains. ⚪ 24 non-test modules import adaptive_poll at 38 import sites (AST count, module itself excluded); the 20 s speaker-model touch remains.
- ✅ RC9 the collector walks the heap

**Kernel defects**
- 🟠 K1 one boot memory rule (#71249) ⚫ the kernel and prewarm obey it (pinned by `tests/core/test_one_boot_memory_rule.py`). Four loaders outside the kernel still decide by `20 * 1024 ** 3`: `core/gcp_hybrid_prime_router.py`, `intelligence/unified_model_serving.py`, `voice/speaker_verification_service.py`, `voice_unlock/ml_engine_registry.py`. ⚪ the 20 GB constant is gone and both boot loaders ask `may_load`; `voice_unlock/ml_engine_registry.py` still judges memory by its own thresholds.
- ✅ K2 the idle gate reads facts (#71244)
- ✅ K3 hot reload only on request (#71247)
- 📝 K4 backend app out of the kernel
- 🟠 K5 step 1: load on first use (still during boot) 🟤 most of the named targets were deleted, not converted (neural mesh runtime #71360, GCP and cloud managers #71369/#71389/#71392, Reactor paths #71384, UAE #71357). Still built at boot with no lease: AGI OS, the visual pipeline, `MetaCognitiveEngine`, the in-kernel governed loop and intake, `OuroborosDaemon`.
- 📝 K5 step 2: move it out
- ✅ K6 recurring failures visible (#71245)
- 🟠 K7 one CPU reading (kernel done; 🟤 78 calls in 57 files remain elsewhere, down from 84 in 62) ⚫ the kernel is not fully clean: five sites hand `psutil.cpu_percent` to `asyncio.to_thread` with their own interval, and the guard counts calls, so it does not see them. Four more callers are moved in a local commit (b525beba1f, untested): 74 calls in 53 files. ⚪ The kernel has 0 references now; elsewhere in backend 75 references in 53 files remain (71 direct calls plus 4 handed on uncalled), by an AST count of psutil.cpu_percent that matches the baseline.
- 🟠 K8 hygiene (3 of 4) ⚫ the three small ones are merged and tested (`tests/core/test_kernel_hygiene.py`); the fourth is the line below.
- ❌ K8 remove the ~29,000 default-off lines ⚫ measured: zones 4.9–4.20 are still lines 24,041–51,495 of `unified_supervisor.py`, about 27,450 lines. The kernel went from 98,618 to 90,398 lines, but what left was GCP, the providers and the mesh, not these zones. ⚪ Zones 4.9-4.20 run from line 24,029 to the Zone 5 header at 52,049, 28,020 lines header to header (self-test included), the same span as on 820ac33ad7; the kernel is 90,511 lines.

**Five-senses changes**
- ✅ 🔄 (1) release the main-display stream (#71285: a lease, 30 s linger)
- ✅ 🔄 (2) stop per-frame copies (#71285: copied only when the frame changed; the unread queue is gone)
- ❌ (3) ECAPA to Core ML inside audiod ⚫ confirmed: no speaker-model code in Swift or native. The Wave 2 spec was drafted on 12-27; no code.
- 🟠 🔄 (4) JPEG encode off the loop (#71285: `GhostEyes.look` and the local vision client) ⚫ `ocr_processor`'s encode is moved in a local commit (b525beba1f, untested). ⚪ ocr_processor's encode is now on main off the loop (#71409), but claude_vision_analyzer_main still encodes JPEG inside two coroutines (lines 2981 and 5354).
- ❌ (5) OCR natively from the ring ⚫ confirmed: text recognition is only in the Swift bridge and the pyobjc paths, not in the capture extension.
- ✅ 🔄 🟣 (6) capture rate from policy: #71285 set 15 fps; 🟣 #71353 replaced it with one envelope (the display's refresh up to 60 fps, 30 only under sustained motion on battery, Low Power Mode or heat; unchanged frames skipped, so a still screen costs next to nothing)
- ✅ 🔄 (7) log subscriber failures (#71285: said once, then debug)
- ✅ (8) fail loudly without the Rust DSP ⚫ built in a local commit (f8049ff465: `core/native_presence.py`, one warning at boot for each native part that is not built), untested, not pushed. On `main` a missing DSP core is still a debug or info line (`audio/dsp_core.py`). ⚪ Merged in #71411: the kernel warns once at boot for each native part that is not built, the DSP core included.
- ❌ (9) one Swift hands helper ⚫ confirmed: only `AppWatcher.swift` exists.
- ✅ (10) fix VisionCortex before enabling it ⚫ built in a local commit (f8049ff465), untested: on Windows its loop holds the owner's stream as a lease and starts no second pipeline; on macOS and Linux it opened none. Never run on Windows. ⚪ Merged in #71411: VisionCortex leases the owner's stream and starts no second pipeline; it has not been verified live on Windows.

**Measurement and the 12-06 orders**
- 🟠 baseline and capture list ⚫ the measured-run harness and its runs (baseline, 40-minute soak, attribution) exist locally on `feat/body-bench`; not on `main`. ⚪ The measured-run harness and attribution are now on main (#71404) and armed by the kernel; no newer baseline results or completed capture list are in the repo.
- ✅ memory recorder
- ✅ GC timing
- ✅ per-thread CPU (#71268)
- ✅ atomic JSON and a floor on learned costs
- ✅ Docker, gcloud and swift spawn fixes
- ✅ one `GcGovernor` (#71263)
- ✅ O+V money and state (veto before paying, `samefile`)
- ✅ 🆕 cheap lane for light goals (#71273, Step 3A)
- ✅ 🆕 Oracle re-index budget (#71274, Step 3B)
- 🟠 organic acknowledgements and a Tier-0 reflex path ⚫ half, local only: the stock lines are gone and the model writes its own (c0d385f194, not heard live yet). The Tier-0 reflex path is not built. ⚪ Stock lines are off in the voice loop and the model writes its own (on main via #71404), but the web command path still says 'On it.' after 2.5 s, and there is no Tier-0 reflex path.
- 🟠 embedder out of boot 🟤 possibly done: UAE is gone (#71357) and the kernel names no embedder. One capture at boot-complete would settle it. ⚫ `shared_embedder` loads one copy per process on first use (`tests/core/test_one_embedder_on_first_use.py`). That is not the shared service on a socket, which is its own line below. ⚪ The kernel names no embedder and the graph loads on first use, but the voice loop warms the spatial router's embedder, so it still loads at start-up.

**Phase A**
- ✅ 🔄 A1 lease primitive (`backend/core/leases.py`, #71285)
- ✅ 🔄 A2 no per-frame copies; capture rate in policy (#71285)
- 🟠 A3 the loop only decides ⚫ see RC3: the purity test does not cover the kernel yet.
- ❌ A4 budgets and QoS in policy ⚫ confirmed: `memory_sovereign` in policy holds `loads` and `observer` only.
- 🟠 A5 one owner each
- 🟠 A6 events, stretching timers, the collector
- 📝 A7 O+V standby at safe points ⚫ spec approved 12-26, no code. The fix that goes first (a resume must never touch the checkout) is written and untested. ⚪ The resume-safety fix that had to go first merged (#71413), but standby itself has no code; the checklist records its spec as approved, and that spec is not in the repo.

**Phases B and C**
- ❌ B1 Swift governor daemon ⚫ confirmed: nothing in the Swift tree.
- ❌ B2 speaker check in Core ML
- ❌ B3 OCR and JPEG from the frame ring
- ❌ B4 one Swift hands helper
- ❌ C prediction and learning

**Tiers and governor**
- ✅ Tier 0 declared in `protected_zones.yaml` ⚫ built in a local commit (f8049ff465: a `tier0` zone with its components), untested, not pushed. How wide the active turn, `ov` control and the watchdog should be is yours to decide before it merges. ⚪ The tier0 zone is on main (#71411) and its paths are enforced by the zone gate; its component list has no reader until the ladder is built.
- ❌ Tier 1 shed ⚫ confirmed: no `madvise` call anywhere.
- 🟠 Tier 2 pause on the governor's word ⚫ what exists: `core/ov_sibling.py` stops O+V at the authority's pressure and brings it back below `resume_below`, without yo-yo. There is no governor to give the word.
- ❌ Tier 3 true 0 MB standby
- ❌ `memory_sovereign.ladder` in policy ⚫ confirmed: no ladder; the section holds `loads` and `observer`.
- 🟡 one truth file, `sovereign_state.json` 🟤 built in #71326 (open, conflicting with main; waits on the Windows check). ⚫ still open and conflicting on 12-28.
- ❌ one shared embedder service ⚫ confirmed: no socket service and no `embedder_idle_unload_s`.
- 🟡 hysteresis and minimum dwell for tiers 🟤 built in #71326 (open, conflicting with main; waits on the Windows check).
- 🟠 your apps: observe and suggest, never touch 🟤 "never touch" is enforced (#71386); "suggest" is not built.
- 🟡 rate-of-change trigger 🟤 built in #71326 (open, conflicting with main; waits on the Windows check).
- ❌ standby, wake forecast, owner goal during standby
- ❌ kernel footprint budget ⚫ confirmed: none in policy.

**Decisions, languages, standards**
- 📝 Decision 1: governor stops non-Tier-0 children
- 📝 Decision 2: four heavy domains become siblings
- 📝 governor forecasts from rates of change
- ✅ 🆕 C/C++ for portable hot paths (now recorded in `native/README.md` and the distribution spec §4.4)
- ✅ 🆕 C++ guardrails: `-Werror`, clang-tidy, sanitizers, fuzzing, pre-push gate, `native_cpp` zone (#71275). Only the `native_cpp` trust category is left, and it waits for TrustLedgerCore.
- 📝 Swift for the macOS boundary
- ❌ per-component budgets asserted at merge ⚫ confirmed: none.
- ❌ merge bars and targets ⚫ `footprint_watch.py` lives in `~/.jarvis/tools`, outside the repo, and nothing under `.github` runs a bar.
- 🟠 30-line rule (Python only, local hooks only; clang-tidy now applies the same limit to C++) ⚫ confirmed: the ratchet runs in `scripts/hooks/pre-commit.project`; nothing under `.github` runs it.
- 🟠 counted-work tests, mutants, strict comparison (🔄 test sessions start in half the time, #71281; comparison sizing, #71284; reusing main's results across merges, #71289)
- ✅ 12-03 order: receipt, North Star doc, fixes
- 🟡 per-OS observer backends ⚫ only `darwin.py` is on `main`; Linux and Windows are in #71326. ⚪ Main has only darwin; Linux and Windows backends are built on open PR #71326.

### 💡 Proposed: what the doc doesn't cover yet (9)
The doc already covers swap, the compressor, true footprint, memory held by system processes, and recording thermal state. These are the gaps.

- 💡 **Sleep, wake and display off.** Capture streams are released when the lid closes or the display sleeps, and rebuilt on wake, with a wake forecast so the first frame isn't late.
- 💡 **Leak watch per component.** Each component's footprint slope over time is tracked; a sustained climb files a finding with a heap snapshot attached. It comes from the same derivatives the governor already reads, so nothing is computed twice. ⚫ a first form exists locally for the kernel: per-turn attribution (8b8aefa239) and the two-tier tracer (uncommitted). It found one leak, since fixed locally (the lexicon cache: 24.5 → 0.7 MB a turn, 4fe41c14e3).
- 💡 **GPU and Neural Engine share.** Unified-memory GPU and ANE use is counted per component (Core ML, Metal and capture), so the governor isn't blind to the memory it can't see in RSS.
- 💡 **Thermal and battery as inputs, not just records.** Under thermal pressure or on battery, the ladder lowers capture fps and pauses background work first.
  - 🟣 seed: #71353's cadence governor drops capture to 30 fps under sustained motion on battery, Low Power Mode or serious heat (below 30 only under critical heat or memory pressure, said through K6). Pausing background work first is not built.
- 💡 **Warm workers instead of spawning per check.** (🔄 measured 12-10 for test runs: a fork-from-warm worker saves about 0.5 s per file, about 6 minutes per full comparison. It is built and kept off.) Each `python -m` check costs a full interpreter start. Long-lived workers serve checks over the existing sibling protocol.
- 💡 **Shared-memory rings between processes.** The SPSC queue from #71275 extended across processes (`shm_open` and IOSurface), so frames and audio cross without a copy. That's rule 3's zero-copy ring, and RC2's "bytes stay".
- 💡 **The `native_cpp` trust category.** Once TrustLedgerCore exists: O+V earns `act` on C++ only through a run of clean landings, and loses it instantly on any sanitizer finding or crash.
- 💡 **Fuzzing that grows.** The fuzz corpus is kept between runs, coverage is tracked, and the sanitizer presets also run on the Linux and Windows hosts, not only this Mac.
- 💡 **Capture 4.** A live measurement after the GC changes, so the next round of work is ranked by data rather than by the 12-03 numbers. ⚫ taken locally on 12-27 and 12-28 (baseline, 40-minute soak, attribution run); the harness is not on `main`.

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

✅ 12 · 🟡 0 · 🟠 8 · 📝 4 · ❌ 3 (⚪ every line re-checked against the code on 12-29; was ✅ 13 · 🟡 0 · 🟠 2 · 📝 9 · ❌ 3 before; 🟤 was ✅ 9 · ❌ 7 on 12-16: G1, G2, G3 and G7 merged)

**On main today (the egress audit, §1)**
- ✅ the screen gate: policy profiles, fail-closed, closed reasons, TOCTOU check (`frame_gate.evaluate_frame_egress`)
- ✅ the native filter gate: frames kept only after a confirmed filter change (`capture_filter_gate.h`, `filter_epoch`)
- ✅ stop looking: every capture primitive through one gate, with a coverage test (#71339)
- ✅ the data-terms gate holds continuous cloud sight shut (`sight.continuous_egress_terms_verified: false`)
- 🟠 DoubleWord calls ask for zero data retention ⚪ The header is wired at the provider's request sites but only when JARVIS_DW_ZDR_ENABLED is set, whose default is false and which nothing in the repo turns on; the header name is also still marked as awaiting DoubleWord's confirmation (a private .env was not read).
- ✅ the one paid seam: lane switches, secrets scrubbed from the words, price, spend cap (`voice_brain_lane.paid_call`)
- ✅ exact region masking of fields JARVIS typed a secret into (`capture_mask`)
- ✅ every paid call held and settled per job in the spend ledger
- ✅ approval of risky steps through one live provider, never automatic (`agentic_safety_gate.confirm`)
- 🟠 the narrator core (`backend/vision/understand/`) exists; 🟤 its ask path, lanes and hedge are live since #71358 (`vision_brain.ask`), while the continuous stage is still built only by the benchmark
- 🟠 screen text is marked untrusted only in the prompt, not in code

**Gaps before the narrator goes live (§1)**
- ✅ G1 `sight_understand` is mis-nested in the policy (outside `callers:`): strict today only by the default 🟤 fixed (#71355): named under `callers` as strict. The test only checks "strict", which the default also gives; a stronger test is in flight.
- ✅ G2 the paid seam checks words, not pictures: it should refuse an image without the screen gate's verdict, with a coverage test 🟤 fixed (#71356): `backend/core/image_egress.py`, enforced in the voice lane and held by `tests/core/test_image_egress_ratchet.py`.
- ✅ G3 which pictures left: crop structure added to the spend ledger's record (never pixels or text) 🟤 fixed (#71356): spend ledger schema 5, `image_sends`.
- ❌ G4 region masking beyond secret fields: password fields, sensitive windows, banners (extend `capture_mask`)
- ❌ G5 Anthropic data terms verified (your action), then the flag set
- ❌ G6 provenance in code: a screen-derived recipient or goal is not marked anywhere
- ✅ G7 "watching" and "sending" indicators 🟤 fixed (#71356): `sight_indicator.py`, shown in the HUD and the cockpit's truth header.

**The pipeline (§2)**
- 📝 Tier 0: a model-free reflex from the Accessibility tree, completion confirmed by the event layer
- 🟠 Tier 1: the local event layer, with cycle suppression for carets, spinners and ads ⚪ The live pipeline already reports changed regions and drops noise and a blinking caret (code older than the note); there is no SightEvent, text/Accessibility diff, or general cycle suppression for spinners and ads.
- 📝 Tier 2: the existing narrator wired to live events, streaming actions, a J-Prime lane later
- 📝 Tier 3: the thinker, on policy triggers only

**Security locks (§3)**
- 🟠 3.1 region masking and the TOCTOU drop ⚪ TOCTOU drops exist (filter epoch in the stream, generation check on JARVIS's own display); the general region masking and the binding to a window Z-order snapshot do not.
- 🟠 3.2 one taint lattice; tainted or risky steps need approval of the exact action ⚪ Risky steps need explicit approval, and a combined consent receipt is bound to a step's exact content; there is no taint lattice, so an untrusted origin never forces approval.
- 📝 3.3 split privilege (`jarvis-sightd` for Screen Recording, a clicker for Accessibility); the macOS 27.3 probe

**Acceptance (§4)**
- 🟠 benchmark measures: click latency, spend per scene, wake-ups, miss rate ⚪ The operator-run benchmark records cost per look by scene and steps never noticed or understood; click latency, hourly spend against budget and narrator wake-ups are not measured.
- 🟠 negative security tests: TOCTOU, overlap, prompt injection, stop looking, coverage ⚪ Coverage, stop-looking and changed-security-state tests exist; the overlap-masking and prompt-injection tests do not, and the TOCTOU test is not the sliding-sheet case.

**Open for you (not counted):** D1 click-latency target · D2 narrator waits for `jarvis-sightd` · D3 cycle defaults · D4 the Mind's caller to strict · D5 masked versus refused apps

---

## 🧭 North Star autonomy and cockpit (2026-12-03): 54 items (+ 💡 9 proposed)

✅ 21 · 🟡 1 · 🟠 17 · 📝 5 · ❌ 10 (⚪ every line re-checked against the code on 12-29; was ✅ 19 · 🟡 1 · 🟠 12 · 📝 8 · ❌ 14 before; 🟤 was ✅ 18 · 🟡 2 on 12-16; 🔷 was ✅ 12 · 🟡 8 · 🟠 12 · 📝 8 · ❌ 14 on 12-10, and ✅ 12 · 🟡 8 · 🟠 11 · 📝 9 · ❌ 14 before that)

**Fix series and baseline**
- ✅ F1 hermetic test guard (#71240)
- ✅ F2 reservation by prediction (#71237)
- ✅ F3 owner immunity, lanes, dormancy seam (#71239)
- ✅ F4 redaction freeze and O+V starvation (#71236)
- ✅ F5 one active-model catalog (#71238)
- ✅ baseline memory capture
- 🟠 Memory Sovereign Phase A (🔄 A1 and A2 merged in #71285)

**Money**
- 🟠 allowance envelopes in Aegis (per day, hour, op, month) ⚪ Aegis enforces an hourly burn cap (from the environment, $2.00 default), a session cap and route caps; daily and per-task caps live outside Aegis, and there is no monthly envelope or policy allowance table.
- 🟠 owner's reserve ⚪ The autonomous pool must leave $2.00 of each provider's daily cap for live work, enforced in the spend ledger; it is per provider and not an Aegis envelope.
- ❌ fold `spend_pools` into the envelopes
- ❌ `/budget` shows the envelopes and proposes changes
- 🟠 remove the session budget as a separate judge
- 🟠 Opus and Fable need owner-direct or a roadmap grant (gated per job, not per who asked)
- 📝 signed roadmap with a key O+V can't read

**Safety and autonomy**
- ✅ protected zones (no Tier 0 list yet) ⚪ The tier0 zone is on main and enforced before planning and before commit and promotion with the other zones; the shed ladder that would read its component names is a separate, unbuilt item.
- ✅ zero-push air-gap
- ✅ autonomous `act` locked behind Item 6 (off by default only) ⚪ A declared act is now capped at propose in code because no owner scope can be verified; note that landing approvals themselves are stamps, not signed.
- 🟠 value-of-information allocator (first slice only)
- 🟠 one gate for money and memory together (two separate gates today)
- 🟠 expected cost to complete; stop after an identical failure ⚪ A lane stops after a third identical failure on any route, and expected cost to complete ranks two lanes for asked IMMEDIATE goals; it is not used on other routes, and escalating or asking afterwards is not built.
- ❌ split a goal that is too large
- 🟠 one `LaneDescriptor` for every endpoint ⚪ LaneDescriptor is on main and used by one ranking of DoubleWord against Claude; it has no capabilities field, J-Prime is not described, and other routing does not use it.

**Senses and trust**
- ✅ same-sense effect check (exists, but never runs while senses only observe) ⚪ Every sense pass runs the effect check, in observe mode too, but it has nothing to judge until a sense-born change lands.
- ❌ blast-radius attribution and bisect
- ❌ Bayesian `TrustLedgerCore`
- ❌ trust visible in the cockpit
- ✅ one dormancy seam at intake
- ✅ owner work first, with the express slot
- ❌ `OrganismCorrelationWindow` (one incident from many senses)
- ✅ a landing that breaks boot is undone (but not quarantined) ⚪ A failed boot, or an exit inside the 300 s hold, is rolled back and its batch set aside until /landings approve; bisecting the batch is line 313.

**Cockpit**
- ✅ 🔷 `CockpitViewModel` (#71299)
- 🟠 🔷 inline rendering in the normal buffer (#71299) ⚪ The append-only v2 renderer is on main but opt-in, and `ov` takes the alternate screen by default whatever the mode; the normal buffer needs JARVIS_BIPARTITE_FULLSCREEN=0.
- 🟠 the "After" cockpit (no Loop A/B tags or next-step chips)
- 🟠 live feed of both loops
- ❌ Loop A writes a finding when it hits its ceiling

**Senses roadmap**
- 🟠 event-driven senses (20 s settle, no 2 s target)
- ❌ `senses.mode: propose` (still `observe`)
- ❌ hearing back on

**Decisions**
- 🟠 🔄 Item 6a–6e: 6e, the plan gate fails closed, merged (#71283); plan-digest binding open (#71288); 🔶 6a-0, the owner-authority zone (signer, build, gates and pin protected), merged (#71310); 6a–6d design only 🟤 #71288 is merged with today's main in its worktree (two keep-both conflicts), not yet tested or committed. ⚪ 6e, the plan-digest binding (#71288, merged 12-29) and 6a-0 are on main; the signer, principal, signed approvals, intake check and dedup (6a-1 to 6d) have no code.
- 📝 roadmap scopes widen toward L5
- 🟠 §6.1 envelope values ($5 / $1.50 / $1 / $50–75) ⚪ $5.00 a day (per provider) and a $1.00 task hard cap ($0.75 for an O+V goal) are in policy; the hourly default is $2.00, not $1.50, and no monthly value exists.
- 📝 §6.2 ask only when nothing fits
- 🟠 §6.3 trust bars ⚪ The observe-to-propose bar (5 findings, 2 runs) is in policy and shown by /senses shadow but decides nothing; the propose-to-act bar has no code.
- ✅ §6.4 signed-off cockpit mockup (partial) 🟤 the mockup is signed off in the North Star report and nothing of it is unmerged; building it is the "After" cockpit line above.
- ✅ §6.5 dormant admits `OWNER_DIRECT` only
- 🟠 §6.6 owner's reserve of $2 ⚪ A $2.00 runway for live work is enforced per provider in the spend ledger, not as one reserve inside a $5.00 total; autonomous work is capped at $2.00 a day, not $3.00.

**After the doc**
- ✅ autonomy Stage 1 at `approval_required`
- ✅ 🔷 Stage 1 follow-up (#71297)
- 📝 Stages 2–4
- 📝 standing budget grant
- ✅ 🔷 cockpit wiring switch (#71299)
- ✅ 🔷 PR W waveform (#71302)
- 🟡 PR R web research 🟤 ported onto today's main in a new worktree (42 files), checked by reading only; not yet tested or committed. ⚪ Built in open PR #71428, not a draft and mergeable; not on main.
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

✅ 38 · 🟡 1 · 🟠 38 · 📝 14 · ❌ 17 · ❔ 0 (⚪ every line re-checked against the code on 12-29; was ✅ 33 · 🟡 1 · 🟠 22 · 📝 28 · ❌ 23 · ❔ 1 before; 🟤 was ✅ 30 · 🟠 25 on 12-16; 🆕 27 items from §18, added 12-09; 🔷 was ✅ 8 · 🟡 23 · 🟠 24 · 📝 28 · ❌ 24 · ❔ 1 on 12-10, and ✅ 4 · 🟡 22 · 🟠 22 · 📝 32 · ❌ 27 · ❔ 1 before that)

**Slices**
- ✅ Slice 1: event stream with shared IDs; the supervisor log writes from it
- ✅ 🔷 Slice 2: `CockpitViewModel`, pure `render()`, golden tests (#71299)
- ✅ 🔷 Option 1 seam: `cockpit.mode: legacy|shadow|v2` and `ov --cockpit=` (#71299)
- ✅ 🔷 Slice 3: op blocks, `Task(…)` blocks, tool calls, spinner, snake (#71300) ⚪ In v2 the live region is not drawn on the default full-screen `ov`, only in the split-plane fallback (`ov.py:3457`).
- 🟠 Slice 4: agent list and hint states are built; five-senses turn blocks are not (🆕 designed in §18.1 as slice 4b; 🔄 §18.1 build steps 1–2, turn names and turn events on the spine, merged in #71286; 🔷 the agent list and hint states merged in #71301) 🟤 4b part 1 merged (#71320); part 2, the turn block in the view model and the renderer, is not built. ⚪ the turn block (#71410) joins the agent list and hint states; the "JARVIS is answering" spinner line and O+V's reading under a turn are not built. ⚪ In v2 the live region is not drawn on the default full-screen `ov`, only in the split-plane fallback (`ov.py:3457`).
- 🟠 Slice 5: talk and steer, inline decisions, away summary, undo, budget states ⚪ /undo says op.undone on the spine, the away and budget hint states are drawn without a source, and a gate can be answered in line; talk and steer are not built.
- 🟠 Slice 6: attach `view` frame, then removing the old frames
- ❌ Slice 7: commands at L5

**🔷 Wave 2 landed 12-11 (notes; not counted)**
- 12-10: #71284 comparison sizing, #71283 plan gate fails closed, #71286 turn spine, #71285 sight leases, #71287 screen privacy, #71289 comparison base reuse, #71290 Order-2 manifest and fail-closed floor.
- 12-11: #71292 Fix 1 (invariant fact cache), then #71293 attachments.
- 12-11, on the operator's decision: the nine remaining branches were compared once, together, as one stacked tree against main (2,906 test files: 0 branch-only, 0 changed failures), then merged in order as #71294–#71302. Main is `228c008665`, and its tree is the one that was compared.
- 🔶 Since: Fix 2 (hermetic intake) merged as #71309. The comparison slot ledger's policy is #71311, open: it waits on your answer about `max_stale_merges`. PR R (web research) is a local branch (`feat/ov-governed-web-research`), not yet a PR.
- 🔶 No cockpit PR merged on 12-12, so the cockpit items below are as they were on 12-11.
- 🟤 Cockpit PRs merged since: #71320 (slice 4b part 1: one `sense.turn` per sense), #71327 (fixes 1, 2 and 4, one shift+tab binder, `session_risk_floor` removed), #71328, #71356 (the sight indicators) and #71399 (the spine counts lost events). The operator still sees the legacy cockpit: `cockpit.mode` is `shadow`.

**Layout and theme (§2–§3)**
- 🟠 🔷 §2 grid contract (columns, wrapping, one dim echo) (#71299) ⚪ Columns and wrapping hold, but echo() has no production caller: the live echo is a bright ❯ line from ov.py, not the grid's dim one.
- 🟠 🔷 §2.1 tool-call and shell formatting (#71300) ⚪ Call lines are drawn, but tool_block (output, errors) and diff_lines (the gutter) are called only by tests, and no exit code is ever published, so output, errors and diffs never show.
- ✅ 🔷 §3 ⏺ colour carries meaning; O+V spinner verbs; accent frame (#71300) ⚪ In v2 the live region is not drawn on the default full-screen `ov`, only in the split-plane fallback (`ov.py:3457`).
- ✅ 🔷 §3 snake: moves while working, amber ball when it needs you, still when idle (#71300) ⚪ In v2 the live region is not drawn on the default full-screen `ov`, only in the split-plane fallback (`ov.py:3457`).
- ❌ §3 O+V mark shown once, at first launch

**Op blocks (§4)**
- 🟠 each block opens with the sense that noticed and why it acted ⚪ An op a sense proposed now starts under that sense's name in its first block; why it acted is not said, Task and finished blocks name no sense, and senses.mode is observe so no sense proposes today.
- ✅ 🔷 several ops at once, one `Task(…)` block each (#71300) ⚪ In v2 the live region is not drawn on the default full-screen `ov`, only in the split-plane fallback (`ov.py:3457`).
- 🟠 self-undo journaled when a landing makes a sense worse
- ❌ every landing shows `/undo o-N`, every decision `/why o-N`
- ❌ every block states its autonomy level
- ❌ North Star tier A–D in the attach line and `/organism`
- 🟠 "while you were away" block on return
- ✅ 🔷 finished-op block: steps with durations, totals line, typed outcome (#71300)

**Hint line and agents (§5–§6)**
- ✅ 🔷 hint-line states, priority and truncation (#71301; only "needs you" has a live source so far) ⚪ In v2 the live region is not drawn on the default full-screen `ov`, only in the split-plane fallback (`ov.py:3457`).
- ✅ typing `/` opens the command list ⚪ The list opens under the input on the full-screen surface, and in the split-plane toolbar in legacy and v2 alike (#71409).
- ✅ shift+tab cycles autonomy (two different shift+tab bindings on main) 🟤 one binder on both surfaces sends `/trust cycle` (#71327). The dial is clamped toward stricter and does not wrap, while spec §5 shows a loop: the spec text needs reconciling.
- ✅ 🔷 agent list under the prompt (#71301) ⚪ In v2 the live region is not drawn on the default full-screen `ov`, only in the split-plane fallback (`ov.py:3457`).
- 🟠 arrow into the list, Enter for transcript, steer/pause/stop, Esc back ⚪ The legacy deck has a list (ctrl+x ctrl+l, arrows, Enter to focus an op's transcript, Esc back); the v2 tree has no cursor, pause_targets has no caller, and there is no steer, pause or stop inside an agent.

**Talk, steer, approve (§7)**
- ❌ talk: one classifier from capability contracts, streamed answers
- ❌ steer: talk naming an op; `esc` opens a steer prompt
- ❌ autonomy by talk ("be more careful"), echoed
- ✅ pasted text collapses to `[Pasted text #1 +N lines]`
- ❌ graded interruptions 1–4
- 🟠 approve in line: chips under the diff, Tab prefills, never a bare Enter ⚪ A gate shows numbered answers in line and a bare Enter picks nothing unless a prompt declares it; chips under the diff and Tab to prefill are not built.
- 📝 approval by voice, after Item 6's signed token

**Senses and events (§8–§10)**
- ✅ five-senses turn block (one `⎿` per sense); 🆕 design in §18.1 ⚪ A spoken turn is one block with a line per sense that spoke and one dim line for the quiet ones; the ctrl+o timeline is written but nothing sets `expanded`.
- 🟠 `/senses` full table
- ✅ the cockpit never shows or stores raw audio or pixels (no test found) ⚪ The model, the wire and the events can hold only text and numbers, and a test (#71411) now holds them to it.
- 🟠 senses, findings, incidents, ops, landings, undos and budget as typed events (op and backlog events, and 🔄 turn events since #71286; findings are not published yet) 🟤 the view model already folds `op.tool`, `op.diff`, `op.undone` and an op's outcome, commit and tokens, but nothing publishes them: they are not among the spine's kinds.
- ✅ the supervisor log writes the same events, searchable by ID
- 🟠 the backlog is one queue
- ❌ one supervisor line at attach; boot detail behind `/organism`
- 🟠 view-model fields (missing conversation, decisions, sense_turns, budget)
- 🟠 one `render()` for both the in-process REPL and `ov attach` (the REPL doesn't use v2 yet) 🟤 `ov attach` v2 draws its transcript and live region from the renderer; the in-process REPL draws only the transcript from it.
- ✅ 🔷 prompt_toolkit plus Rich, no full-screen app (#71299)

**The seven fixes (§11)**
- 🟠 fix 1: one mode, cycled with shift+tab 🟤 done in v2 and for the key (#71327); the legacy surface still shows other mode words until slice 6.
- ✅ 🔷 fix 2: one spend source (`SpendTally` merged in #71299; `s2_predictive_budget` and `soak_circuit_breaker` still read the open-only total) 🟤 #71327: the governor keeps settled spend, and `s2_predictive_budget` and `soak_circuit_breaker` read the growing total.
- ✅ 🔷 fix 3: op count never 0 while an op runs (#71299)
- ✅ fix 4: no false stale-binary warning (it still tells you to `pip install -e`) 🟤 #71327: compared with `samefile`, one line, no install advice.
- 🟠 fix 5: typed input echoed once ⚪ The attach client echoes once and no code found prints the old second `you:` echo; it is not the dim `> ` echo, the view model's echo() has no caller, and no live run confirms it.
- ✅ 🔷 fix 6: raw op id replaced by the totals line (#71300)
- 🟠 fix 7: grid, no boxes, width-aware hint line, relative paths 🟤 done in v2 with golden tests; the legacy surface goes with slice 6.

**Decisions, budget, features (§12–§15)**
- ✅ 🔷 golden tests at 60/80/120/200 columns (#71299)
- ✅ 🔷 decision 1: layout with two purple rules, snake on the top rule (#71299) ⚪ In v2 the live region is not drawn on the default full-screen `ov`, only in the split-plane fallback (`ov.py:3457`).
- 📝 decision 2: `esc` steers; pause at the next phase seam
- 📝 decision 3: rejection needs a policy category
- 📝 decision 4: spoken away summary, gated by presence and quiet hours
- 📝 standing budget grant (P0/P1, ≤ $20/month)
- 🟠 owner reserve; `/budget raise` by operator key only ⚪ An owner reserve is enforced (the autonomous pool must leave $2.00 and owner goals bill the live pool); /budget raise --for an op and an operator-key check do not exist, /budget only sets the session cap.
- 🟠 account credit: never buy, forecast from the ledger
- 🟠 🔷 grant, ceiling and credit hint states (drawn since #71301; no live budget source yet)
- ✅ 🔷 feature 1: the snake is the five senses (#71300) ⚪ In v2 the live region is not drawn on the default full-screen `ov`, only in the split-plane fallback (`ov.py:3457`).
- ❌ feature 2: announce, then act ("starts in 10s · esc to hold")
- 🟠 feature 3: tab title shows state; one notification when it needs you
- ❌ feature 4: daily brief at the first attach of the day
- ✅ feature 5: `/replay <id>` ⚪ /replay <id> lists every kept event of an op or a spoken turn (o-, v-, f-, i-), and ops now carry tools, diffs and undos; its help text does not mention v-N.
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
- ✅ 🔷 Lock 3: snake driven by semantic state; timers off when idle (#71300) ⚪ In v2 the live region is not drawn on the default full-screen `ov`, only in the split-plane fallback (`ov.py:3457`).
- 🟠 Lock 4: one event spine that every reader reads
- ✅ Lock 5: the live region is capped and reflows on resize (🔷 the cap merged in #71300) ⚪ The share of rows is policy (#71409), and rows and width are read at every redraw, so a resize reflows it. On the default full-screen `ov attach` surface the live region is not drawn even in v2 (only in the split-plane fallback). ⚪ In v2 the live region is not drawn on the default full-screen `ov`, only in the split-plane fallback (`ov.py:3457`).
- 📝 Lock 6: prompt-injection isolation for the router

**Related**
- 📝 Slice 6 flips the default to v2 and deletes the old frames
- ✅ 🔷 PR W waveform (#71302)
- ✅ autonomy Stage 1 (#71272)
- ✅ 🔷 Stage 1 follow-up (#71297)
- 🟡 PR R governed web research

### 🆕 §18: turn blocks, the improvement loop, L4/L5 (27, added 12-09)
**Why the turn blocks aren't built (§18.1, found in the code)**
- 🟠 🔄 no sense or turn event reaches the cockpit. Turn events now do (#71286); sense findings (step 3) still don't 🟤 `sense.turn` events are on the spine since #71320 and light the snake; no block is drawn for them yet.
- ✅ 🔷 the snake's five segments never light (Slice 3 bug): every event's `who` is `JARVIS` or `O+V`, never a sense. Fixed in #71300: a segment lights for an event whose speaker is that sense
- ✅ 🔄 one turn has three IDs; the hands and Sight ledgers have none. Fixed in #71286: one `v-N` name per turn, stamped by the hands, observation and hearing ledgers
- ✅ 🔷 the senses are listed twice: `cockpit.senses` beside `senses.declared`. Fixed in #71300: the cockpit's copy is deleted, a second list is refused, and a guard test fails if a cockpit module spells a sense name
- ✅ 🔄 "usually" was learned only inside `body_sense`. Fixed in #71286: one learned baseline (`sense_baseline.py`), used by body and hands

**Turn-block design (§18.1, slice 4b)**
- ✅ 🔄 turn IDs on the spine; ledger writers stamp the ambient turn from the contextvar (#71286; named `v-N` because `t-N` was already taken by `/expand` and `/cancel`)
- ✅ 🔄 kernel publishes `turn.opened/milestone/look/act/settled`, structure only (#71286)
- ✅ `Sense.turn_line()`: each sense writes its own line; snake segments from `sense_registry`, `cockpit.senses` deleted ⚪ Each sense's line is published per settled turn and drawn, segments come from sense_registry and cockpit.senses is gone; it was built as policy-declared lines in sense_turns, not a Sense.turn_line() method, and Promise has no line.
- 🟠 🔄 one learned-baseline service per (sense, stage, context); "usually" only when surprising. The service exists and two senses use it (#71286); context keys and "only when surprising" are not built 🟤 context keys and "usually only when surprising" merged in #71320; the baseline covers a sense's whole span, not each stage, and nothing draws it until 4b part 2.
- 🟠 `SenseSensor` publishes `finding.opened` with its turn IDs; each sense publishes under its own name; reading block joins t → f → o ⚪ Each sense publishes its turn line under its own name with the v-N; SenseSensor only logs findings and writes the sense_shadow record, so there is no finding.opened and no t to f to o reading block.
- 🟠 adaptive commit: a block leaves the live region once its senses settle or their learned p95 passes ⚪ A turn block leaves the live region when all its sense lines are in, or after a fixed 5 s wait; the learned p95 settle time is not built.
- 🟠 ctrl+o stage timeline per sense (the only view with clock times) ⚪ The per-sense stage timeline and its live data exist, but no production code ever sets vm.expanded, so ctrl+o cannot show it; only tests do.
- ✅ edge cases: interrupted turn, unverified speaker, attach mid-turn with lost count, turns among ops, kernel restart → `unfinished` ⚪ All five cases are handled in the live fold (default mode shadow); limits: a turn cut by a kernel restart closes as unfinished only when the next run's turn opens, not after a learned length, and turns before the daemon's cockpit started are not replayed.
- 🟠 🔄 privacy: words never on the spine or supervisor log (✅ #71286, tested); only the owner's cockpit reads them, when `words_kept` (not built) 🟤 the second half looks retired by the 12-12 decision that the quote line is derived and never the words: your confirmation needed.

**The improvement loop (§18.2)**
- 🟠 one chain, one block per step: finding → announce → plan → code → test → shadow → land at restart → prove → keep or undo ⚪ The engine chain from finding to proposal, commit, held landing, proof and revert exists, but senses.mode is observe so nothing enters it, and the cockpit has no finding, announce, shadow, prove or keep block.
- 🟠 the `Task(…)` block shows reads, ctrl+o thinking, diffs, tests and the shadow replay ⚪ Task blocks show live tool calls and diff summaries (default mode shadow); nothing supplies thinking or the ctrl+o state, tests show only as tool calls, and no shadow replay is shown (only an offline hearing-threshold replay report exists).
- 🟠 the result is measured on the finding's own ledger (before → after), held for restart ⚪ The baseline before and the failures after are counted on the finding's own ledger and landings are held for restart; no before-to-after result is measured in shadow or shown as a block, and no sense may propose while the mode is observe.
- 🟠 proof after the restart from real turns; trust per sense and kind of change; the finding closes ⚪ Proof after the restart from real sense records runs in every sense pass; there is no earned trust per sense and kind (sense_shadow only reports pre-proposal standing) and no finding.closed.
- 🟠 every landing is checked against all the senses; a regression in any sense undoes it with the reason ⚪ A sense-born landing that did not help has a revert prepared and held with its reason, but it is judged only by the sense it came from, never against all the senses.
- 📝 agent rows show a protected-zone change as `needs you · consent`
- 📝 spinner and hint line while measuring in shadow

**L4 and L5 (§18.3)**
- 📝 L5 = a roadmap signed each quarter; O+V picks its own goals inside it ⚪ only older, default-off roadmap code exists (`roadmap_reader.py`, `layer4_roadmap_authority.py`); nothing is quarterly or signed with the owner's key.
- 📝 levels per sense (Sight at L5 while Hearing is at L4); hint line `L5 · Sight, Body · L4 · Hearing, Hands`
- 🟠 shift+tab steps down freely; stepping up needs the operator's signature (the recursion bound) ⚪ Shift+tab steps only toward stricter and does not wrap; a looser rung is set by name with /trust and no signature.
- 🟠 human at every level: protected zones, its own ceiling, the kill switch, its own authority ⚪ Protected zones (its own authority and the policy file included), daily spend caps and /stop are enforced on main; the levels do not exist, and neither does the standing-grant monthly ceiling.
- 📝 L5 daily brief: per-sense lines, roadmap progress, `/roadmap`
- 🟠 path: 4b → Item 6 → quarantine + persistent trust → signed domains (L4) → roadmap (L5) ⚪ 4b's turn block and the landing quarantine (#71422) are on main and Item 6 has only decisions and a pinned-signer reader; persistent trust, signed domains and the quarterly roadmap are not built.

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
| 1 | Checkpoints, `/rewind` | 🟠 🟤 `/rewind` and an Esc-Esc menu exist and end in `/undo N` (files only); `checkpoint_rewind.py` is built but nothing calls it; no conversation rewind | Every landing is checkpointed. O+V rewinds itself when the same-sense check says a landing made things worse. A rewind that a later landing depends on is refused, and that landing is named | rewinding anything already published or written by a person |
| 2 | Plan mode | 🟠 🟤 the policy plan gate (on for complex ops), `/plan` approval, `/show_plan`; the `plan_mode.py` dry run is built but never called | O+V puts itself in plan mode when the value-of-information allocator says uncertainty is high or the blast radius is large | plans that touch a critical class (L4 boundary below) |
| 3 | Auto-compaction, `/compact` | ✅ Gap #8 and `/compact` | A context meter in the cockpit. Compaction can never drop evidence an approval relies on | — |
| 4 | Todo list | ❌ (plan.1 already holds the ordered changes) | The task list is derived from plan.1 and ticked by landing events | — |
| 5 | `@` mentions | ✅ `@filepath` · ❌ `@o-N`, `@f-N`, `@sight` | One reference resolver for files, ops, findings and senses | — |
| 6 | `!` shell mode | ✅ 🟤 exists and on in `ov attach`: a client-side subprocess with a 30 s limit, not yet through Venom's sandbox | Goes through Venom's `bash` sandbox and the protected zones | commands in a critical class |
| 7 | Queue or interrupt while working | ✅ `/btw`, esc cancels · ❌ steer | Talk that names an op becomes a steer; anything else queues visibly | — |
| 8 | ctrl+r history | ✅ FileHistory | Extend to `/search` over the event spine | — |
| 9 | `/resume`, continue, fork | 🟠 🟤 `/session` is the foreground conversation (resumable while the daemon lives), `/resume` replays orphaned ops, `session_continuity` is behind a flag; the session browser's verb is not routed; no fork | The organism never stops, so a session is just a view of it. A fork runs a what-if in a worktree | — |
| 10 | `/export` | ❌ | Redacted markdown generated from the event spine | — |
| 11 | Hooks | 🟠 lifecycle hooks on phase boundaries (on); Venom tool hooks (off by default) | Hooks only watch or veto, never approve. After repeated rejections of the same kind, O+V proposes a hook | adding or changing a hook (it is a guard on O+V itself) |
| 12 | Skills | ✅ skill registry and the Venom bridge | O+V drafts a skill from patterns that worked repeatedly | adopting a new skill (Order-2) |
| 13 | Plugins | 🟠 🟤 `backend/core/ouroboros/plugins/` with `/plugins` (off by default, unsigned); `plugin_manifest.py` is imported by nothing | Signed manifests only | installing a plugin |
| 14 | Custom commands | 🟠 auto-discovered `*_repl.py` (code only, no markdown commands) | Markdown commands in the same palette | — |
| 15 | Permission modes, `/permissions` | ✅ risk tiers and Sentinel · 🟠 `inline_permission` (off), `tool_permissions` (off), `permission_classifier` (🟤 built, never consulted) | Remembered permissions mean fewer questions but never widen into a critical class. The mode is the autonomy stage | widening any permission |
| 16 | `/model`, effort | ✅ `/model`, route-based | Chosen by the budget envelope and value of information; refused outside the envelope | going above the envelope |
| 17 | Subagents, `/agents` | ✅ EXPLORE/REVIEW/PLAN/GENERAL and L3 worktrees (the fan-out layer, not a level) | An agent list in the cockpit with steer, pause and stop | — |
| 18 | MCP | ✅ sterile sandbox, telemetry guard | Taint follows MCP output into plans | ops that read untrusted telemetry (already enforced) |
| 19 | Web fetch and search | ✅ tools · 🟡 PR R governed research | Structured research first; each hop is checked for SSRF | — |
| 20 | Memory (CLAUDE.md, `/memory`) | ✅ 🟤 `UserPreferenceMemory`, extraction after rejections, and `/memory list|add|rm|show|search`, `/remember`, `/forget` | O+V shows each memory it writes; you can edit it or say "forget this" | memories that change the rules O+V follows |
| 21 | Status line | ✅ 🟤 live status line; `JARVIS_STATUSLINE_CMD` adds an operator segment (legacy line only), and the v2 hint order is in policy | Fields come from the view model, set in policy | — |
| 22 | Output styles | ✅ 🟤 `/narrate` with four levels (the v2 renderer does not honour it yet) | Detail adapts to what you expand | — |
| 23 | Vim mode, keybindings file, multiline input | ✅ 🟤 all three exist and are on: `JARVIS_EDITOR_MODE=vim`, `.jarvis/keybindings.json` with hot reload and `/keys`, alt+enter | prompt_toolkit already supports them; needs a policy file | — |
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

### 🟤 Merged 12-16 to 12-23 outside the docs
- ✅ 🟤 **Boot:** #71359 the kernel reaches READY with Trinity off, and the cloud fallback goes through the paid-call seam; #71360 the neural mesh runtime removed (the agents and their core stay)
- ✅ 🟤 **Clean-out to Claude + DoubleWord only** (operator decision 12-18):
  - #71357 the UAE family retired;
  - #71361, #71362 the reach guard, baseline synchronizer and import audit that measure each deletion;
  - #71363 unreached Trinity strays (-16.9K lines) and #71364 40 unreached root scripts (-7.8K lines);
  - #71365 MindClient removed (multi-task commands run each part), #71367 one J-Prime client, #71371 `jarvis_prime_client` deleted, #71384 the old JARVIS-side Reactor paths;
  - #71385 Wave A (OpenAI, Gemini and LangChain code), #71387 Wave B part 1 (local-LLM and stray J-Prime/Ollama paths), #71393 Wave C-1 (reasoning chain, document writer, screen watcher);
  - #71388 Wave D-1 and #71391 Wave D-2: thin tools replace the hardcoded agents
- ✅ 🟤 **GCP removed:** #71366 Cloud SQL (the learning database is local SQLite only); #71369 the cloud ECAPA service, the GCP inference image and Whisper on GCP; #71383 the local memory check moved out of the GCP OOM bridge; #71389 the cloud startup modes and the GCP CLI; #71392 the invincible node, golden image, GCP promotion and Hollow Client
- ✅ 🟤 #71386 JARVIS stops only what it owns: every kill site is guarded
- ✅ 🟤 #71370 typed commands are answered through one seam that never acts
- ✅ 🟤 #71397 four DoubleWord callers moved to DeepSeek-V4.1-Flash-1017
- ✅ 🟤 #71399 the event spine counts every event a reader could not be given
- ✅ 🟤 #71390 unit/core temp folders no longer assume this Mac's sandbox path
- ✅ 🟤 the research paper: #71395 §117, #71396 §118–§120, #71398 problem sets, #71400 §121, #71401 exercise 121.3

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

**In flight (not counted; 🟤 brought to 12-27)**
- 🟡 #71288 an approval binds to one plan, and every wait is on the spine (open). 🟤 Main is merged into it in a worktree (two keep-both conflicts in the spine's kinds and publishers); not yet tested or committed
- 🟡 🔶 #71311 the comparison slot ledger's policy (open; waits on your `max_stale_merges` answer). The ledger code itself is reviewed (173 of 173 mutants killed) and not installed. 🟤 Since 12-14 GitHub is the gate and the Mac no longer runs whole comparisons, so the ledger may never be installed: closing #71311 as superseded is the other answer
- 🟡 🟤 #71326 Memory Sovereign's one truth file, dwell and rate-of-change (open; waits on your Windows check)
- 🟡 PR R, governed web research: 🟤 ported onto today's main in a worktree (42 files; the WebIntelligence sensor retired); not yet tested, committed or a PR
- 🟡 🟤 Written 12-27 in worktrees, not yet tested or committed (the Mac was held for the microphone fix and the body baseline):
  - cockpit v2: the `/` command list drawn under the input; the agent tree keeps its last row under the terminal's own prompt; the live region's share is policy (`cockpit.max_live_region_ratio`); "N in backlog" on the hint line and a `/backlog` verb; the terminal tab names the repo, the live ops and what needs you (feature 3; the notification is not built)
  - K7: four more callers on the one CPU reading (74 direct calls in 53 files, from 78 in 57)
  - K8: the kernel's pressure loop survives a failed pass; `ocr_processor` encodes JPEG off the event loop; the unreached capture chain in `lean_loop` deleted
  - the spine: `op.tool`, `op.diff` and `op.undone` published, and an op's end carries its outcome
  - senses: the `act` cap fails closed; a stronger G1 test; an append-only ledger cursor
  - the five-senses turn block (4b part 2): view model, renderer and tests
- ✅ 🟤 #71318 every input a native build needs is declared and fetchable: merged 12-12
- ✅ 🟤 the comparison tool's next version (follows child processes, carries unchanged branch results): installed 12-12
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

**⚪ State on 12-29, over the 285 lines in the docs:** ✅ 97 · 🟡 6 · 🟠 94 · 📝 32 · ❌ 56 · ❔ 0. ✅ means merged on `main`, not tried live: `cockpit.mode` is still `shadow` and `senses.mode` still `observe`.

| Doc | In the doc | 💡 Proposed | Total if all accepted |
|---|---|---|---|
| 🖥️ Cockpit | 108 | 31 (17 edge cases · 14 alien layer) + 🔁 32 Claude Code rows (🟤 ✅ 21 · 🟠 9 · ❌ 2 in O+V today) | 139 + table |
| 🧭 North Star | 54 | 9 | 63 |
| 🧠 Memory Sovereign | 77 | 9 | 86 |
| 👁️ Live-sight note | 27 | 0 | 27 |
| 📋 Product PRD | 19 | 0 | 19 |

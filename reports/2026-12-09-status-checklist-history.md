# JARVIS and O+V: status checklist, history

Moved out of `reports/2026-12-09-status-checklist-and-l4-additions.md` on 2027-01-01 so that file shows only the present. Nothing here is current: it records what was written, and when.

## Merged since 2026-12-29

- 01-01 #71468 fix(ov): background jobs reach the DoubleWord models assigned to them
- 01-01 #71466 Shared embedder: one client per process (not used yet)
- 01-01 #71467 fix(live): warnings of the 2026-12-31 run say what is wrong, or are not said
- 12-31 #71465 fix(startup): Google's cloud library is imported off the event loop
- 12-31 #71464 fix(gate): the security review runs, sees the change, and a failure is not a pass
- 12-31 #71463 feat(spend): finishing money for a job of the engine's own that is getting closer
- 12-31 #71462 feat(sight): hidden places, the parts of the screen that stay hidden
- 12-31 #71461 docs: make the instruction files match the code, and guard them with a test
- 12-31 #71460 feat(ouroboros): the engine starts and lands its own work, with a safety net for JARVIS's start
- 12-31 #71459 fix(audio): restart a raw microphone feed that falls behind, and stop saving its delay
- 12-31 #71458 Shared embedder, step 1: one process for text vectors (not used yet)
- 12-31 #71457 feat(sight): which button or field changed, read through Accessibility
- 12-31 #71456 feat(browser): one site, one task -- the words of a page the user named
- 12-31 #71455 fix(observer): every OS's memory reader says what compressed memory takes, or that it cannot
- 12-30 #71454 feat(sight): the sight helper says where the screen changed
- 12-30 #71453 fix(ouroboros): a waiting job keeps its new place, its file and its answer
- 12-30 #71452 feat(memory): keep what tasks remember in the one voice memory
- 12-30 #71451 fix(core): no blank name silences the root logger; process scans wait once; the shutdown record holds no credential
- 12-30 #71450 fix(ov): O+V is asked to stop alone, given its own teardown budget, and proven gone (F1, F3)
- 12-30 #71449 fix(locks): two locks that were taken twice no longer freeze
- 12-30 #71448 feat(sight): the sight helper, the sending rule and strict app control
- 12-30 #71447 fix(governance): O+V may not edit what applies the owner's budget answers
- 12-30 #71446 fix(governance): O+V may not edit any of the spending files
- 12-30 #71445 feat(ouroboros): ask the owner, or use a cheaper model, when a job cannot be paid for
- 12-30 #71444 fix(cpu): CPU readings outside sight never make the caller wait
- 12-30 #71326 feat(memory): one memory verdict, written on macOS, Linux and Windows, read by all four judges
- 12-29 #71443 feat(ouroboros): a job no lane can pay for waits until it can be paid for
- 12-29 #71433 fix(ports): only the process listening on a port is its owner, and is ever stopped for it
- 12-29 #71442 feat(spend): the owner's yes pays for one job, and a bad limits table pays for nothing
- 12-29 #71441 feat(cockpit): show the spending limits, and start the spending day at midnight Pacific
- 12-29 #71435 refactor(ouroboros): remove the in-kernel O+V engine and the add-ons only it started
- 12-29 #71440 feat(spend): one allowance over every provider: day, hour, month and operation
- 12-29 #71439 feat(senses): each recurring finding is on the event spine once, under its own f-N
- 12-29 #71438 fix(cockpit): the full-screen ov draws the view model's live region in v2
- 12-29 #71437 feat(cockpit): say what happened while no terminal was attached, and /away
- 12-29 #71436 test(ref-prefixes): do not parse files that cannot spell a prefix
- 12-29 #71434 fix(vision): load the sight modules that hold state under one name
- 12-29 #71428 feat(ouroboros): governed web research for O+V
- 12-29 #71432 feat(cockpit): /undo o-N takes back one piece of work, and a finished block offers it
- 12-29 #71431 fix(senses): a finding is one proposal however often it recurs
- 12-29 #71430 feat(sight): text read off the screen is sealed as seen, never as instructions
- 12-29 #71429 docs(checklist): every line re-checked against the code on 12-29

## Earlier notes on single items

The newest note is in the checklist; older ones are here.

### 📋 Product PRD
- **H1 a voice turn never affected; the voice path is Tier 0 (Tier 0 is not yet declared in `protected_zones.yaml`)**
  - 01-01: title brought up to date
- **S3 live sight only under the five controls (live-sight note)**
  - 12-29: The one checked and logged exit, the indicators and stop looking are on main and in use; masking covers only fields JARVIS typed secrets into, screen text is not marked in code, and jarvis-sightd does not exist.
- **K1 never take the cursor: cursor-free clicks measured for AppKit windows;**
  - 01-01: title brought up to date
- **B1 one memory authority in tiers (Phase A: A1, A2 merged; tiers and the ladder not built)**
  - 12-27: the one truth file and the four judges are built in #71326 (🟡 open, conflicting with main; waits on the Windows check).
- **B3 no steady-state loop freeze (K1–K3, K6 merged; 107 stalls in the third capture)**
  - 12-27: the last capture is still 12-06; no steady-state lag bound is in policy yet.
- **P1 said-versus-running mismatches reported (`promise_sense` declared; senses run in `observe` mode)**
  - 01-01: title brought up to date

### 🧠 Memory Sovereign
- **RC3 three planes; the loop only decides**
  - 12-28: `tests/governance/test_event_loop_purity.py` does not cover the kernel yet. Wave 1 and 1.5 (loop freezes) are local, on `feat/body-bench`.
  - 12-29: Wave 1 and 1.5 loop-freeze fixes are now on main (#71404), but the purity test still does not cover the kernel, and image encodes remain on the loop.
- **RC6 one owner each, with a one-loader test**
  - 12-27: the four-judges half is built in #71326 (🟡 open); no "exactly one loader" test exists yet for the embedder, speaker model, capture or desktop watcher.
- **RC8 events first, timers that stretch**
  - 12-28: `adaptive_poll` has 31 callers and K3's polling walk is gone; the 20 s model touch remains.
- **K1 one boot memory rule (#71249)**
  - 12-28: the kernel and prewarm obey it (pinned by `tests/core/test_one_boot_memory_rule.py`). Four loaders outside the kernel still decide by `20 * 1024 ** 3`: `core/gcp_hybrid_prime_router.py`, `intelligence/unified_model_serving.py`, `voice/speaker_verification_service.py`, `voice_unlock/ml_engine_registry.py`.
- **K5 step 1: load on first use (still during boot)**
  - 12-27: most of the named targets were deleted, not converted (neural mesh runtime #71360, GCP and cloud managers #71369/#71389/#71392, Reactor paths #71384, UAE #71357). Still built at boot with no lease: AGI OS, the visual pipeline, `MetaCognitiveEngine`, the in-kernel governed loop and intake, `OuroborosDaemon`.
- **K7 one CPU reading (kernel done; 12-27: 78 calls in 57 files remain elsewhere, down from 84 in 62)**
  - 12-28: the kernel is not fully clean: five sites hand `psutil.cpu_percent` to `asyncio.to_thread` with their own interval, and the guard counts calls, so it does not see them. Four more callers are moved in a local commit (b525beba1f, untested): 74 calls in 53 files.
  - 12-29: The kernel has 0 references now; elsewhere in backend 75 references in 53 files remain (71 direct calls plus 4 handed on uncalled), by an AST count of psutil.cpu_percent that matches the baseline.
- **K8 remove the ~29,000 default-off lines**
  - 12-28: measured: zones 4.9–4.20 are still lines 24,041–51,495 of `unified_supervisor.py`, about 27,450 lines. The kernel went from 98,618 to 90,398 lines, but what left was GCP, the providers and the mesh, not these zones.
  - 12-29: Zones 4.9-4.20 run from line 24,029 to the Zone 5 header at 52,049, 28,020 lines header to header (self-test included), the same span as on 820ac33ad7; the kernel is 90,511 lines.
- **(4) JPEG encode off the loop (#71285: `GhostEyes.look` and the local vision client)**
  - 12-28: `ocr_processor`'s encode is moved in a local commit (b525beba1f, untested).
- **(6) capture rate from policy: #71285 set 15 fps;**
  - 01-01: title brought up to date
- **(8) fail loudly without the Rust DSP**
  - 12-28: built in a local commit (f8049ff465: `core/native_presence.py`, one warning at boot for each native part that is not built), untested, not pushed. On `main` a missing DSP core is still a debug or info line (`audio/dsp_core.py`).
- **(10) fix VisionCortex before enabling it**
  - 12-28: built in a local commit (f8049ff465), untested: on Windows its loop holds the owner's stream as a lease and starts no second pipeline; on macOS and Linux it opened none. Never run on Windows.
- **baseline and capture list**
  - 12-28: the measured-run harness and its runs (baseline, 40-minute soak, attribution) exist locally on `feat/body-bench`; not on `main`.
- **organic acknowledgements and a Tier-0 reflex path**
  - 12-28: half, local only: the stock lines are gone and the model writes its own (c0d385f194, not heard live yet). The Tier-0 reflex path is not built.
- **embedder out of boot**
  - 12-27: possibly done: UAE is gone (#71357) and the kernel names no embedder. One capture at boot-complete would settle it.
  - 12-28: `shared_embedder` loads one copy per process on first use (`tests/core/test_one_embedder_on_first_use.py`). That is not the shared service on a socket, which is its own line below.
- **A7 O+V standby at safe points**
  - 01-01: was 📝, now 🟠
  - 12-28: spec approved 12-26, no code. The fix that goes first (a resume must never touch the checkout) is written and untested.
  - 12-29: The resume-safety fix that had to go first merged (#71413), but standby itself has no code; the checklist records its spec as approved, and that spec is not in the repo.
- **Tier 0 declared in `protected_zones.yaml`**
  - 12-28: built in a local commit (f8049ff465: a `tier0` zone with its components), untested, not pushed. How wide the active turn, `ov` control and the watchdog should be is yours to decide before it merges.
- **Tier 3 true 0 MB standby**
  - 01-01: was ❌, now 🟠
- **one truth file, `sovereign_state.json`**
  - 01-01: was 🟡, now ✅
  - 12-27: built in #71326 (open, conflicting with main; waits on the Windows check).
  - 12-28: still open and conflicting on 12-28.
- **one shared embedder service**
  - 01-01: was ❌, now 🟠
  - 12-28: confirmed: no socket service and no `embedder_idle_unload_s`.
- **hysteresis and minimum dwell for tiers**
  - 01-01: was 🟡, now ✅
  - 12-27: built in #71326 (open, conflicting with main; waits on the Windows check).
- **rate-of-change trigger**
  - 01-01: was 🟡, now ✅
  - 12-27: built in #71326 (open, conflicting with main; waits on the Windows check).
- **kernel footprint budget**
  - 12-28: confirmed: none in policy.
- **per-OS observer backends**
  - 01-01: was 🟡, now ✅
  - 12-28: only `darwin.py` is on `main`; Linux and Windows are in #71326.
  - 12-29: Main has only darwin; Linux and Windows backends are built on open PR #71326.

### 👁️ Live sight
- **the narrator core (`backend/vision/understand/`) exists;**
  - 01-01: title brought up to date
- **G4 region masking beyond secret fields: password fields, sensitive windows, banners (extend `capture_mask`)**
  - 01-01: was ❌, now 🟠
- **G6 provenance in code: a screen-derived recipient or goal is not marked anywhere**
  - 01-01: was ❌, now 🟠
- **Tier 1: the local event layer, with cycle suppression for carets, spinners and ads**
  - 12-29: The live pipeline already reports changed regions and drops noise and a blinking caret (code older than the note); there is no SightEvent, text/Accessibility diff, or general cycle suppression for spinners and ads.
- **3.3 split privilege (`jarvis-sightd` for Screen Recording, a clicker for Accessibility); the macOS 27.3 probe**
  - 01-01: was 📝, now 🟠

### 🧭 North Star
- **allowance envelopes in Aegis (per day, hour, op, month)**
  - 01-01: was 🟠, now ✅
  - 12-29: Aegis enforces an hourly burn cap (from the environment, $2.00 default), a session cap and route caps; daily and per-task caps live outside Aegis, and there is no monthly envelope or policy allowance table.
- **owner's reserve**
  - 01-01: was 🟠, now ✅
  - 12-29: The autonomous pool must leave $2.00 of each provider's daily cap for live work, enforced in the spend ledger; it is per provider and not an Aegis envelope.
- **`/budget` shows the envelopes and proposes changes**
  - 01-01: was ❌, now 🟠
- **protected zones (no Tier 0 list yet)**
  - 01-01: title brought up to date
- **expected cost to complete; stop after an identical failure**
  - 12-29: A lane stops after a third identical failure on any route, and expected cost to complete ranks two lanes for asked IMMEDIATE goals; it is not used on other routes, and escalating or asking afterwards is not built.
- **same-sense effect check (exists, but never runs while senses only observe)**
  - 01-01: title brought up to date
- **`senses.mode: propose` (still `observe`)**
  - 01-01: was ❌, now ✅
  - 01-01: title brought up to date
- **Item 6a–6e: 6e, the plan gate fails closed, merged (#71283); plan-digest binding open (#71288);**
  - 12-12: 6a-0, the owner-authority zone (signer, build, gates and pin protected), merged (#71310); 6a–6d design only
  - 12-27: #71288 is merged with today's main in its worktree (two keep-both conflicts), not yet tested or committed.
  - 01-01: title brought up to date
- **§6.1 envelope values ($5 / $1.50 / $1 / $50–75)**
  - 01-01: was 🟠, now ✅
  - 12-29: $5.00 a day (per provider) and a $1.00 task hard cap ($0.75 for an O+V goal) are in policy; the hourly default is $2.00, not $1.50, and no monthly value exists.
- **§6.2 ask only when nothing fits**
  - 01-01: was 📝, now ✅
- **§6.6 owner's reserve of $2**
  - 01-01: was 🟠, now ✅
  - 12-29: A $2.00 runway for live work is enforced per provider in the spend ledger, not as one reserve inside a $5.00 total; autonomous work is capped at $2.00 a day, not $3.00.
- **PR R web research**
  - 01-01: was 🟡, now ✅
  - 12-27: ported onto today's main in a new worktree (42 files), checked by reading only; not yet tested or committed.
  - 12-29: Built in open PR #71428, not a draft and mergeable; not on main.

### 🖥️ Cockpit
- **Slice 4: agent list and hint states are built; five-senses turn blocks are not (designed in §18.1 as slice 4b; 12-10: §18.1 build steps 1–2, turn names and turn events on the spine, merged in #71286; 12-11: the agent list and hint states merged in #71301)**
  - 12-27: 4b part 1 merged (#71320); part 2, the turn block in the view model and the renderer, is not built.
  - 12-29: the turn block (#71410) joins the agent list and hint states; the "JARVIS is answering" spinner line and O+V's reading under a turn are not built.
- **Slice 5: talk and steer, inline decisions, away summary, undo, budget states**
  - 12-29: /undo says op.undone on the spine, the away and budget hint states are drawn without a source, and a gate can be answered in line; talk and steer are not built.
- **each block opens with the sense that noticed and why it acted**
  - 12-29: An op a sense proposed now starts under that sense's name in its first block; why it acted is not said, Task and finished blocks name no sense, and senses.mode is observe so no sense proposes today.
- **every landing shows `/undo o-N`, every decision `/why o-N`**
  - 01-01: was ❌, now 🟠
- **"while you were away" block on return**
  - 01-01: was 🟠, now ✅
- **hint-line states, priority and truncation (#71301; only "needs you" has a live source so far)**
  - 01-01: title brought up to date
- **senses, findings, incidents, ops, landings, undos and budget as typed events (op and backlog events, and 12-10: turn events since #71286; findings are not published yet)**
  - 12-27: the view model already folds `op.tool`, `op.diff`, `op.undone` and an op's outcome, commit and tokens, but nothing publishes them: they are not among the spine's kinds.
- **owner reserve; `/budget raise` by operator key only**
  - 12-29: An owner reserve is enforced (the autonomous pool must leave $2.00 and owner goals bill the live pool); /budget raise --for an op and an operator-key check do not exist, /budget only sets the session cap.
- **Lock 1: every budget figure comes from named policy envelopes**
  - 01-01: was 📝, now 🟠
- **PR R governed web research**
  - 01-01: was 🟡, now ✅
- **no sense or turn event reaches the cockpit. Turn events now do (#71286); sense findings (step 3) still don't**
  - 01-01: was 🟠, now ✅
  - 12-27: `sense.turn` events are on the spine since #71320 and light the snake; no block is drawn for them yet.
- **`SenseSensor` publishes `finding.opened` with its turn IDs; each sense publishes under its own name; reading block joins t → f → o**
  - 12-29: Each sense publishes its turn line under its own name with the v-N; SenseSensor only logs findings and writes the sense_shadow record, so there is no finding.opened and no t to f to o reading block.
- **one chain, one block per step: finding → announce → plan → code → test → shadow → land at restart → prove → keep or undo**
  - 12-29: The engine chain from finding to proposal, commit, held landing, proof and revert exists, but senses.mode is observe so nothing enters it, and the cockpit has no finding, announce, shadow, prove or keep block.
- **the result is measured on the finding's own ledger (before → after), held for restart**
  - 12-29: The baseline before and the failures after are counted on the finding's own ledger and landings are held for restart; no before-to-after result is measured in shadow or shown as a block, and no sense may propose while the mode is observe.
- **proof after the restart from real turns; trust per sense and kind of change; the finding closes**
  - 12-29: Proof after the restart from real sense records runs in every sense pass; there is no earned trust per sense and kind (sense_shadow only reports pre-proposal standing) and no finding.closed.

## Earlier counts and re-checks

Totals below count only items already in the docs. 💡 items are listed separately in each section and counted at the end.

## 🎯 The goal: the five senses together, running smoothly on the 16 GB Mac

12-16: **Reorganised 12-16 around this goal** (operator, 12-15: not a race; the five senses together on the 16 GB Mac first, then the Ghost Workspace). The sections now run in the order the work has to happen:

0. **📋 The product PRD:** what "done" means for the five senses together on 16 GB, and how it is measured.
1. **🧠 Memory Sovereign:** the 16 GB foundation. Every sense lives inside its budget.
2. **👁️ Sight:** the sense furthest along. It now includes the live-sight design note.
3. **🧭 North Star**, then **🖥️ the cockpit:** autonomy and the operator's view, which ride on the first two.
4. **Appendix:** merges outside the docs, work in flight, testing, follow-ups.

Every old line is kept word for word, except those marked 12-16: , which were stale.

### 📋 Product PRD
`reports/2026-12-16-product-prd-five-senses.md`: what the five senses together on the 16 GB Mac must do, and
the one measured run that accepts it. Statuses below come from the sections they cite. The PRD holds none, so
nothing is kept twice.

✅ 1 · 🟡 0 · 🟠 11 · 📝 1 · ❌ 6 (12-29: every line re-checked against the code on 12-29; was ✅ 2 · 🟡 0 · 🟠 7 · 📝 2 · ❌ 8 before)

### 🧠 Memory Sovereign
✅ 25 · 🟡 4 · 🟠 20 · 📝 8 · ❌ 20 (12-29: every line re-checked against the code on 12-29; was ✅ 22 · 🟡 6 · 🟠 20 · 📝 8 · ❌ 21 before; 12-28: re-checked against the code on 12-28; 12-27: was ✅ 23 · 🟡 3 · 🟠 18 · 📝 8 · ❌ 25 on 12-27; ✅ 23 · 🟡 0 · 🟠 18 · 📝 8 · ❌ 28 on 12-16; 12-10: before that ✅ 17 · 🟡 0 · 🟠 16 · 📝 8 · ❌ 36)

**12-28: Re-check of 2026-12-28.** Every item below was looked for in the code on `main` (820ac33ad7) and on the local branch `feat/body-bench`. A 12-28: note says what was found; for an item with no 12-28: note, nothing in the code or in the merges since 12-16 changes its mark. Not traced line by line: the Docker, gcloud and swift spawn fixes, O+V money and state, and the counted-work tests.
- **Moved:** K1 ✅ → 🟠 (four loaders outside the kernel still use the 20 GB constant). Changes (8) and (10) and Tier 0 ❌ → 🟡 (built in a local commit, untested). Organic acknowledgements ❌ → 🟠 (half, local).
- **Not on `main`, so nothing here counts it as merged:**
  - `feat/body-bench`, 13 commits: the measured-run harness, per-turn memory attribution, Wave 1 and 1.5 (loop freezes, a stop under 5 s), the microphone fix, no stock spoken lines, the lexicon leak fix.
  - the checklist pass of 12-27, three commits (b525beba1f, 733ecaab10, f8049ff465): committed, never tested, never pushed.
  - the two-tier attribution tracer: uncommitted, in its last mutant run.
  - #71326 (the one memory verdict): open, conflicting with `main`, last updated 12-17, waiting on the Windows check.
- **Nothing under `.github` runs the function-length check or a footprint bar.** Both are local only.

### 👁️ Live sight
✅ 12 · 🟡 0 · 🟠 8 · 📝 4 · ❌ 3 (12-29: every line re-checked against the code on 12-29; was ✅ 13 · 🟡 0 · 🟠 2 · 📝 9 · ❌ 3 before; 12-27: was ✅ 9 · ❌ 7 on 12-16: G1, G2, G3 and G7 merged)

### 🧭 North Star
✅ 21 · 🟡 1 · 🟠 17 · 📝 5 · ❌ 10 (12-29: every line re-checked against the code on 12-29; was ✅ 19 · 🟡 1 · 🟠 12 · 📝 8 · ❌ 14 before; 12-27: was ✅ 18 · 🟡 2 on 12-16; 12-11: was ✅ 12 · 🟡 8 · 🟠 12 · 📝 8 · ❌ 14 on 12-10, and ✅ 12 · 🟡 8 · 🟠 11 · 📝 9 · ❌ 14 before that)

### 🖥️ Cockpit
✅ 38 · 🟡 1 · 🟠 38 · 📝 14 · ❌ 17 · ❔ 0 (12-29: every line re-checked against the code on 12-29; was ✅ 33 · 🟡 1 · 🟠 22 · 📝 28 · ❌ 23 · ❔ 1 before; 12-27: was ✅ 30 · 🟠 25 on 12-16; 27 items from §18, added 12-09; 12-11: was ✅ 8 · 🟡 23 · 🟠 24 · 📝 28 · ❌ 24 · ❔ 1 on 12-10, and ✅ 4 · 🟡 22 · 🟠 22 · 📝 32 · ❌ 27 · ❔ 1 before that)

### Totals on 12-29
**12-29: State on 12-29, over the 285 lines in the docs:** ✅ 97 · 🟡 6 · 🟠 94 · 📝 32 · ❌ 56 · ❔ 0. ✅ means merged on `main`, not tried live: `cockpit.mode` is still `shadow` and `senses.mode` still `observe`.

| Doc | In the doc | 💡 Proposed | Total if all accepted |
|---|---|---|---|
| 🖥️ Cockpit | 108 | 31 (17 edge cases · 14 alien layer) + 🔁 32 Claude Code rows (12-27: ✅ 21 · 🟠 9 · ❌ 2 in O+V today) | 139 + table |
| 🧭 North Star | 54 | 9 | 63 |
| 🧠 Memory Sovereign | 77 | 9 | 86 |
| 👁️ Live-sight note | 27 | 0 | 27 |
| 📋 Product PRD | 19 | 0 | 19 |

### Notes that no longer hold
- On thirteen cockpit items, 12-29: "in v2 the live region is not drawn on the default full-screen `ov`". #71438 fixed it.

## Merged lists up to 2026-12-29

### Sight, 12-12 to 12-16
- ✅ 12-14: #71314 sight Step 1b part 1: the protected-web-page rules (merged 12-12)
- ✅ 12-14: #71330 the benchmark's test window stops crashing (fonts made once, no App Nap); the harness never loads a stale capture build
- ✅ 12-14: #71331 the Phase 1 baseline results (in the sight spec)
- ✅ 12-14: #71333 pictures reach Claude through the lane; each job's `max_tokens` bounds its requests
- ✅ 12-14: #71335 one supervisor owns each capture stream's liveness and restarts (no silent blindness)
- ✅ 12-14: #71336 notice from the capture's dirty regions; the dHash motion gate deleted (it missed 99% of typing and scrolling)
- ✅ 12-14: #71337 Phase 2b: understand the changed regions (Haiku first, DoubleWord hedged, latest wins, spend budget); benchmark only until the data terms are verified
- ✅ 12-14: #71339 "stop looking": one capture gate for all 58 capture sites, every sight lease revoked, audit + confirmation, global hotkey (helper process)
- ✅ 12-14: #71340 the voice-unlock lock probe no longer overwrites the clipboard with a screenshot
- ✅ 12-14: #71332 a window's identity is the window server's exact id (hands, desktop watcher and sight)
- ✅ 12-15: #71342 a window named by its exact id is found whatever its kind, so 2b runs live: the first live run understood the dialog 3 of 3 (0.88 s median answer) and the burst 2 of 11 (up to 2.1 s behind)
- ✅ 12-15: #71343 the desktop engine imports no O+V again (the streaming quantile moved to core, DoubleWord's body through the voice lane); two other red tests
- ✅ 12-15: #71347 main's last 9 red tests: daily caps back to $5.00, the state-folder resolver imported the either-name way at every site, contract-checked test doubles
- 12-15: The sight spec is about **59% done** (7.65 of 13 milestones; 2 of 7 targets met): the table is in its "Progress"
- 12-16: Owed at the Mac: ~~the live 2b run~~ (done 12-15), the level-1 re-run (12-16: now on #71353: notice p95, CPU, ring laps and retries), still-screen wake-ups, repeated end-to-end runs; the comparisons for #71333–#71337
- ✅ 12-16: #71353 capture at the display's refresh under one rate envelope (`vision_loop.capture.envelope`: 60 fps on a 60 Hz display, was 15). The rate changes in place on display changes. A hysteresis governor steps to 30 only under sustained motion plus battery, Low Power Mode or heat. Ring health counted. 92/92 mutants

### Cockpit, Wave 2 (12-11) and after
- 12-10: #71284 comparison sizing, #71283 plan gate fails closed, #71286 turn spine, #71285 sight leases, #71287 screen privacy, #71289 comparison base reuse, #71290 Order-2 manifest and fail-closed floor.
- 12-11: #71292 Fix 1 (invariant fact cache), then #71293 attachments.
- 12-11, on the operator's decision: the nine remaining branches were compared once, together, as one stacked tree against main (2,906 test files: 0 branch-only, 0 changed failures), then merged in order as #71294–#71302. Main is `228c008665`, and its tree is the one that was compared.
- 12-12: Since: Fix 2 (hermetic intake) merged as #71309. The comparison slot ledger's policy is #71311, open: it waits on your answer about `max_stale_merges`. PR R (web research) is a local branch (`feat/ov-governed-web-research`), not yet a PR.
- 12-12: No cockpit PR merged on 12-12, so the cockpit items below are as they were on 12-11.
- 12-27: Cockpit PRs merged since: #71320 (slice 4b part 1: one `sense.turn` per sense), #71327 (fixes 1, 2 and 4, one shift+tab binder, `session_risk_floor` removed), #71328, #71356 (the sight indicators) and #71399 (the spine counts lost events). The operator still sees the legacy cockpit: `cockpit.mode` is `shadow`.

### Outside the docs
#### 12-27: Merged 12-16 to 12-23 outside the docs
- ✅ 12-27: **Boot:** #71359 the kernel reaches READY with Trinity off, and the cloud fallback goes through the paid-call seam; #71360 the neural mesh runtime removed (the agents and their core stay)
- ✅ 12-27: **Clean-out to Claude + DoubleWord only** (operator decision 12-18):
  - #71357 the UAE family retired;
  - #71361, #71362 the reach guard, baseline synchronizer and import audit that measure each deletion;
  - #71363 unreached Trinity strays (-16.9K lines) and #71364 40 unreached root scripts (-7.8K lines);
  - #71365 MindClient removed (multi-task commands run each part), #71367 one J-Prime client, #71371 `jarvis_prime_client` deleted, #71384 the old JARVIS-side Reactor paths;
  - #71385 Wave A (OpenAI, Gemini and LangChain code), #71387 Wave B part 1 (local-LLM and stray J-Prime/Ollama paths), #71393 Wave C-1 (reasoning chain, document writer, screen watcher);
  - #71388 Wave D-1 and #71391 Wave D-2: thin tools replace the hardcoded agents
- ✅ 12-27: **GCP removed:** #71366 Cloud SQL (the learning database is local SQLite only); #71369 the cloud ECAPA service, the GCP inference image and Whisper on GCP; #71383 the local memory check moved out of the GCP OOM bridge; #71389 the cloud startup modes and the GCP CLI; #71392 the invincible node, golden image, GCP promotion and Hollow Client
- ✅ 12-27: #71386 JARVIS stops only what it owns: every kill site is guarded
- ✅ 12-27: #71370 typed commands are answered through one seam that never acts
- ✅ 12-27: #71397 four DoubleWord callers moved to DeepSeek-V4.1-Flash-1017
- ✅ 12-27: #71399 the event spine counts every event a reader could not be given
- ✅ 12-27: #71390 unit/core temp folders no longer assume this Mac's sandbox path
- ✅ 12-27: the research paper: #71395 §117, #71396 §118–§120, #71398 problem sets, #71400 §121, #71401 exercise 121.3

#### 12-16: Merged 12-15 outside the docs
- ✅ 12-16: #71351 the research paper's §116 (related work: OpenAI's Skydive)
- ✅ 12-16: #71352 docs: JARVIS and the Industry, a timeline rendered from sourced facts

#### 12-10: Merged 12-09 to 12-11 outside the docs
- ✅ #71280 one machine-wide commit-grant ledger
- ✅ #71281 test sessions start in about half the time; the comparison engine's policy
- ✅ #71284 comparison sizing: DOC_ONLY, FOCUSED and FULL tiers from the diff
- ✅ #71289 comparison base reuse: a verified branch's results become main's after its merge, and earlier main results are carried when their inputs are unchanged, with an audit sample and a drift stop
- ✅ #71287 privacy: one screen authority, and no capture of the user's screen during CONTEXT_EXPANSION (§114.8 defects 1 and 3)
- ✅ #71290 the Order-2 manifest is tracked again, and it, the GATE seam and the boundary floor fail closed (§114.8 defects 2 and 14)

- ✅ 12-11: #71292 Fix 1, invariant fact cache: the heaviest invariant tests go from 4–10 minutes to about 1
- ✅ 12-11: #71293 attachments: one admission authority for every producer; the type is read from the bytes; bounded and checked at send; J-Prime sends images (§114.8 defects 4, 5, 7–13)
- ✅ 12-11: #71294 one route-gate contract for the Iron Gate and tool masking
- ✅ 12-11: #71295 six §114.8 paper defects: graduation offer, compaction caller, DoubleWord pricing, flow-mode rescan, the attachment live-fire test's pass rule, stale names
- ✅ 12-11: #71296 tests that leaned on live state, stale fakes, and one real hedge bug
- ✅ 12-11: #71298 green-main hygiene: no loop spins, no work on a dead loop, a failed start lets go of its port
- ✅ 12-11: comparison engine (tools, outside the repo): only pytest's own failure lines count as failures; results kept under the old rule are read by today's rule

- ✅ 12-12: #71304 spine tests start from the policy's own section, so a new required key can't break them
- ✅ 12-12: #71305 exercise 15.5 teaches the admission authority (type from the bytes, send rules per provider)
- ✅ 12-12: #71306 names: one autonomy ladder; "L" means only L4/L5; the cockpit spec's locks are Lock 1–6
- ✅ 12-12: #71307 Item 6 re-planned against main (four findings change the 12-02 plan)
- ✅ 12-12: #71309 Fix 2: a stopped intake leaves nothing running; one hermetic intake fixture for tests
- ✅ 12-12: #71310 Item 6a-0: the owner-authority zone (signer, build, gates and pin protected)
- ✅ 12-12: #71308 the sight benchmark spec (`reports/2026-12-11-sight-benchmark-spec.md`)
- ✅ 12-12: #71312 sight Step 1a: capture only allowed apps; protected apps' windows never captured
- ✅ 12-12: #71313 sight Phase 0: the instrument fixes and the benchmark harness core
- ✅ 12-12: #71316 comparisons sized by what a test reaches, not by package or file name
- ✅ 12-12: #71317 the O+V work follower ends with its O+V and never answers its own answer

### In flight on 12-27 (since settled)
- 🟡 #71288 an approval binds to one plan, and every wait is on the spine (open). 12-27: Main is merged into it in a worktree (two keep-both conflicts in the spine's kinds and publishers); not yet tested or committed
- 🟡 12-12: #71311 the comparison slot ledger's policy (open; waits on your `max_stale_merges` answer). The ledger code itself is reviewed (173 of 173 mutants killed) and not installed. 12-27: Since 12-14 GitHub is the gate and the Mac no longer runs whole comparisons, so the ledger may never be installed: closing #71311 as superseded is the other answer
- 🟡 12-27: #71326 Memory Sovereign's one truth file, dwell and rate-of-change (open; waits on your Windows check)
- 🟡 PR R, governed web research: 12-27: ported onto today's main in a worktree (42 files; the WebIntelligence sensor retired); not yet tested, committed or a PR
- 🟡 12-27: Written 12-27 in worktrees, not yet tested or committed (the Mac was held for the microphone fix and the body baseline):
  - cockpit v2: the `/` command list drawn under the input; the agent tree keeps its last row under the terminal's own prompt; the live region's share is policy (`cockpit.max_live_region_ratio`); "N in backlog" on the hint line and a `/backlog` verb; the terminal tab names the repo, the live ops and what needs you (feature 3; the notification is not built)
  - K7: four more callers on the one CPU reading (74 direct calls in 53 files, from 78 in 57)
  - K8: the kernel's pressure loop survives a failed pass; `ocr_processor` encodes JPEG off the event loop; the unreached capture chain in `lean_loop` deleted
  - the spine: `op.tool`, `op.diff` and `op.undone` published, and an op's end carries its outcome
  - senses: the `act` cap fails closed; a stronger G1 test; an append-only ledger cursor
  - the five-senses turn block (4b part 2): view model, renderer and tests
- ✅ 12-27: #71318 every input a native build needs is declared and fetchable: merged 12-12
- ✅ 12-27: the comparison tool's next version (follows child processes, carries unchanged branch results): installed 12-12
- 12-11: Withdrawn: the `JARVIS_PROJECT_ROOT` scan fix. #71296 fixes the same pin, with an identical scan over all 3,939 backend files

### Testing moved to GitHub
- Public snapshot repos (`trinity-jarvis`, `-prime`, `-reactor`: text only, no history; the originals stay private) run every comparison on GitHub: about 2,900 files on Linux machines, and the files Linux cannot judge on up to 5 GitHub Macs with the Mac's own Xcode (27.2), within GitHub's 20 machines at once. Machines per pool are chosen per run from measured times.
- The Mac stays the merge gate until GitHub's verdicts match its own: no false green, no unjudged file, and a run of exact matches. The first pairs (#71317, #71313) count as diagnostic only, not toward the switch.
- 12-15: **Your decision, 12-14 evening:** GitHub is the gate, and the Mac runs only the files GitHub cannot judge (the parity plan's Stage 1 subset). First used for #71347: GitHub run 49453606436 (Linux 3,052 and macOS 240 files, no new failures) and a Mac subset of 334 files (nothing new, 7 fixed). Each such PR also counts as a parity pair.

### Follow-ups, as written
**12-11: Follow-ups found during Wave 2 (not counted)**
- the semantic index's background build outlives a stopped router, leaving a `git log` child (also on main before Wave 2). It needs a build that can be abandoned, on Fix 2's `owned_work`; 12-12: Fix 2 is merged (#71309), so it can be built now
- ✅ 12-12: paper exercise 15.5 taught attachments typed by extension: fixed in #71305
- ✅ 12-12: three spine test files hard-coded every `event_spine` setting: fixed in #71304
- the comparison engine rewrites its 84 MB timing file after every batch

**12-12: Follow-ups found 12-12 (not counted)**
- the audio daemon's package says it builds with Swift 6.0 or later (`swift-tools-version: 6.0`), but the Xcode 16 compiler rejects two lines that newer Swift accepts (`Models.swift:175` sends a non-Sendable stream; `Diagnostics.swift:184` is too slow to type-check). Either the declared version rises or the two lines change
- the ONNX Runtime archive comes from a mirror until Microsoft's `download.onnxruntime.ai` serves a certificate for its own name; the URL then points back and the checksum stays (`VENDORED.md`)
- GitHub's native build job reports one result for both trees; it should report the branch and the base separately, so a broken base never reads as a broken branch

**12-15: Follow-ups found 12-14 and 12-15 (not counted)**
- On GitHub's Linux machines `test_stop_looking` fails to import (it looks for portaudio at import time) and `test_global_hotkey` times out; `test_sight_bench_core` needs a skip on Macs without Quartz. Next PR
- `scripts/install_live_fire_soak_cron.sh` creates the live log folder even on `--launchd-dry-run`, so its test errors on a fresh tree's first run
- in the Mac subset, pytest hangs at exit after its summary: a test leaves a thread running

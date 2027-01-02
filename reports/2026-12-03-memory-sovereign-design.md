# Memory Sovereign: JARVIS's five senses and O+V on a 16 GB M1 (design, 2026-12-03, main 48181a3148)

## Why this is the foundation
The O+V North Star needs JARVIS's five senses running all the time and O+V working beside them. On this Mac that only works if memory is governed as carefully as money and authority are. The live session of 2026-12-03 showed what happens otherwise:
- memory was 80–85 % in use and swap was 7.2 of 8 GB;
- O+V's loop froze for up to 2.7 s and the kernel's for up to 9.3 s;
- context for a trivial goal took 2 minutes, twice.

The memory controls themselves worked: O+V was admitted, and the burst was granted. The Mac was simply paging.

### Measured on 2026-12-03
- **Your other apps:** Chrome ≈ 4.7 GB, VS Code ≈ 2.1 GB and Claude Code ≈ 0.9 GB were resident beside JARVIS, with macOS taking another ≈ 3–4 GB.
- **O+V idle:** 410–989 MB (`~/.jarvis/ov_sibling/footprint.json`).
- **The kernel:** preloads numpy, scipy and fastembed at boot. Importing the kernel module alone loads 816 modules in 1.3 s; the heavy libraries come in during boot.
- **The same libraries, loaded twice:** the kernel and O+V each load numpy, fastembed and the embedding model separately.
- **Not measured yet:** per-process footprint over a session. `footprint_watch.py` was not running; the next run starts with it.

## The idea: memory is the Body's sense, and every sense has a cost
JARVIS already has five senses declared to O+V (`senses.declared`):
- **hearing:** HearingSense;
- **sight:** VisionSense, fed by the vision loop and Ferrari;
- **hands:** HandsSense;
- **body:** BodySense;
- **promise:** PromiseSense.

The Memory Sovereign makes the body sense **the one authority over the whole organism's memory**. Each part of JARVIS declares what it costs and what it is worth, and the sovereign keeps all of it inside what the Mac can afford.

### 1. It sees: one precise reading, all the time
A native **Swift governor** (≈ 5 MB, a daemon beside `jarvis-audiod`, on the same signed toolchain) reads three things:
- **The kernel's pressure signal** (`DISPATCH_SOURCE_TYPE_MEMORYPRESSURE`): a push from macOS, not a poll.
- **The system's pages** (`host_statistics64`): free, compressed, page-ins per second and swap.
- **Each process's true footprint** (`proc_pid_rusage` → `ri_phys_footprint`): every JARVIS process, plus your apps as context.

It publishes one reading, atomically, to a 0600 file the kernel and O+V follow with kqueue, the way they follow `burst_grant.json` today. Because it is native, it keeps reading and acting while Python is frozen, which is exactly when today's freezes happened.

### 2. It accounts: every component declares cost and value
Each part declares a **cost** (measured, never guessed after the first run) and a **tier**, in `brain_selection_policy.yaml` → `memory_sovereign.ladder`:

| Tier | What | Pressure response |
|---|---|---|
| 0 Protected | `jarvis-audiod`, the voice models (VAD, ECAPA), the turn in progress, `ov` control, the governor itself | never shed |
| 1 Shed first | embedding and Oracle caches, idle vision streams, sense back-scans, Goal Discovery | dropped, then rebuilt when calm |
| 2 Pause | O+V's heavy phases (the existing burst gate, #71226), sense proposals | waits; resumes on the governor's word |
| 3 Standby | O+V itself (`ov_sibling` standby, re-admitted by headroom, #71232) | stops; costs nothing; wakes on a sense finding or your goal |

The five senses map onto it. Hearing's live path is Tier 0. Sight's capture streams are Tier 1 when no one is looking. A sense's proposal work is Tier 2. Sense ledgers are files and cost almost nothing.

### 3. It predicts: acting before the storm
The quantizer's planner becomes the governor's forecaster. It learns from the readings: what the Mac looks like before a paging storm, and what each O+V phase and each sense costs. It sheds Tier 1 and pauses Tier 2 **seconds before** the pressure arrives, not after the loop has frozen.

### 4. It acts in order, and undoes in reverse
One authority instead of four that disagree (memory authority, quantizer, model manager, pool):
- **Under pressure,** it works the ladder from the cheapest and most reversible step up.
- **When calm returns,** it restores in reverse.
- **It is never silent:** the cockpit shows what it shed and why, and the receipt keeps every action.

### 5. It holds nothing that isn't used
These are Python-side changes, Phase A, measured before and after:
- **On demand:** scipy, fastembed and the vector stores load at first use, not at boot.
- **Once:** one shared embedding service for the kernel and O+V, instead of a copy in each.
- **File-backed:** vector and embedding stores are memory-mapped, so macOS can drop their pages without writing them to swap.
- **O+V standby when it has no work:** 0 MB instead of 410–989 MB.

### 6. Zero copy where data is heaviest
Sight's frames stay in shared memory (ScreenCaptureKit → IOSurface → vImage hashing in Swift) and only what changed reaches Python. That removes the largest copies and their loop stalls.

### 7. It learns
Every shed, restore and paging episode is recorded (structure only). The governor learns which actions bought the most memory for the least disruption, and tunes its thresholds. Like O+V's autonomy, it earns the authority to act earlier from measured results.

## How it ties into O+V and the North Star
- **The allocator.** The allocator (money) and the sovereign (memory) are the two budgets O+V plans inside. A task is scheduled when both the allowance and the memory forecast admit it.
- **The body sense as O+V's own sense.** "This component costs 800 MB and is used once an hour" becomes a finding O+V proposes to fix. The organism slims itself, inside the constitution.
- **Inside the cage.** The governor's Tier 0 list and its limits belong to the operator; O+V can never reclassify itself as protected.

## Build order (each its own PRs: tests, mutants, comparison)
1. **Measure:** the next live run with `footprint_watch.py` from boot. The numbers set Phase A's priorities.
2. **Phase A (Python):** loading on demand, one embedding service, file-backed stores, O+V standby, and the ladder in policy driven by today's memory authority.
3. **Phase B (Swift):** the governor daemon (reading, accounting, ladder actions, the published reading), then the zero-copy capture path.
4. **Phase C:** prediction and learning in the governor.

## Targets (estimates until measured)
- JARVIS and O+V idle well under 1 GB together, with no local model resident.
- No paging storm with Chrome and VS Code open.
- No loop freeze longer than a fraction of a second.
- The voice turn never affected.

## Locked by the operator (2026-12-03)
1. **Tier 0, never shed:**
   - `jarvis-audiod`;
   - the CoreML voice models (VAD, ECAPA);
   - the turn in progress;
   - `ov` control;
   - the Swift governor itself;
   - **the Aegis governance wall;**
   - **the `owned_process` safety watchdog.**

   Memory pressure can never disable a safety bound or leak a child process. Tier 0 is declared in `protected_zones.yaml`, which O+V cannot edit, so O+V can never reclassify itself as protected.
2. **Shedding scope:** Tiers 1–3 are shed freely, without asking.
   - Every shed and restore is narrated in the cockpit and kept in the receipt.
   - Policy-driven **asymmetric hysteresis and minimum dwell timers** apply, so Tier 3 never flaps O+V on and off at borderline memory.
3. **The operator's apps** (Chrome, VS Code): observed for context only. The governor may **suggest**, with a policy cooldown so it never nags. It never touches, signals or throttles them.
4. **Targets are phase-gated merge bars,** verified with `footprint_watch.py`:
   - JARVIS and O+V idle well under 1 GB together;
   - no paging storm beside Chrome and VS Code;
   - no steady-state loop freeze over a fraction of a second;
   - no effect on a voice turn.

## Architectural locks (operator, 2026-12-03)
- **One truth file.** `StateDirs/sovereign_state.json` (0600, written atomically, its directory watched with kqueue) is the only memory verdict.
  - The four judges that disagree today become pure subscribers: `memory_budget_broker`, `memory_quantizer`, `model_lifecycle_manager` and the background pool.
  - The 2026-12-03 log shows the disagreement: tier `elevated`, `memory_ok:thrash=healthy` and `Critical RAM pressure: 85.2%` in one session.
- **Tier 3 is a true 0 MB.**
  - On standby, O+V checkpoints atomically to a 0600 `ov_standby_state.json` and exits.
  - It wakes in about 1–2 s on a sense finding or `/goal`.
  - `ov` shows the standby and the reason (the lifecycle record of #71232 gains a `standby` state).
- **One embedder, unloaded when idle.** A single shared `fastembed` service on a 0600 Unix socket serves the kernel and O+V. It unloads to 0 MB after `policy.embedder_idle_unload_s`.
- **Tier 1 reclaims without swap.** Vector and embedding stores are file-backed `mmap`. A Tier 1 shed calls `madvise(MADV_DONTNEED)` on them, drops the Oracle and embedding LRU caches, and pauses idle vision streams, sense back-scans and Goal Discovery. It is reversible in milliseconds.
- **Prediction from derivatives (Phase B/C, Swift).** The governor does not wait for macOS's WARN, which fires after compression has already stalled Python. It tracks `d(compressor_page_count)/dt`, page-ins per second, available memory, and the p95 footprint of O+V's next phase. Tier 1 and Tier 2 shed seconds before paging begins.
- **Measure first, with boot-stage import attribution.** One clean baseline capture with `footprint_watch.py` running from before boot, plus which boot stage imports `scipy` and `fastembed` and what each costs. Phase A is built from those numbers.

## Order (operator, 2026-12-03)
1. The session receipt (`2026-12-03-live-session-receipt.md`): done.
2. The unified North Star design doc: Aegis allowance and allocator, the five senses as a closed loop, the inline scrollable cockpit.
3. Fixes:
   - the leaked pytest memories and the hermetic test guard;
   - the session bugs: cost estimate, preemption of the operator's op, the single lane, dormancy.
4. The baseline capture.
5. Phase A, then Phase B, then Phase C.

## Locks added after review (operator, 2026-12-03 evening)
These close gaps in the design above. Where one conflicts with an earlier line, this section wins.

### How memory is actually given back
1. **Shed by process exit, not by dropping caches.** Python rarely returns freed memory to macOS, so emptying a cache inside a live process may not shrink its footprint.
   - Heavy state lives in small JARVIS-owned processes that can be stopped: the shared embedder service, and the Oracle and vector stores beside it.
   - An in-process cache drop counts as a shed only where the baseline shows the footprint really falls.
2. **The governor acts natively.** A frozen Python cannot obey a verdict file, and Python is what freezes in a storm.
   - The Swift governor may pause (`SIGSTOP`/`SIGCONT`) and stop (`SIGTERM`, then the `owned_process` escalation) processes JARVIS owns, identified through the `owned_process` registry.
   - It never signals anything else: not the operator's apps, not a process it cannot prove JARVIS started.
   - Tier 0 is never signalled. Every native action is narrated and kept in the receipt.
   - *Flagged for confirmation: this gives the governor direct authority over JARVIS's own processes instead of advising them.*
3. **Act before swap fills.** Freeing memory that is already swapped out pages it back in first, so shedding inside a storm makes it worse.
   - A simple rate-of-change trigger (compressor growth, page-ins per second, swap used) ships in Phase A, on today's memory authority.
   - Phase B/C refine the forecast; they are not where early action begins.
   - Once swap is past a policy bound, the ladder prefers pausing and stopping processes over anything that touches their memory.

### Standby and waking
4. **Standby only at safe points.** O+V exits between phases, never inside one.
   - Before exit: every ledger hold is settled or released, WAL leases are handed back, and the worktree is left resumable.
   - An in-flight paid call is allowed to finish (bounded by policy) before the exit; it is never abandoned, because that money is spent.
   - If no safe point arrives within the bound, the governor pauses O+V (lock 2) and does not kill it mid-phase.
5. **A wake is forecast like any other cost.** Waking O+V takes memory and time.
   - The wake's own footprint (measured, p95) must fit the forecast before a wake is admitted.
   - The 1–2 s wake figure is a target to be measured, not an assumption. If the measured wake is slower, the cockpit says how long.
   - Dwell timers count from the end of a wake, so a wake cannot trigger the shed that undoes it.
6. **An owner goal during standby or pressure.** The owner's goal sheds Tiers 1 and 2 to make room and wakes O+V.
   - If that still does not fit, the goal is not started into a thrash: the cockpit states what it needs, what is free, and what the operator could close.
   - It is held as the owner's, at the head of the queue, and starts as soon as it fits.

### Failure of the authority itself
7. **A stale verdict is not a verdict.** `sovereign_state.json` carries a heartbeat.
   - Past a policy staleness bound, every subscriber falls back to a conservative default: no new Tier 2 work, no wake, Tier 0 untouched.
   - `launchd` keeps the governor alive; a governor restart is narrated.
   - The governor's own footprint is fixed and small, and it does no file I/O on its decision path.
8. **The kernel has a budget.** `unified_supervisor` is not in any tier today and is probably the largest JARVIS process.
   - The baseline sets a footprint budget for it; exceeding it is a body-sense finding.
   - Parts of the kernel that are heavy and rarely used move out to stoppable processes under lock 1.

### Merge bars, restated
9. **The bars are things JARVIS controls.** "No paging storm beside Chrome and VS Code" cannot be tested, because Chrome's size is not ours. The bars become:
   - a total footprint budget for JARVIS plus O+V, idle and working, set from the baseline;
   - a limit on page-ins attributed to JARVIS processes;
   - event-loop lag bounds for the kernel and for O+V;
   - no effect on a voice turn.
   The system-wide reading is still recorded as context.

### To measure in the baseline, before building on them
- **`madvise` on macOS.** It does not behave as on Linux. Clean file-backed pages are already droppable without swap, so the gain is in the `mmap` change; whether `madvise` adds anything is measured first.
- **Memory outside the process.** CoreML models and screen capture hold memory in system processes that per-process footprint does not count. The governor also reads the system pressure level and free disk (swap needs disk).
- **The embedder's cold load.** How long the first query waits after an idle unload. Nothing on the voice turn's path may depend on the embedder.
- **CPU, not memory.** The 2026-12-03 session ran in Low Power Mode. The baseline records power and thermal state, so a throttled CPU is not mistaken for memory pressure.

### Baseline, measured 2026-12-04 (capture `~/.jarvis/footprint/20261204-135415.jsonl`)
One boot and 10.7 minutes of use, on main `121c802f53` (before GC timing merged, so it holds no collection records), with VS Code (9.3 GB), Chrome (7.7 GB) and node (3.2 GB) open and Low Power Mode on throughout. A worst-case Mac, so some of what follows is the other apps, not JARVIS.
- **JARVIS at its peak: 9.27 GB** across its processes; the kernel alone **3.2 GB** (mean 2.6 GB).
- **What each boot stage added** (all JARVIS processes, at the first reading after the stage began):

  | Stage | Change | Total |
  |---|---|---|
  | Native HUD | +738 MB | 1.33 GB |
  | Preflight | +1,184 MB (given back by the end of Resources) | 2.51 GB |
  | Trinity | +1,556 MB | 2.98 GB |
  | Enterprise services | +380 MB | 3.36 GB |
  | **AGI OS** | **+3,588 MB**, then **−3,422 MB** about 2 s later | **6.94 GB** |
  | Boot complete | | 3.58 GB |

  The AGI OS stage builds about 3.5 GB and frees it at once: the clearest K5 target.
- **Mapped into the kernel:** torch, transformers, sklearn, librosa/numba, onnxruntime, sentencepiece, scipy, SQLAlchemy and model weights. O+V maps transformers and onnxruntime. The reactor child maps torch.
- **The Mac:** under memory pressure in 97% of readings, reaching critical; swap 11.9 GB at most; page-ins up to 41,000/s; compressor 7.5 GB; load average up to 204.
- **The kernel's loop stalled 9 times:** worst 5.64 s, median 2.08 s. None was caught mid-collection.
- **Started under the kernel, not yet in this design:** Docker's command-line plugins (`docker-scout` with page-ins to 2,579/s, `docker-buildx`, `docker-mcp`, `docker-offload` and others), `gcloud.py` at 650 ms of CPU per second, `swift-frontend` compiling during boot, and `system_profiler`. What launches each is to be traced. The Docker processes have a first lead [read]: the one daemon probe (`container_runtime.daemon_responsive`) runs `docker info`, and the Docker CLI answers `info` by running every installed CLI plugin to list it, a dozen helper binaries per probe. A probe of the daemon's own socket (`/_ping`) asks the same question and starts nothing.
- **First token:** DeepSeek Flash median 0.63 s (22 calls); Claude Haiku 0.32 s (5); flint 45.5 s on its one call. Paid calls cost about $0.015 in all.
- **Not in this capture:** collection times (the checkout predated GC timing; the second capture runs on current main) and long idle stretches.

**What importing each library alone adds** (resident MB, a fresh process with the JARVIS venv, 2026-12-04, while the Mac was under pressure, so approximate). K1 puts these in the policy as the starting costs and learns the real ones from each load:

| Module | MB | Module | MB |
|---|---|---|---|
| transformers (pulls torch) | 177 | `voice_unlock.ml.quantized_models` (sklearn, scipy, onnxruntime) | 207 |
| torch / `safetensors.torch` | 156 | `backend.neural_mesh.agents.agent_initializer` | 175 |
| sklearn (pulls scipy) | 140 | `backend.system` | 64 |
| sqlalchemy | 25 | aiohttp | 22 |
| onnxruntime | 20 | scipy, numpy, asyncpg | 11–13 |

These are import costs only. A model's weights cost more, and are loaded later by the code that uses them.

### Second capture, measured 2026-12-06 (capture `~/.jarvis/memory/observer/sovereign-20261206-110238-80192-1.jsonl`)
One boot and 13.8 minutes of use on main `60e68b07af`, after ratchetfix, K2, K6, the dead classes, K3, K8, K1 and the observer (#71243–#71250). The observer started itself in the kernel's first second and ended "stopped": 1,619 samples, nothing left running, no faults. Same worst-case Mac as the baseline: VS Code (8.2 GB), Chrome (5.4 GB) and node (3.2 GB) open, Low Power Mode on throughout. **No idle stretch** (use ran up to the stop), so K2 and K3 are not measured yet.

| | Baseline (12-04) | Second capture (12-06) |
|---|---|---|
| JARVIS total peak | 9.27 GB | **6.56 GB** |
| Kernel peak | 3.2 GB | **3.84 GB** (higher) |
| AGI OS stage | +3,588 MB, freed ~2 s later | **about +70 MB**: the spike is gone |
| Total at boot complete | 3.58 GB | 3.62 GB (boot 73 s) |
| Readings under memory pressure | 97% | 98% |
| Swap at most | 11.9 GB | 11.6 GB |
| Loop stalls | 9, worst 5.64 s, median 2.08 s | **49, worst 7.83 s, median 0.52 s** |

- **What each boot stage added** (all JARVIS processes, first reading after the stage's log marker; stage markers are not yet in the capture, so joined by time): HUD 1.26 GB → Preflight 1.26 → Resources 1.33 → Backend 1.47 → Intelligence 1.60 → **Trinity 2.92** → Enterprise 3.51 → Frontend 3.58 → complete 3.62 GB.
- **The kernel grows 984 MB in one step at 11:03:12**, inside the Intelligence stage, as the UAE intelligence stack loads a SentenceTransformer model (`all-MiniLM-L6-v2`). It keeps growing in use: 2.89 GB at boot complete, 3.4 GB by 11:10, 3.84 GB at shutdown. The next K5 target.
- **The worst stall is a garbage collection, now measured (RC9 confirmed).** The 7.83 s stall at 11:14:16 was one generation-2 collection of 6.72 s in the kernel (the stall dump records it). Earlier generation-2 collections took 0.37 s and 0.93 s during boot.
- **K1 at work:** the memory authority refused the O+V sibling's 1,237 MB at boot (not enough headroom) and admitted it at 11:06 when memory allowed. Ten load costs were learned. **A bug:** every write of `load_costs.json` used one fixed temporary name, so two loads finishing together collided; one write failed (`backend.system`), and several stored costs read 0.0 (measured in a process where the module was already loaded).
- **K3:** hot reload off; no file polling. **K6:** no recurring loop reported repeated failures.
- **The observer's own cost:** 12 MB, about 4 ms of CPU per second, no child processes.
- **Still started under the kernel, unchanged:** Docker's CLI plugins (`docker-scout` up to 5,514 page-ins/s, `docker-buildx`, `docker-mcp`, `docker-offload`, `docker-agent`, `docker-model`), `gcloud.py` at 803 ms of CPU per second although the GCP project's billing is disabled, and `swift` compiling during the session (684 ms/s, 4,610 page-ins/s).
- **Next (operator, 2026-12-06):** PR 1, one serialized atomic JSON update in StateDirs and a floor on learned costs; PR 2, the Docker socket probe, `gcloud` gated on the GCP account state, and no `swift` builds in a live session; then Phase A: K7 with boot-stage markers, K5 step 1 on the Intelligence stage, and GC hardening (`gc.freeze()` after boot, generation-2 collections in quiet windows). Capture 3 includes a 10-minute idle stretch.

### Third capture, measured 2026-12-06 evening (capture `~/.jarvis/memory/observer/sovereign-20261206-190537-58491-1.jsonl`)
One boot and 40.0 minutes on main `1aca42e6a3`, after the cost store (#71254), the three storm fixes (#71255–#71257), the freeze (#71258), K7 with stage markers (#71259, #71261), K5 step 1 (#71260) and the spawn hook (#71262). 4,694 samples, ended "stopped". Same Mac as before: VS Code (9.6 GB), Chrome (5.6 GB), node (3.3 GB), Low Power Mode on throughout. Active use 19:05–19:36 (24 voice turns, one O+V goal), then 8.5 minutes untouched (19:36:30–19:45:03). The kernel ended on a SIGHUP sent by a process, not on Ctrl-C; the sender is not known.

| | Baseline (12-04) | Second capture | Third capture |
|---|---|---|---|
| JARVIS total peak | 9.27 GB | 6.56 GB | **8.40 GB** |
| Kernel peak | 3.2 GB | 3.84 GB | 3.85 GB |
| O+V engine peak | — | — | **3.18 GB** |
| Kernel at boot complete | — | 2.89 GB (boot 73 s) | 2.86 GB (boot 93 s) |
| Kernel loop stalls | 9, worst 5.64 s | 49 in 13.8 min, worst 7.83 s | 107 in 40 min, worst 3.22 s, 69 s in all |
| Worst kernel generation-2 pause | not measured | 6.72 s | 3.38 s |
| Docker, `gcloud`, `swift` storms | yes | yes | **none** |
| Readings under memory pressure | 97% | 98% | 97% |
| Swap at most | 11.9 GB | 11.6 GB | 13.2 GB |

- **Boot stages (kernel, from the markers):** two_tier **+1,171 MB**, initializing +654, backend +282, intelligence +193, preflight +119, every other stage under 65 MB. After "complete" the kernel grew another 948 MB in use.
- **The embedder moved, it did not shrink.** MiniLM now loads "on first use", and first use is 41 s into boot inside two_tier: the kernel went from 1,669 MB to 2,628 MB between 19:06:17 and 19:06:20 as it loaded. Intelligence fell from 984 MB to 193 MB only because the load left that stage. K5 step 1 for this model is not finished until nothing at boot asks for it.
- **The freeze ran and is not enough.** `gc.freeze()` took 1,192,448 objects out of reach at 19:07:10. After it the kernel still ran 16 generation-2 collections, 19.6 s in all, worst 3.38 s; pauses of 200 ms or more overlap 38% of kernel stall time.
- **O+V's engine never freezes and collects constantly.** The freeze is called only from the kernel's boot. The engine ran **103 generation-2 collections, 122.8 s in all, worst 6.29 s**, and reported 108 main-thread stalls.
- **Idle is not idle (K2/K3 are not the whole of RC8).** In the untouched 8.5 minutes the kernel used a median 744 ms of CPU per second (590 while active) and 1,215 wakeups per second; the engine 641 ms/s; the cockpit 469 ms/s; audiod 245 ms/s. The engine ran 29 generation-2 collections in that window (55.1 s) and grew from 2.28 GB to 3.12 GB with nobody asking it for anything. The kernel stalled 8 times, worst 2.60 s (a 2.64 s generation-2 collection at 19:44:17).
- **What drove O+V from 1.3 GB to 3.2 GB.** Not 19:30 as first read: it began at 19:35:06, three seconds after the operator's goal was accepted. In the next two minutes the engine loaded fastembed (`bge-small-en-v1.5`) twice, the model registry, the model lifecycle manager and selector, langfuse (4.97 s import) and built the semantic index; +1.2 GB by 19:37:25, and it kept growing while idle. A second embedder family in a second process (RC6).
- **Blocking calls seen on the kernel loop** (stall dumps, seconds): `desktop_watch` 2.11 and 0.82, `native_build.stamped` 1.51 (inside a collection), `ghost_persistence_manager` 0.80, `discord_gateway.pick_gates_channel` 0.74, imports in `lean_loop` 0.67, `cv2` 0.57 and `mac_voice_loop._deposit` 0.53, the logging lock 0.54, `gcp_vm_manager._publish_vm_state` 0.53, `preference_files.memory_files` 0.53. Six dumps found the loop idle in its selector (paging, or a collection on another thread).
- **On O+V's loop:** an import 5.09 s, the logging lock in `control_plane_watchdog` twice, `dw_surface_health` read and write, `file_watch._nearest_existing` and `feedback_engine` stat calls, a YAML parse 1.8 s.
- **Voice.** 24 turns: 20 answered, 3 interrupted, 1 asked again. First sound median 2.9 s, worst 7.0 s. "What time is it" took 7.5 s at 19:09: 5.1 s for transcription to deliver words, 3.0 s in the fast brain, 1.6 s in routing, in the minute the engine was starting (load 20–40). In the same minute J-Prime's health check timed out once (recovered in 20 s), the hybrid backend's breaker opened twice, and `OvSibling.on_pressure` overran 2 s and was skipped. "One second." was spoken on at least 7 turns: one fixed string (`progress_feedback.hedge_cue`).
- **Storm fixes hold.** No Docker plugin, `gcloud` or `swift` process under the kernel. The GCP account state warned once at boot and once at its recheck.
- **38 "Critical RAM pressure" warnings** from `model_lifecycle_manager`, each listing no loaded models: a judge with nothing it can act on (RC6, one verdict).

**Four questions answered from the logs (read-only):**
1. **The docstring goal and Claude.** A goal typed in the cockpit is routed `immediate` (`high_urgency_immediate_source:operator_chat`). That route forbids DoubleWord's batch slot, so the primary was local J-Prime (`qwen_coder`), which returned no tokens in 7.2 s; the fallback was Claude: five calls, $0.2469. Then proactive mode ("watch: narrates only") vetoed the candidate and the op ended `no_op_mode_veto`. The veto is evaluated after GENERATE (`orchestrator.py`, the `no_op_mode_veto` block), so the money was spent on work that could never be admitted. The op also waited 1 min 49 s between acceptance and routing. The cockpit's footer showed $0.00/$0.60 throughout.
2. **`quarantined 2584`.** Files in `.jarvis/quarantine/`: APPLIED ops replayed at boot that lacked provenance (`boot_recovery_missing_provenance`). 2,519 of them date from June and July 2026, 65 from 2026-12-02; none from this session. An old backlog shown as if it were current state.
3. **One promise finding against seven audit warnings.** The seven warnings are single turns of this session (a reply that promised something ongoing after `look_at_screen`, `web_research`, `operate_app`, `remember_fact`). The promise sense reports a kind only when it recurs in at least two sessions (`min_sessions: 2`, `min_recurrence: 2`) and polls every 1,800 s, so it showed the one kind that had recurred ("ran nothing": 3 times in 2 runs). Working as declared; the delay is the polling, which the event-driven senses work removes.
4. **"Not an intake source".** `sense_registry.intake_refuses` compares each sense's source with `intent_envelope._VALID_SOURCES`; `vision_sense` and `promise_sense` are not in it. In `observe` this changes nothing; in `propose` their findings would be refused. It must be closed before `senses.mode: propose`.

**Also seen:** a false "stale ov binary" warning (the path compared as text, `jarvis` against `JARVIS`, one folder on this volume).

**Idle audit (read-only, from this capture's logs).** In the untouched window all JARVIS processes together used a mean 2.84 CPU-seconds per second: kernel 727 ms/s, O+V engine 707, cockpit 430, an engine child 361, audiod 259, the backend server 246.
- **O+V engine and its child (1,068 ms/s, +840 MB): explained.** The operator's goal initialised the Oracle at 19:37:07; its cache held "1 nodes, 0 edges", so at 19:38:16 an "incremental update" began that re-indexed the repository file by file through the AST worker process (pid 63322, 370 ms/s): 3,760 files parsed between 19:38 and the exit at 19:45, still running. The graph built in memory is the growth. It also walked a second checkout (`~/Documents/repos/JARVIS-AI-Agent`). Root causes: an empty graph cache treated as valid, an index with no budget or idle rule, and a root list that reaches outside the repository.
- **Kernel (727 ms/s): not attributable from tonight's evidence.** The log has 253 lines for the window and the two idle stall dumps show 81 threads, 48 of them pool workers. Candidates seen: 18 pieces of ambient speech each put through speaker verification (the room was not silent), the ScreenCaptureKit stream thread still alive with nobody watching, the dashboard's render and probe loops, the console key poll, the process-cleanup monitor, heartbeats. Which of them costs what needs per-thread CPU, which the observer does not record yet.
- **Cockpit (430 ms/s): not attributable either.** The code redraws on `invalidate()` and a prompt-toolkit refresh interval; the capture has no reading inside the cockpit.
- **Instrument needed first:** per-thread CPU by thread name in the observer (Python thread names joined to native thread ids), sampled in an idle window, for the kernel and the cockpit. Then the fixes go where the numbers point.

**Order locked by the operator (2026-12-06):** (1) one `GcGovernor` for the kernel and the engine: collect then freeze at handoff in both, thresholds in policy, generation-2 only in quiet windows and at phase seams, an emergency ceiling; (2) O+V money and state: every mode veto before any paid call, the cheap lane for light goals, the footer on the one cost tracker, `samefile` for the binary check, the quarantine backlog, the two senses' intake sources; (3) "the loop only decides" in both processes, with a test-time purity guard; (4) organic acknowledgements and a Tier-0 local reflex path; then Wave 2: O+V standby at 0 MB, one verdict (`sovereign_state.json`), and the embedder out of boot.

---

# Part II — Root causes and the target architecture (2026-12-04, main 3fc98ff793)

Part I says what the Memory Sovereign does. This part says why JARVIS lags on a 16 GB M1, in nine root causes, and gives the architecture that removes each one. Where this part conflicts with Part I, this part wins.

**How sure each claim is.** Three kinds of evidence are used, and each claim is marked:
- **[measured]** — observed in the 2026-12-03 live session or measured on this Mac.
- **[read]** — found by reading source in the five-senses audit of 2026-12-04. Nothing was run; each item is re-verified against the code before a PR builds on it.
- **[inferred]** — my reasoning from how macOS and CPython work. It is tested in the baseline capture before anything is built on it.

**Standing mandates for every PR in this part:** root cause only; every bound in `brain_selection_policy.yaml` (none in code); build on the existing seams named under each cause; each PR carries behavioural and adversarial tests, mutants, and a strict comparison.

## 1. The nine root causes

### RC1 — Nothing owns a resource's lifetime
- **What happens.** A stream, a model or a helper process starts on first use and nothing is responsible for stopping it.
- **Evidence.**
  - [read] `vision_activator.py` starts the main-display stream on the first look; nothing in the kernel calls its `shutdown`. It copies and hashes every changed frame for the rest of the session.
  - [read] The speaker model is re-touched every 20 s by `voice_unlock/model_pinning.py` so that it never goes cold.
  - [measured] O+V held 410–989 MB while idle.
  - [read] 24 sensors start at boot whether or not anything consumes them.
- **Why it hurts on this Mac.** An idle resource is only cheap if it is left alone, because macOS can then compress it or page it out. A resource that is kept warm, or that keeps producing data nobody reads, can never be reclaimed.
- **Why it happened.** JARVIS grew slice by slice. Each slice had to make something work on first use. None had to make it stop.
- **Root fix: leases.** Nothing runs unless a reader currently holds it.
  - One lease primitive: acquire, release, a reader count, and a linger before stop.
  - Every stream, model and helper process is started only through a lease.
  - A lease that is not released by its holder is released by the holder's task ending (structured, not by timeout guess).
  - The linger and the per-resource idle bound are policy values, learned from use (see §4, adaptation).
- **Build on (DRY).** `ghost_sight.watching` already implements reader count plus linger for the ghost display. It becomes the one lease primitive; `VisionActivator`, the speaker model, the embedder and the hands helpers move onto it. No second implementation.
- **Edge cases.**
  - A reader crashes while holding a lease → the lease is tied to the reader's task and process, so it ends with them.
  - Start/stop flapping at the linger boundary → asymmetric hysteresis, the same rule as Tier 3 in Part I.
  - Tier 0 (the voice path) holds a standing lease that pressure cannot revoke.
  - A resource whose cold start is slow (a model) → its restart cost is a declared, measured figure, and the lease's linger is derived from it, so an expensive resource lingers longer than a cheap one.

### RC2 — Heavy data crosses into Python by copy
- **What happens.** Frames and audio are handed to Python whole, whether or not anything will look at them.
- **Evidence.**
  - [read] `frame_pipeline.py:411` takes a full RGB copy of every committed frame. A 2560×1600 frame is about 16 MB raw and 12 MB as RGB; capture defaults to 60 frames a second.
  - [read] `_frame_queue` pins up to ten full frames per stream and has no consumer outside tests.
  - [read] On a look, a frame goes numpy → PIL → JPEG → base64; for text recognition, numpy → PNG → a pyobjc image.
  - [read] An utterance's audio is copied about four times between the socket and the WAV it becomes.
- **Why it hurts.** Buffers this large are returned to macOS when freed, so this is not a leak. The cost is churn: each copy faults in and zeroes fresh pages, evicts cache, and gives the memory compressor work, many times a second. The pinned queue is a plain hold of about 120 MB per stream.
- **Root fix: facts cross, bytes stay.**
  - The native side answers questions: "what changed since sequence N, and where", "what text is in this region", "is this the owner's voice".
  - Python receives the answer. It receives pixels or audio only when it asks for one specific frame or utterance, as a view onto shared memory where the consumer allows it, and never on the event loop.
  - Encoding for a model (JPEG) and text recognition happen natively, straight from the ring.
- **Build on (DRY).** The shared-memory ring (`shm_frame_bridge.h`) already has `changes_since`. The capture extension (`fast_capture_stream.mm`) is the one native sight seam; recognition and encode are added there, not in a new bridge.
- **Edge cases.**
  - The ring overwrites a slot while Python reads it → the ring's existing seqlock is honoured; a torn read is retried, never returned.
  - A reader slower than capture → it gets the newest frame and a count of what it skipped; nothing queues.
  - Privacy: the mask and redaction gates (`frame_gate`, `ghost_observation`, the policy mask gate of PR 2-5) still run before any text or pixel leaves the native side's boundary. Moving work native never moves it past a gate.
  - Multiple displays and resolution changes → the ring is re-created through the lease, and readers see a generation change, not stale geometry.

### RC3 — One thread carries real-time and heavy work
- **What happens.** The kernel's event loop carries the voice turn and also image compression, redaction, and file work. One slow call stalls every task.
- **Evidence.**
  - [measured] Loop freezes of 9.31 s and 9.45 s; the captured stack was memory redaction (fixed in #71236).
  - [read] `GhostEyes.look` runs image conversion, JPEG encode and base64 on the loop.
  - [read] Open after #71236: the watchdog's own snapshot logging (about 3.5 s, twice) and blocking file calls in `provider_liquidity_ledger`, `feedback_engine` and `oracle_adapter`.
  - [read] If the Rust audio core fails to load, audio conversion silently falls back to 37 ms of pure Python on the loop per utterance.
- **The nuance that matters.** CPython runs one thread of Python code at a time. Moving work to a thread helps only when that work is native code that releases the lock (image encode, file I/O, numpy). Pure-Python work on a thread still competes with the loop for the same lock. For pure-Python work the real fixes are a better algorithm, native code, or another process.
- **Root fix: three planes.**
  - **Real-time plane** — native. Audio, capture, recognition, the governor. It never waits on Python.
  - **Control plane** — the Python event loop. It decides and routes. Nothing on it may run longer than the policy loop-turn bound.
  - **Batch plane** — separate processes at background priority: O+V, indexing, sense back-scans.
- **Enforcement.** A structural test fails any blocking call reachable from loop code, and a runtime bound fails a turn that exceeds the policy loop-turn bound in tests.
- **Build on (DRY).** `call_off_loop` / `settled_reader.off_loop` (bounded workers, #71236) is the one offload seam. `tests/governance/test_event_loop_purity.py` is the one structural test, extended to the kernel. `StallSampler` is the one runtime witness.
- **Edge cases.**
  - A missing native component must fail loudly at boot and say what is slower, never fall back silently.
  - Offload workers are bounded by policy, so moving work off the loop cannot peg every core.
  - Cancellation: a cancelled offloaded job keeps its slot until its thread ends (already the rule in #71236), so the bound is real.

### RC4 — Nothing enforces a cost
- **What happens.** No test fails when a feature adds hundreds of megabytes or a 60 Hz loop. The system only grows, and fixes do not stay fixed.
- **Evidence.** [measured] Four judges of memory disagreed in one session (`elevated`, `memory_ok:thrash=healthy`, `Critical RAM pressure: 85.2%`), and none stopped anything.
- **Root fix: declared budgets, enforced twice.**
  - Each component declares its footprint, CPU share and loop-turn budget in `memory_sovereign.ladder` (Part I).
  - At runtime the governor holds the component to it.
  - At merge, a test measures the component against its budget and fails the PR on a regression.
  - Budgets start from the baseline capture and are tightened from measured use, never typed in from a guess.
- **Build on (DRY).** `footprint_watch.py` is the one measuring tool; the phase-gated merge bars of Part I are the one bar. No second meter.
- **Edge cases.** A budget measured on a quiet Mac must hold on a busy one: the bars are stated in things JARVIS controls (its own footprint, page-ins attributed to its processes, its loop lag), per lock 9 of Part I.

### RC5 — One giant process
- **What happens.** The kernel is one interpreter with one heap and one lock. Everything inside shares a fate: one stall, one leak, one crash.
- **Evidence.** [measured] Importing the kernel module loads 816 modules in 1.3 s before boot does anything. [inferred] It is the largest JARVIS process; the baseline sizes it.
- **Why it blocks the rest.** You cannot stop part of a process. Shedding (Part I, lock 1) needs heavy state to live where it can be stopped.
- **Root fix: small stoppable services.** Heavy, rarely used, or pressure-sheddable state moves out of the kernel into small JARVIS-owned processes, each under a lease (RC1) and a budget (RC4): the one embedder, the Oracle and vector stores, the one hands helper.
- **Build on (DRY).** `owned_process` is the one registry and watchdog for child processes; the `ov_sibling` lifecycle record and kqueue file-follow (`burst_grant.json`, #71232) are the one supervision pattern. New services use both; none invents its own.
- **Edge cases.**
  - A service dies mid-request → callers get a typed "unavailable", retry through the lease (which restarts it), and degrade by policy; they never hang.
  - Version skew between the kernel and a service after an update → a handshake carries a protocol version; a mismatch restarts the service, never guesses.
  - Sockets are 0600 Unix sockets under the state directory, as Part I locks for the embedder.
  - Splitting adds processes, and each interpreter has a floor cost. A service is split out only when the baseline shows the saving exceeds that floor.

### RC6 — Several owners for one job
- **What happens.** The same job is done in more than one place, and the copies cost memory and disagree.
- **Evidence.**
  - [measured] Four memory judges disagreed.
  - [measured] The kernel and O+V each load numpy, fastembed and the embedding model.
  - [read] A suspected second speaker-model loader outside the facade (`comms/duplex/biometric_scorer.py:120`).
  - [read] `VisionCortex`, if enabled, starts a second main-display pipeline beside the activator's.
  - [read] Two desktop watchers: the Python helper and the daemon's `AppWatcher.swift`.
- **Root fix: one owner each, and a test that finds a second.** One governor verdict (`sovereign_state.json`), one embedder, one speaker model, one capture pipeline per display, one desktop watcher. The four memory judges become subscribers (Part I).
- **Enforcement.** A structural test asserts each of these has exactly one loader in the tree, so a second cannot be added quietly.
- **Build on (DRY).** `ecapa_facade.py` is the one speaker-model door; the lease primitive (RC1) is what makes "one pipeline per display" true by construction.

### RC7 — No priorities
- **What happens.** Everything runs at default priority, so background work competes equally with the voice turn.
- **Evidence.** [measured] O+V ran at 166 % CPU beside the kernel during the session. [measured] The session ran in Low Power Mode, which throttles the CPU.
- **Why it matters on an M1.** macOS places work marked background on the efficiency cores and keeps the performance cores for interactive work. It can only do that if the work is labelled.
- **Root fix: every process and worker declares a quality-of-service class.**
  - Real-time plane: the highest class (the audio daemon already runs its render path this way).
  - Control plane: interactive.
  - Batch plane (O+V, indexing, back-scans, offload workers doing batch work): background.
  - The class is part of each component's policy entry, beside its budget.
- **Adaptive part.** An owner-direct goal raises its own work to interactive for its duration and drops back after. The one predicate is `owner_first.is_owner_direct` (#71239).
- **Edge cases.**
  - Priority inversion: background work holding something the voice turn needs. No lock is shared across planes; planes exchange messages and files.
  - Low Power Mode and thermal pressure are read by the governor and shift the batch plane's admission, so a throttled CPU is never mistaken for memory pressure.

### RC8 — Polling keeps cold memory hot
- **What happens.** A timer loop wakes, touches its data, and sleeps. Under pressure each wake pages that data back in.
- **Evidence.** [read] Fixed timers in the audit: the 20 s model touch, a 1 s ping, the stall sampler's tick, sensor poll backstops, four sensors that poll by design. [inferred] This is how a full swap becomes a thrash: many small loops pulling their pages back, over and over.
- **Root fix: events first, and timers that stretch.**
  - A consumer wakes on an event (kqueue file-follow, a socket message, a wake fd), not on a clock.
  - Where a timer must remain (a heartbeat, a backstop), its period is a policy value that the governor stretches under pressure and when the Mac is idle.
- **Build on (DRY).** `adaptive_poll.until` is the one polling primitive; the kernel file-watch and the ring's wake fd are the existing event sources. The operator rule "no fixed sleeps for readiness" already covers this; it is extended from readiness to steady state.
- **Edge cases.** A stretched heartbeat must not read as a death: the staleness bound a subscriber uses (Part I, lock 7) is derived from the current period, not a constant.

### RC9 — The garbage collector walks the whole heap [inferred]
- **What may happen.** A full collection in CPython visits every container object in the process. In a kernel-sized heap that is partly swapped out, one collection can page in a large part of the process at once.
- **Why it is suspected.** [measured] The worst O+V stall (21.2 s) and 40 others found the main thread idle in its selector, which fits a process paging and not a blocking call. This is not proof.
- **Test first.** The baseline records collection times and page-ins around them (`gc.callbacks`), in the kernel and in O+V.
- **Fix if confirmed.** Freeze the boot-time heap out of collection after boot (`gc.freeze`), and set the full-collection threshold from policy. Both are one call each at one seam.
- **If not confirmed.** This cause is struck from the list and the unexplained stalls stay open, with the all-thread capture of #71236 as the instrument.

### Not a root cause: the network floor
With cloud brains, a voice turn cannot be faster than the provider's first token. This is measured separately in the baseline so memory work is not blamed for it. It is reduced, not removed, by warm connections, streaming speech as tokens arrive, and prompt caching.

## 2. The architecture today

```
 16 GB M1    Chrome 4.7 GB · VS Code 2.1 GB · Claude Code 0.9 GB · macOS 3–4 GB   [measured]
 ───────────────────────────────────────────────────────────────────────────────────────

  NATIVE (works well)                     PYTHON KERNEL — one process, one thread of
 ┌───────────────────────┐                Python at a time                         [RC5]
 │ jarvis-audiod (Swift) │  utterance   ┌──────────────────────────────────────────────┐
 │ mic · VAD · STT ·     │─(copied 4×)─▶│ ONE EVENT LOOP                          [RC3] │
 │ turn detect · playback│              │ voice turn · cockpit · routing               │
 └───────────────────────┘              │ + JPEG encode, image convert   ← stalls it   │
                                        │ + blocking file calls          ← stalls it   │
 ┌───────────────────────┐ EVERY frame  │                                              │
 │ screen capture (ObjC) │─copied whole▶│ frame_pipeline                          [RC2] │
 │ shared-memory ring    │ up to 60/s   │  · 12 MB copy per changed frame              │
 │ knows "what changed"  │ (unused)     │  · 10 stale frames pinned, nobody reads      │
 └───────────────────────┘              │                                              │
                                        │ main-display stream: never released     [RC1] │
                                        │ speaker model on PyTorch, kept warm     [RC1] │
                                        │ 4 memory judges that disagree           [RC6] │
                                        │ timer loops waking cold memory          [RC8] │
                                        │ collector walks the whole heap          [RC9] │
                                        └───────────────┬──────────────────────────────┘
                                                        │ same priority as everything [RC7]
       ┌──────────────────────┐          ┌──────────────▼───────────────┐
       │ 2 Python helpers     │          │ O+V (Python, own process)    │
       │ (clicks, desktop     │          │ 410–989 MB while idle  [RC1] │
       │  watch)        [RC6] │          │ own embedder copy      [RC6] │
       └──────────────────────┘          │ 166 % CPU beside voice [RC7] │
                                         └──────────────────────────────┘

 No budget and no failing test when any of this grows                              [RC4]
 Result [measured]: swap 7.2 / 8 GB · loop freezes to 9 s · 2-minute context builds
```

## 3. The target architecture

```
 16 GB M1    operator's apps: observed only, never touched (the governor may suggest)
 ───────────────────────────────────────────────────────────────────────────────────────

  REAL-TIME PLANE — native, never waits on Python                       QoS: highest
 ┌────────────────────────────────┐   ┌────────────────────────────────┐
 │ jarvis-audiod (Swift)          │   │ capture + sight (ObjC / Swift) │
 │ mic · VAD · STT · turn detect  │   │ frames stay in shared memory   │
 │ + speaker check (Core ML)      │   │ + text recognition and JPEG    │
 │   → PyTorch leaves the kernel  │   │   natively, behind the gates   │
 └───────────────┬────────────────┘   └───────────────┬────────────────┘
        facts: "owner's voice", words          facts: "region changed", text
                 │                             pixels only on request, one frame
 ┌───────────────▼─────────────────────────────────────▼──────────────┐
 │ CONTROL PLANE — Python kernel                      QoS: interactive │
 │ the loop decides and routes; nothing over the policy turn bound    │
 │ leases: a stream, model or helper runs only while a reader holds it│
 │ pure compute in Rust extensions that release the lock              │
 │ boot heap frozen out of collection (if RC9 confirms) · events      │
 └───────┬───────────────────────────────┬────────────────────────────┘
         │                               │
 ┌───────▼──────────────┐   ┌────────────▼─────────────────────────────┐
 │ STOPPABLE SERVICES   │   │ BATCH PLANE                QoS: background│
 │ · ONE embedder       │   │ O+V: 0 MB on standby; wakes on a sense   │
 │   (unloads when idle)│   │      finding or the owner's goal         │
 │ · Oracle / vectors   │   │ indexing · sense back-scans              │
 │   (memory-mapped)    │   │ runs on the efficiency cores             │
 │ · ONE hands helper   │   └──────────────────────────────────────────┘
 └──────────────────────┘
         ▲                               ▲
 ┌───────┴───────────────────────────────┴────────────────────────────┐
 │ MEMORY SOVEREIGN — Swift governor, the ONE authority               │
 │ reads pressure, pages, swap, per-process footprint, power, thermal │
 │ publishes ONE verdict (sovereign_state.json, heartbeat)            │
 │ ladder: Tier 0 never shed → shed 1 → pause 2 → standby 3           │
 │ acts before swap fills · signals JARVIS-owned processes only       │
 └────────────────────────────────────────────────────────────────────┘

 Budgets and QoS per component in policy · a PR fails on a footprint or loop-lag regression
```

## 4. What makes it adaptive, not fixed
Nothing below is a constant in code. Each is a policy entry whose starting value comes from the baseline and whose running value is learned.

| Quantity | Learned from | Used for |
|---|---|---|
| A component's footprint (p50, p95) | the governor's readings | budgets, the wake forecast, shed order |
| A resource's restart cost | measured cold starts | how long its lease lingers |
| How often a resource is re-acquired soon after release | lease history | lengthening or shortening the linger |
| What the Mac looks like before a paging storm | pressure, compressor growth, page-ins | shedding seconds before, not after |
| Which shed bought the most memory for the least disruption | every shed and restore (structure only) | the order the ladder works in |
| Timer periods | pressure and idleness | stretching wakeups (RC8) |
| A task's memory and money cost together | the allocator (#71237) and the governor | admitting work only when both budgets fit |

Learning is bounded: every learned value has policy limits it cannot leave, a cold-start prior, and a reset. A learned value that would loosen a safety bound is ignored. Like O+V's autonomy, the governor earns the authority to act earlier from measured results.

## 5. Which language for which layer

| Layer | Language | Why | Existing seam |
|---|---|---|---|
| Sensing that touches macOS: audio, capture, speaker and text recognition, clicks, the governor | **Swift**, plus the existing Objective-C++ capture extension | direct access to Apple's frameworks, real threads, QoS classes, no collector pauses | `jarvis-audiod`, `fast_capture_stream.mm`, `AppWatcher.swift` |
| Pixel and signal maths | **Apple's libraries** (Accelerate, vImage, Vision, Core ML), called from Swift | already vectorised; Core ML can run on the Neural Engine, off the CPU | the daemon's Core ML models |
| Pure computation inside Python: matching, hashing, parsing, vector search | **Rust** extensions that release the lock | many times faster in-process, no new daemon | `jarvis_dsp_core` |
| Deciding, routing, policy, memory, cloud calls, O+V | **Python** | it waits on the network; a faster language gains nothing | the kernel, O+V |
| Data at rest: vectors, ledgers | **flat memory-mapped files** | macOS can drop and reload them without swap | Part I, Tier 1 |

Rules for choosing:
- A stage moves to Swift only if it is always on, handles every frame or audio chunk, or must keep working while Python is stalled.
- A function moves to Rust only if a profile shows it is still hot after its algorithm is right (#71236 cut redaction from 540 ms to 118 ms with no new language).
- No other language is added. The free-threaded CPython build is an experiment for later, not a dependency, because the Apple bindings JARVIS relies on are not proven on it.
- Swift, not Rust, for the governor and capture path (Part I lock, unchanged).

## 6. Build order
Each line is its own PR series with tests, mutants and a comparison.

**Baseline (operator run, before any of this).** `footprint_watch.py` from before boot, plus:
- per-process footprint by boot stage, for the kernel and O+V;
- collection times and page-ins around them (RC9);
- loop lag for both loops; time to first token per provider;
- power and thermal state; the helpers' resident size; the speaker model's real size;
- the embedder's cold load; whether `madvise` changes anything on this Mac.

**Phase A — Python, from the baseline's numbers.**
1. The lease primitive, extracted from `ghost_sight.watching`; `VisionActivator` moved onto it (RC1).
2. No per-frame copies: change detection from the ring, the dead queue removed, the capture rate a policy value (RC2).
3. The loop only decides: JPEG encode and the remaining blocking calls off the loop; the purity test extended to the kernel; a loud failure when the Rust audio core is missing (RC3).
4. Budgets and QoS classes in policy, with the merge test (RC4, RC7).
5. One owner each: the four memory judges subscribe to one verdict; one embedder service; the structural "one loader" test (RC6).
6. Events and stretching timers (RC8); the collector change if the baseline confirms RC9.
7. O+V standby at safe points (Part I locks 4–6).

**Phase B — Swift.**
1. The governor daemon: readings, the one verdict, the ladder, native action on JARVIS-owned processes.
2. Speaker verification as Core ML inside `jarvis-audiod`; voice unlock is kept, and PyTorch leaves the kernel.
3. Text recognition and JPEG straight from the frame ring, behind the same gates.
4. One Swift hands helper replacing the two Python ones, reusing `AppWatcher`.

**Phase C — prediction and learning** in the governor (§4).

## 7. Failure scenarios the design must survive
| Scenario | Required behaviour |
|---|---|
| The governor dies or its verdict goes stale | subscribers fall back to the conservative default; launchd restarts it; narrated (Part I lock 7) |
| Python is frozen during a storm | the governor acts natively on JARVIS-owned processes; nothing waits on Python |
| A stoppable service dies mid-request | typed "unavailable", restart through the lease, degrade by policy, never hang |
| The owner speaks while O+V is paused or on standby | the voice path is Tier 0 and unaffected; an owner goal sheds Tiers 1–2 and wakes O+V, or is told plainly what is needed |
| The Mac sleeps and wakes, or a display is added or removed | leases re-validate on wake; rings are re-created with a new generation; no stale geometry |
| The lid closes mid-operation | O+V reaches its safe point or is paused; holds are settled first |
| Swap is already full when JARVIS starts | the governor starts in the conservative state; batch work is not admitted until readings allow |
| Disk is nearly full | free disk is a governor input (swap needs disk); batch work that writes is held |
| A native component is missing or fails to load | a loud boot failure naming what is degraded; never a silent slow path |
| An update leaves the kernel and a service on different versions | handshake mismatch restarts the service |
| A learned value drifts somewhere unsafe | policy limits clamp it; a reset restores the prior |
| A test run happens beside a live session | the hermetic guard (PR-F1) and the "no heavy tests while live" rule keep it out of live state |

## 8. What this does not solve
- The operator's apps. JARVIS can become small and never stall itself; it cannot make Chrome smaller. The governor may only suggest.
- The network floor of a cloud voice turn.
- Anything the baseline contradicts: every **[read]** and **[inferred]** item above is re-checked before it is built on, and this document is corrected where the numbers disagree.

## 9. Decided by the operator (2026-12-05)
Both questions that were open here are now locked.

### Decision 1: the governor may stop JARVIS-owned processes itself
Yes, through a three-phase cooperative protocol, so the governor and the supervisor never fight over a process.
- **Scope.**
  - Only verified `owned_process` children that are not Tier 0.
  - Tier 0 stays locked in `protected_zones.yaml`.
  - The operator's apps (Chrome, VS Code, ...) stay suggest-only, forever.
- **Phase 1, announce.**
  - Before stopping a child, the governor writes `SHED_STANDBY` with an epoch to `StateDirs/sovereign_state.json`.
  - The supervisor's crash-recovery watchdog reads it and does not respawn that child, so there is no kill-and-respawn loop.
- **Phase 2, graceful stop.**
  - `SIGTERM`, then up to `policy.graceful_stop_s` for the child to flush its 0600 checkpoint and exit to 0 MB.
  - If O+V is mid-commit (an atomic git commit or rename), it gets a further `policy.commit_flush_grace_s`. That grace is skipped only when a critical Jetsam kill is imminent.
- **Phase 3, bounded force.**
  - `SIGKILL` only if the child is still running after the timeout.
  - The kill goes only to the process verified by `(pid, start_time_usec, kern_boottime)`, so a reused pid is never hit.
- **Re-admission.**
  - Only after `policy.readmit_hysteresis_mb` of headroom and `policy.min_dwell_s`, or on an explicit Tier-0 operator demand (a voice turn or `/goal` that needs it).
- **Not covered.** Part I lock 2 also allowed pausing (`SIGSTOP`/`SIGCONT`). This decision covers stopping only, so until the operator says otherwise, the governor stops and does not pause.

### Decision 2: all four heavy domains leave the kernel (K4 + K5 step 2)
- **Moving out, each as a lazily launched sibling process:**
  - **`backend_api`**: the FastAPI app on :8010. It can be recycled on its own, with no interruption to a voice turn.
  - **`ov_sibling`**: what is left of the in-kernel O+V daemon, folded into the existing sibling. Tier 3 standby is a 0 MB checkpoint.
  - **`consciousness_worker`**: dream and ML intelligence, on demand, 0 MB when idle.
  - **`training_worker`**: the Reactor handoff, strictly on demand, 0 MB when idle.
  - **`shared_embedder`**: the one `fastembed` service on a 0600 Unix socket, unloading to 0 MB when idle (`policy.embedder_idle_unload_s`).
- **One contract.** Every sibling is described by one `SiblingSpec` in `brain_selection_policy.yaml`: launch, readiness, checkpoint, standby and stop. There is no second process model.
- **What stays in `unified_supervisor.py`.** It becomes a micro-kernel: process orchestration, `ChildLedger` / `owned_process`, IPC routing, Tier-0 coordination and the Aegis bounds.
- **The fence.** A static AST import fence fails any import of `fastapi`, `uvicorn`, `scipy`, `pandas`, `pyarrow`, `sklearn` or `fastembed` into the kernel process.
- **The bar.** Recycling :8010 or shedding consciousness to 0 MB never interrupts an active voice turn or `jarvis-audiod`.

## 10. Kernel audit (2026-12-04): is `unified_supervisor.py` itself the defect?
A read-only audit of the kernel file. Everything here is **[read]**: nothing was run, sizes are quoted from code comments, and each item is re-verified before a PR builds on it.

**Verdict.** The file's size is not the cause. The kernel is the cause as a container: it loads the backend, the neural mesh, AGI OS, O+V's daemon and consciousness into one process on one loop (RC5).
- About 29,000 of its 98,618 lines (zones 4.9–4.20, 231 of 372 classes) are definitions that are off by default and never constructed.
- Its own always-on loops total under one wake per second, and none of its code was found blocking the loop in steady state.
- The cost is in what it imports and starts.

### Defects found
| # | Defect | Where | Root cause |
|---|---|---|---|
| K1 | **Prewarm contradicts the kernel's own memory rule.** The kernel skips torch and transformers under 20 GB ("~2GB RSS … cause memory emergency on 16GB hardware"), but `spawn_prewarm()` imports `safetensors.torch`, `transformers`, `scipy`, `sklearn`, `librosa` with no memory gate, and they stay loaded for the session. | `unified_supervisor.py:97432`, `:69121-69139`; `backend/core/prewarm.py:74-134` | RC6 (two owners of one decision), RC1 |
| K2 | **The dream engine's user-idle gate is always open.** The adapter reads `_last_activity_mono`, which the kernel never sets, so "seconds since the user was active" is always 9999 and dreaming is never held back by activity. | `:82854`; `consciousness/dream_engine.py:536` | RC7 (background work not yielding) |
| K3 | **Hot reload walks the repo every 10 s** (about 10,600 files, on by default) and its only callback logs the file names and does nothing else. If its offload fails it runs inline on the loop, silently. | `:56100`, `:55926-55962`, `:90840-90848`, `:56124` | RC8 |
| K4 | **The backend app runs inside the kernel process** on the kernel's loop (`JARVIS_IN_PROCESS` default true). | `:5101`, `:74167-74189` | RC5, RC3 |
| K5 | **Heavy subsystems start unconditionally or are switched on in `.env`:** neural mesh agents (cold import recorded at 12.9 s), AGI OS ("~4.6GB ML loading" per its comment), consciousness (four engines), the Ouroboros daemon. | `:70813-70820`, `:76091`, `:82794-82898`, `:71183`; `.env:409,431` | RC1, RC5 |
| K6 | **Monitor failures are invisible.** The kernel logger's `debug` is a no-op unless verbose, and fourteen periodic loops handle errors by logging at debug and retrying every tick. One per-turn hook drops a transcript silently on failure. | `:5695-5698`; e.g. `:56292`, `:60121`, `:69430` | RC4 |
| K7 | **One CPU reading shared by 31 call sites.** `psutil.cpu_percent(interval=None)` measures since the last call from anywhere, so each site corrupts the others' window; those readings scale timeouts. | 31 sites | RC6 |
| K8 | Small: an empty loop that wakes every 60 s (`_cost_optimizer_loop`); a log handler registered twice and not removed; a signal-handler task with no reference; a pressure loop with no `try`. | `:90828`, `:66999-67001`, `:54463`, `:63432` | hygiene |

### What this changes in the plan
- **RC5 is confirmed as the main structural cause,** and the first things to move out are named: the Ouroboros daemon with the governed loop, intake and iteration; consciousness; the training pipeline; the meta-cognitive engine.
- **RC1 gains its largest items:** neural mesh agents, the visual pipeline, the Cloud SQL proxy and the cloud managers load on first use, under a lease.
- **Phase A gains four small, high-value PRs ahead of the rest,** because each is a miswired gate, not a design change:
  1. K1 — one memory rule for boot: prewarm obeys the same under-20 GB decision as the kernel, read from one place.
  2. K2 — the idle gate reads a real activity source (the turn trace already records every turn).
  3. K3 — hot reload off unless a dev flag asks for it, and event-driven when on.
  4. K6 — loop error handlers log at warning, rate-limited, through one helper.
- **K7** becomes part of "one owner each" (RC6): one sampler, one cached reading, the same one the governor publishes.
- **The 29,000 default-off lines** are a maintenance and boot-parse cost, not a runtime one. Moving them out of the file is a cleanup, scheduled after Phase A.

### Not covered by the audit
The loops inside AGI OS, the neural mesh, O+V and the backend app (so the process's real always-on loop count is higher); about two thirds of the 5,307-line startup method; the 145 offload sites (executor saturation); and any measurement. The baseline capture sizes K1, K4 and K5.

## 11. Engineering standard for every PR in this design (operator, 2026-12-04)
The architecture above only delivers if the code that implements it is small, measured and proven. These rules apply to every line written or changed under this design, in Python, Swift, Objective-C++ and Rust.

### 11.1 Function size: no function over the policy limit (30 lines)
- **The rule.** No function or method is longer than `engineering.max_function_lines` in `brain_selection_policy.yaml`. The operator's value is 30. It counts executable lines: the signature, docstring, comments and blank lines are not counted.
- **Why it matters here.** Short functions are what make the rest of this design enforceable: a 30-line function can be read for blocking calls, given one budget, tested alone and mutated completely. The kernel's 5,307-line startup method is why two thirds of it could not be audited.
- **New code** meets the limit, with no exceptions list.
- **Existing code is ratcheted, not rewritten in one go.**
  - A baseline records every function over the limit today.
  - No function may be added to it, and no function on it may grow.
  - Any function a PR touches must leave at or under the limit, or the PR must shrink it and say why it could not finish.
  - The baseline can only get smaller. It is protected from edits by O+V in the same way as the other audit baselines.
- **Build on (DRY).** The existing audit ratchet (`audit_ratchet.py`, with its accepted floors and the `AuditDriftSensor`) is the one ratchet mechanism. Function length becomes one more instrument on it, not a new scanner. A regression becomes a finding O+V can pick up.
- **Edge cases.**
  - Splitting must not hide length: a function that only calls `_part1()`, `_part2()`, `_part3()` in order has not been simplified. Review and the cohesion rule below catch this.
  - Data is not logic: a literal table belongs in policy or a data file, not in a function body, so it never counts against the limit.
  - Generated code and vendored third-party code are outside the rule and are listed by path in policy.
  - Swift and Rust are measured with their own parsers under the same policy value.

### 11.2 One job per function, one owner per job
- A function does one thing, named by what it returns or guarantees.
- A module has one reason to change. A file that grows a second responsibility is split.
- Every decision has one owner (RC6). A second implementation of an existing seam fails review and, where a structural test exists, fails the build.
- No function mixes planes: it either decides (control plane) or does heavy work (offloaded or native), never both (RC3).

### 11.3 Performance is proven, not claimed
- **Measure before and after.** Every PR that claims a saving states the number on main and on the branch, taken with the same tool (`footprint_watch.py`, the stall sampler, or a counted-work test).
- **Complexity is stated and tested.** Any function on a hot path states its cost in its docstring (constant, linear, …) and has a test that proves it by counting work as the input doubles — counted in interpreter events or operations, not seconds, so it holds on a busy Mac (the pattern of `tests/core/test_redaction_linear_work.py`, #71236).
- **Hot paths allocate nothing they can reuse.** Per-frame, per-chunk and per-tick code reuses buffers, takes views instead of copies (RC2), and never builds a string or collection it will discard.
- **Nothing is computed twice.** A value several consumers need is computed once by its owner and published (the governor's reading, the one CPU sample of K7).
- **Nothing runs without a reader.** Work whose result nobody consumes is a defect, not an inefficiency (RC1; the dead frame queue; the hot-reload walk of K3).
- **Budgets are tests.** A component's footprint, CPU share and loop-turn bound are asserted at merge (RC4).

### 11.4 Correctness is proven the same way
- Behavioural and adversarial tests for every change; tests assert contracts, not implementation text.
- Every mutant killed, or named equivalent, or its code removed as redundant.
- A strict comparison against main, same order on both sides, with JARVIS stopped.
- Tests run under the hermetic and quiet-host guards (#71240): no test writes live state or plays audio.
- Failures are loud: no `except Exception: pass` on a periodic or per-turn path; an error is logged at a level that is actually emitted, rate-limited through one helper (K6), and never retried forever without diagnosis.

### 11.5 What "as fast as this Mac allows" means
The standard is not cleverness. It is that every cost is known, owned, bounded and necessary:
- every always-on path is native, event-driven and allocation-free in steady state;
- every Python path only decides, in functions small enough to prove it;
- every resource is held by a lease and released by its holder;
- every number is in policy, started from a measurement and tightened by what is learned;
- every regression fails a test before it reaches the Mac.

A change that is faster but unmeasured, or clever but unreadable, does not meet the standard.

### 11.6 What the function limit does not do
Shorter functions do not by themselves make code faster. In Python a call has a small cost, so splitting a tight inner loop into many tiny calls can make it slower. Where a measured hot loop needs to stay whole to be fast, it moves to native code (Swift or a Rust extension) under the same limit there; it is not exempted in Python.

## 12. The kernel defects K1–K8: root fixes (2026-12-04)
§10 lists what the kernel audit found. This section is the design for each fix. It follows the standing mandates (root cause only; every bound in policy; build on existing seams; resilient) and the engineering standard of §11.

**Verified by me in the code on 2026-12-04, beyond the audit's reading:** the under-20 GB skip and its comment (`unified_supervisor.py:69119-69141`); `safetensors.torch`, `transformers`, `scipy`, `sklearn`, `librosa` and the neural-mesh initializer in the prewarm list (`backend/core/prewarm.py:81-127`), gated only by `JARVIS_PREWARM_ENABLED`; the idle adapter returning 9999.0 (`:82850-82857`); the no-op `debug` (`:5695-5698`). The rest of §10 is still **[read]** and is re-verified by each PR.

### The verdict, restated
- **Size is not the cause.** About 29,000 of the kernel's 98,618 lines are definitions that are off by default and never constructed. They cost parse time, not runtime.
- **Its own code behaves.** Its always-on loops total under one wake per second, and none of its code was found blocking the loop in steady state.
- **It is the cause as a container.** The backend app, the neural mesh agents, AGI OS, O+V's daemon and the consciousness engines all run inside the one kernel process on one loop (RC5).

### K1 — One boot memory rule, obeyed by every loader
- **Root cause.** Two owners decide what a 16 GB Mac may load at boot, and they disagree (RC6). The kernel's phase-2 gate skips PyTorch and transformers under 20 GB. `spawn_prewarm()` imports the same family with no memory check. Each was written to solve a different problem (a memory emergency; imports stalling the loop), and neither knows about the other.
- **Root fix.** One question, asked in one place: "may this module be loaded on this machine now?"
  - The answer comes from the memory authority, not from a RAM constant: it reads the machine's class and the current headroom, and each heavy module family declares its cost in `memory_sovereign.ladder` (measured in the baseline, not taken from a comment).
  - Both the kernel's phase-2 gate and prewarm ask it. The `20 * 1024 ** 3` literal and the per-site environment checks are removed.
  - Prewarm's purpose is kept: a module that is allowed and will be needed is still imported off the loop before the loop reaches it. A module that is not allowed is not imported at all, and its first real use goes through a lease (RC1) that loads it off the loop.
- **Build on (DRY).** The memory authority's `would_admit` / headroom reading (#71232) is the one admission answer; `prewarm.prewarm_modules()` is the one list. No new gate module.
- **Adaptive.** A module family the baseline shows is used in most sessions is warmed; one that is rarely used is left to its lease. The split is learned from use, within policy limits (§4).
- **Edge cases.**
  - A denied module is imported later on the loop by accident → the purity test (RC3) fails any first import of a declared-heavy family from loop code.
  - Headroom changes during boot → the answer is asked per module family, not once.
  - The speaker model needs PyTorch until Phase B moves it to Core ML → it is declared Tier 0, holds a standing lease, and is the one admitted consumer of that family; this is stated, not hidden.
  - A machine with more memory behaves as before, by the same rule, with no separate code path.
- **Proof.** Footprint after boot on main and on the branch from the capture; a test that neither loader imports a family the authority denies.

### K2 — The idle gate reads a real fact
- **Root cause.** The dream engine asks the kernel "how long since the user was active?" through an adapter that reads `_last_activity_mono`, a field the kernel never sets. The adapter treats "unset" as "idle for 9999 seconds", so a missing wire reads as permission. That is fail-open on a gate whose purpose is to protect the user's turn (RC7).
- **Root fix.**
  - The adapter asks the one source that already knows: the turn trace records every turn, and `operator_presence` / `voice_activity` already answer whether a person is at the machine.
  - Unknown is never idle. If no activity source can be read, the gate is closed and says why.
  - The 300 s threshold moves to policy.
- **Build on (DRY).** `turn_trace` (last settled turn), `operator_presence`, and `owner_first` (#71239) for "an owner goal is in flight". No new activity tracker.
- **Edge cases.**
  - Typing in the cockpit with no voice turn counts as activity (the cockpit attach is already a presence arm).
  - The Mac asleep or the screen locked is idle for the user, but batch work is still governed by the memory and power verdicts.
  - A dream already running when the user returns yields at its next boundary, by the same resumable yield O+V's background ops use.
- **Proof.** A test with a fake activity source: recent activity closes the gate, unknown closes it, real idleness opens it. A structural test that no gate in the tree maps "unset" to "allowed".

### K3 — Hot reload stops costing a session that does not use it
- **Root cause.** A development aid runs in every session: every 10 s it walks about 10,600 files, and when one changes its callback only logs the name. It is work with no reader (RC1) done on a timer (RC8).
- **Root fix.**
  - Hot reload runs only when a developer flag asks for it. `dev_mode` no longer defaults on for a normal boot.
  - When it runs, it is told about changes by the system instead of looking for them.
  - The callback either does its job or the watcher does not exist: a watcher whose only effect is a log line is removed.
- **Build on (DRY).** `backend/core/file_watch.py` (kqueue, the pattern of #71233) is the one file-watch seam. The polling walk is deleted, not kept as a fallback.
- **Edge cases.**
  - The operator rule "never edit the checkout while the supervisor runs" depends on hot reload being real in dev mode: the rule and the flag are kept consistent, and the cockpit states whether hot reload is armed.
  - Where kqueue is unavailable, hot reload reports itself unavailable; it does not fall back to polling.
  - Watching thousands of files by descriptor has a limit: directories are watched, not every file, and the count is bounded by policy.
- **Proof.** Wakeups and CPU of the watcher thread on main and on the branch over an idle minute.

### K4 and K5 — What runs inside the kernel, and when
- **Root cause.** Everything starts at boot inside one process (RC5, RC1): the backend app on the kernel's loop, the neural mesh agents (12.9 s cold import by the code's own record), AGI OS ("~4.6GB ML loading" by its comment), the consciousness engines, the Ouroboros daemon.
- **Root fix, in two steps so each can be measured.**
  1. **Load on first use.** Neural mesh agents, the visual pipeline, the Cloud SQL proxy, the cloud managers, the meta-cognitive engine and the training pipeline are constructed under a lease when something first needs them, off the loop, and released when idle. Nothing a voice turn needs is behind a lease that is cold.
  2. **Move out.** The Ouroboros daemon with the governed loop, intake and iteration; consciousness; the training pipeline. Each becomes a stoppable service on the batch plane (§3), so the governor can pause or stop it.
- **Build on (DRY).** `ov_sibling` already runs O+V as a sibling with a lifecycle record (#71232, #71235): the in-kernel Ouroboros daemon is folded into that one sibling, not given a second process model. `owned_process` supervises every child. The lease primitive of RC1 does the loading.
- **Edge cases.**
  - Two O+V engines must never run at once (the in-kernel daemon and the sibling): one owner, proven by a structural test (RC6).
  - A consumer that assumed "constructed at boot" now gets a lease that may be loading → it awaits readiness with a deadline and a typed "not ready", never a `None` attribute.
  - The backend app sharing the kernel's loop (K4) is the largest and riskiest move. It is decided from the baseline: if its routes are not what stalls the loop, it stays and only its heavy imports move behind leases.
  - The `.env` switches that turn consciousness and iteration on are the operator's; the design changes where they run, not whether they are enabled.
- **Proof.** Footprint and boot time by stage, before and after each step. This is the operator's decision (§9) and nothing is moved until it is made.

### K6 — A failure on a recurring path is always visible
- **Root cause.** The kernel logger's `debug` does nothing unless verbose, and fourteen periodic loops handle an error by calling it and trying again next tick. A broken monitor therefore repeats its failure forever, unseen (RC4). One per-turn hook drops a transcript the same way.
- **Root fix.**
  - One helper for "a recurring task failed": it logs at a level that is emitted, names the loop, counts repeats, and is rate-limited so a failing loop cannot flood the log.
  - A loop that fails repeatedly backs off and reports itself degraded to the body sense; it does not retry at full rate forever.
  - A failure on a per-turn path is recorded on that turn's trace.
- **Build on (DRY).** The supervised-task helper `async_safety.create_safe_task` and the turn trace already exist; the stall ledger shows the pattern for bounded, rate-limited recording. The helper is one function used by every loop, not fourteen edits of fourteen handlers.
- **Edge cases.**
  - Rate limiting must not hide a change of error: the limiter keys on the error's type and site.
  - A loop with no `try` (`_pressure_loop`) dies on its first error: every recurring task runs under the same supervisor, so "swallows everything" and "dies silently" are both impossible.
  - Shutdown: cancellation is never logged as a failure.
- **Proof.** A structural test: no recurring task in the kernel handles `Exception` without the helper.
- **Measured scope (2026-12-04, branch `fix/visible-loop-failures`).** A survey of the kernel found 84 loops whose tick fails quietly or has no handler, not fourteen. The PR converts the sixteen live debug-only loops (`recurring_failure.after`, one line for one line, so no function grows) and freezes the other 67 as a ratchet baseline: no new quiet loop, and no converted one reverting. Four classes that own such loops are referenced nowhere outside their own definitions (`IntelligentWorkloadBalancer`, `DistributedStateCoordinator`, `SpotInstanceResilienceHandler`, `LiveSpinner`) and go to a deletion PR; the enterprise services first counted with them are constructed at every boot (phase 7 registry). The per-turn transcript hook reports through `recurring_failure.on_turn` (a failed stage on the turn's trace). Reporting `degraded()` to the body sense is a follow-up.

### K7 — One CPU reading
- **Root cause.** `psutil.cpu_percent(interval=None)` measures since the previous call from anywhere in the process. Thirty-one sites call it, so each resets the others' window and reads an arbitrary one. Those readings scale timeouts (RC6).
- **Root fix.** One sampler owns the reading and publishes it; every consumer reads the published value with its age. In Phase B the governor is that sampler, so memory, CPU, power and thermal state come from one verdict.
- **Build on (DRY).** The memory authority's published reading is the pattern; `footprint_watch.py` already samples per process.
- **Edge cases.** A consumer that reads a stale value must know it is stale: the value carries its age, and a consumer past the policy staleness bound uses the conservative default (Part I, lock 7).

- **Locked by the operator (2026-12-05).**
  - **The provider.** The Sovereign Observer is the one CPU reading. It adds Mach system CPU deltas (`host_processor_info`) and per-process CPU deltas to `sovereign_sample.v1`. No 32nd polling thread is added inside the kernel.
  - **The reader.** Every one of the 31 call sites reads one read-only `SystemTelemetryView`. When the observer is off, or the OS has no observer backend yet, the view falls back to one cached in-process reading, still a single owner.
  - **The guard.** A static AST guard fails any direct `psutil.cpu_percent` call outside that one provider.

### K8 — Hygiene
- The empty `_cost_optimizer_loop` is deleted (a 60 s wake that does nothing).
- `DashboardLogHandler` is registered once and removed when the dashboard stops; while registered it runs fifteen substring tests per log record on the loop.
- The signal-handler task holds a reference and a done-callback through the supervised helper.
- The 29,000 default-off lines (zones 4.9–4.20) leave the kernel file. **Locked by the operator (2026-12-05):** first an AST reachability audit plus a dynamic string-reference audit (class names passed as values, registries, `getattr`), then removal in small PRs grouped by domain, never one sweep. The audit records that enabling them once "could not even construct the kernel": code that cannot run is removed or repaired, not carried. This is a cleanup after Phase A, checked against the operator's dead-fallback policy (internal-effect fallbacks repointed, never-run branches deleted and listed).

### Order
1. **Baseline first.** K1, K2, K3 and K6 are small and do not need the baseline's numbers, but doing them first would spoil the "before" picture.
2. **Then the four small fixes as Phase A's opening PRs:** K1, K2, K3, K6, with the function-length ratchet of §11.1 ahead of them so every later PR is held to it.
3. **A second capture** after those four, to show what they bought before the larger work starts.
4. **K7 and K8** with "one owner each" (Phase A item 5).
5. **K5 step 1** (load on first use) inside Phase A; **K5 step 2 and K4** (move out) only after the operator's decision and the baseline.

### Extending the sampler for one complete baseline run
So that a single session records everything on the measurement list (§6), `footprint_watch.py` gains, read-only and behind flags:
- footprint by boot stage, stamped from the kernel's phase markers;
- which process holds each heavy library family (for K1) and each model;
- wakeups per second per JARVIS process (for K3 and RC8);
- collection times and page-ins around them (RC9);
- loop lag for both loops, from the stall sampler's heartbeat;
- time to first token per provider, from the spend ledger's settled calls;
- power mode and thermal state.
It stays a reader: it starts nothing, signals nothing, and writes only its own 0600 file.

### The sampler as built (2026-12-04)
`~/.jarvis/tools/footprint_watch.py` now records, in one run, to a 0600 JSON-lines file under `~/.jarvis/footprint/`:
- each JARVIS process and its children: footprint, CPU, wakeups, page-ins, disk;
- the Mac: free memory, pressure level, swap, compressor, page-ins and swap-outs, load, disk;
- the largest other apps by bundle (names and sizes only);
- Low Power Mode and thermal limits;
- which heavy library families and model files each process has mapped;
- boot stages from the kernel log (the stage's name only);
- event-loop stalls for both loops and O+V's loop-lag events (numbers only);
- paid calls that closed (provider, model, job, duration, cost; never content).

Every period, pattern, path and bound is in `footprint_watch.json` beside it. Process and system readings speed up to the fast period while the Mac is under pressure. A reading that fails becomes a `fault` row and backs off; the others continue. A pause of the sampler itself (the Mac asleep) is written as a `gap` row. `--summary FILE` prints the report.

**Correction (2026-12-04, later):** I wrote here that JARVIS records neither garbage-collection times nor time to first token. Both statements were wrong in different ways.
- **Time to first token is already recorded.** `dw_ttft_observer` keeps it per model with a timestamp in `.jarvis/dw_ttft_observer.json`, for the DoubleWord and Claude lanes. The sampler now reads that file. No change to JARVIS was needed. Its limit: a rolling window per model, in one file that the kernel and O+V both rewrite, so a burst can lose samples.
- **Garbage-collection time was "recorded" by code that could never work.** `pressure_aware_watchdog._gc_callback` read an `elapsed` value that Python's collector does not give, so no pause was ever detected. Branch `feat/gc-timing` replaces it with `backend/core/gc_timing.py`: one timer, read by a record file (`gc-pauses.jsonl`), by every stall dump, and by the pressure oracle. The sampler reads the record. Until that branch is merged, a capture says that no collection record was written, and RC9 stays **[inferred]**.
- **First measurement (a fresh process, 1.5 million live objects):** one full collection took 0.288 s. The kernel's heap is not yet measured; this only shows the size of the effect is plausible for RC9.

---

## 13. O+V's own memory: the working plan (2027-01-01, main 3042586096)

This section adds what the first live runs of O+V beside JARVIS showed. It changes none of the locks above. It names three parts the design did not spell out (the code map, asking before a load, giving memory back during a wait) and gives the order of work. Item-by-item status is in `reports/2026-12-09-status-checklist-and-l4-additions.md`.

### 13.1 Measured on 2026-12-31 (recording of 10:32–10:50 PM, every JARVIS process)

| Moment | JARVIS kernel | O+V and its children | Everything JARVIS runs |
|---|---|---|---|
| Settled, no job running (10:39 PM) | 2.24 GB | 2.71 GB | 5.31 GB |
| Highest point, one job (10:45:45 PM) | 2.24 GB | 5.55 GB | 8.15 GB |
| The target in this design | | | well under 1 GB when idle |

- **The kernel does not shrink.** It stays at 2.24 GB with or without O+V, so O+V's work alone cannot reach the target. Phase A for the kernel is still needed.
- **O+V used far more than it was allowed.** The memory authority let it start on 3.04 GB, and it reached 5.55 GB. After the start, only pressure on the whole Mac makes it give way; nothing holds it to its own figure (steps 7 and 10).
- **What fills O+V** (estimates from the jumps in the 11:29 AM run the same day, which peaked near 5.2 GB):
  - about 2.3 GB: the same small text model (`bge-small`) loaded again and again, because each caller built its own copy;
  - about 0.7–1 GB: the code map, read whole into memory although it already lives on disk;
  - about 0.8 GB: start-up, including a second text model (`MiniLM`) that brings in PyTorch, for a goal memory that held no records;
  - 0.6 GB at 11:33:35 AM: not explained yet.
- **The code map is also mostly wrong.** 145,928 of its 155,841 entries are tests and 2,221 are `backend`. None of its 323,912 call links points at a known entry. It has to be rebuilt correctly, not only moved.
- **Sharing one text model works** (tests, not a live run): O+V's share fell from 940–955 MB to 47 MB, and the total from about 945 MB to about 395 MB.

### 13.2 The six steps

The numbers are those of the priority list in the checklist. Steps 1–4 (get one real job finished) come first, and 11–13 (more work) come after.

**Step 5. Share one search model.** This is the "one embedder" lock. The helper is merged (#71458, #71466) and unused. Order: the voice side moves over first, then O+V's callers. O+V then never loads PyTorch or a text model itself, and an import test holds it to that.

**Step 6. The code map in its own program** (`oracle_sibling`). *New here as a program of its own; the design only named it beside the embedder.*
- It answers small questions (find a name, who calls it, what a change reaches) from the file on disk, with a size limit on every answer and a mark when an answer is cut short. The whole map is never held in memory.
- It re-reads only files that changed, and restarts itself near a memory limit set in policy.
- It closes after a quiet period or when memory is short, leaving 0 MB, no socket and no child process behind.
- If it is missing or slow, O+V falls back to plain file search. It never stops O+V.
- It loads no text model. Code search by meaning goes through step 5's helper, and stays off until the map is rebuilt.

**Step 7. Ask before loading anything big.** *The kernel's loaders already ask (`may_load`); this extends the rule to O+V.*
- Each big load in O+V states its measured cost and asks the one memory verdict first.
- With no room, the work waits in the queue and says what it is waiting for. It does not fail, and it does not load anyway.
- Loads that ask at the same moment are counted together, so two cannot both take the last of the room.

**Step 8. Give memory back during a wait.** *New here.*
- A call to Claude or DoubleWord can take minutes, and O+V holds everything it loaded while it does nothing.
- Before the wait, the helpers nobody else is using may close, and what the job needs next is reloaded when the answer arrives.
- Python rarely returns memory it has freed (13.1 and "How memory is actually given back"), so this works by closing helper programs, not by emptying caches. It needs steps 5 and 6 first.
- It is worth doing only when the wait is longer than the reload. Both are measured, and the limit is policy.

**Step 9. No memory when there is no work.** This is Tier 3 and Phase A item 7: O+V settles its money, saves its place, closes, and comes back for new work. It includes the fix for the 60-second quit, because a program that cannot close cleanly cannot go on standby.

**Step 10. A memory limit every change must pass.** This is the kernel budget (lock 8) and the per-component merge bars. The limits come from a run made after steps 5–9, for JARVIS and O+V both, and a change that goes over one is not merged.

### 13.3 How it is proven
- Before and after, on the same jobs: O+V alone, each helper's highest point, all together, and after it goes quiet (0 MB for every helper).
- With your usual apps open, because that is the real case. They are only observed, never touched.
- The 0.6 GB jump is found, or still reported as unexplained.

### 13.4 What would change the order
If memory is what stops the first live job, steps 5–10 move ahead of it.

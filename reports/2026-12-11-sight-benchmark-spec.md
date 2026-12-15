# Sight benchmark spec: real-time screen sight with DoubleWord and Claude (2026-12-11, main 248deee456)

**Status (2026-12-15).** Step 1a (#71312), Phase 0 (#71313) and Step 1b part 1 (#71314) are merged, and **the Phase 1 baseline is in** (2026-12-13, both conditions, $0.51 spent): see "Phase 1 baseline" below. **Merged 2026-12-14:** the baseline (#71330, #71331), the live-egress prerequisite (#71333), most of Phase 2a (#71335, #71336), Phase 2b (#71337), "stop looking" (#71339), the clipboard fix (#71340) and exact window identity (#71332). **Since (2026-12-15):** the window-lookup fix that let 2b run live (#71342), **the first live 2b run** (`20261215T000509Z-0dd9fd`), the desktop engine importing no O+V again (#71343), and main's last red tests (#71347); see "Merged 2026-12-14" and "Merged 2026-12-15" near the end. **About 59% done** (7.65 of 13 milestones; 2 of 7 targets met; see "Progress"). Not live yet: continuous cloud sight stays shut until the data terms are verified (fourth round, decision 4), and 2b runs only in the benchmark. Next: the live checks still owed at the Mac, then Step 1b part 2, then 2c and 2d.

## The goal

JARVIS sees the operator's screen in real time: it notices a change the moment it happens, knows what changed, and understands it through DoubleWord (primary) and Claude (fallback). This spec says how we measure that, level by level, and what the measurements decide. It is the first of six benchmark specs: sight first, then hearing, hands, body and promise one at a time, then all five together on one Mac.

Out of scope for now: the local J-Prime model. It is benchmarked later on the RTX 5090 Windows machine. On the Mac, J-Prime is only the server that forwards vision requests to DoubleWord.

Evidence tags as in the Memory Sovereign design: **[read]** from the code (main 248deee456), **[measured]**, **[inferred]**. Nothing in this spec has been measured yet.

## What "real time" means here

A frame rate alone does not say whether JARVIS sees in real time, because no model can look at 60 frames a second: one DoubleWord look took about 2 s in November [measured 2026-11-14, synthetic image]. So the benchmark reports three latencies, each measured from the moment the change reaches the glass (the frame's display time):

| Name | From → to | What it answers |
|---|---|---|
| **Notice** | change on the glass → JARVIS knows something changed, and where | "Did it see it?" |
| **Read** | change on the glass → the changed text is known | "Does it know what the text says?" |
| **Understand** | change on the glass → a model's answer about it is in hand | "Does it know what it means?" |

Plus one state measure: **freshness**, the age of the newest frame the model has understood, sampled every second. Real time means notice and read in a frame or two, understand in about a second, and freshness that never grows while the screen keeps changing.

Capture rate matters because it bounds notice: at 15 fps a change waits up to 67 ms for its frame, at 60 fps up to 17 ms.

## The four levels, today

| Level | Job | Today [read] | Rate today |
|---|---|---|---|
| 0. Capture | frames into the shared-memory ring | ScreenCaptureKit `SCStream`, BGRA, 5-slot ring with per-slot seqlocks (`fast_capture_stream.mm:678-782`, `shm_frame_bridge.h:78`) | policy `vision_loop.capture.fps` = 15 (`brain_selection_policy.yaml:933`) |
| 1. Notice | did the picture change, and where | native: SCK dirty rects and frame status set `FLAG_PICTURE_CHANGED` (`shm_frame_bridge.h:256-263`), no pixel touched. Then Python: full RGB copy of the frame (`read_latest`, `python_stream_bindings.cpp:335`) and a dHash + luminance gate on it (`frame_pipeline.py:179-225`) | every changed commit |
| 2. Read | the text on screen | `apple_ocr.py`: a Swift subprocess on an image file, whole image, `.accurate`; its only caller is a test (`tests/test_vision_realtime_sharp.py:504`) | not on the live path |
| 3. Understand | a model's answer | `GhostEyes.look` → JPEG of the whole frame, longest side 1536, off the loop (`ghost_sight.py:117-128`) → `LocalVisionClient.chat`, not streamed (`local_vision_client.py:244-321`) → J-Prime on :8000 → DoubleWord `look`/`locate` roles. Claude fallback: `vision_command_handler.py:417-475`, model `claude-haiku-5-5` from policy `screen_observation` (`brain_selection_policy.yaml:856`) | on request |

What this tells us before measuring anything:
- Level 0 and the native half of level 1 are already the right shape. The Python half of level 1 copies a whole frame to find out what the ring's dirty rects already say.
- Level 2 is not on the live path at all. Text reaches the model only as pixels inside a JPEG.
- Level 3 sends the whole screen every time and cannot report time to first token, because the request does not stream.

## Instrument defects to fix first (Phase 0)

A benchmark built on these would report wrong numbers. Each is [read] unless marked.

1. **The native stream statistics never count a ring frame.** On the ring path `frame.data` is empty, so the delegate returns at `fast_capture_stream.mm:157` before the frame counter at `:167`. `total_frames`, `actual_fps` and the latency fields stay at zero. Fix: count at the ring commit, or read the ring's own counters (`frame_counter`, `content_seq`, `beat_count`, `heartbeat_ns`, per-slot `capture_ns` and `display_time`).
2. **Both existing capture benchmarks write no ring.** `tests/bench_shm_60fps.py:66-73` and `tests/benchmarks/vision_benchmarks.py:323-330` never set `config.shm_name`, so the stream delivers to `get_frame()` and nothing is written to the ring the benchmark then reads (`fast_capture_stream.mm:756`). The end-to-end benchmark there runs in mock mode and never touches the ring (`vision_benchmarks.py:645-728`). Replace, don't patch: see "The harness".
3. **Ring size is points, not pixels [read; confirm on hardware].** Display streams are sized from `SCDisplay.width/height` (`fast_capture_stream.mm:703-714`, comment "points"), with `resolution_scale` 1.0. The policy comment's "about 15 MB per copy on a Retina display" fits pixels, not points. The benchmark records the ring's real width, height and bytes per frame; every cost figure depends on it, and so does what the model can read.
4. **The memory observer will not see a benchmark process.** With profile `developer` it tracks only command lines matching its `roles` (`brain_selection_policy.yaml:2973-2982`). The harness passes a settings file with a `sight_bench` role.
5. **Vision has no time to first token.** The look is one non-streamed POST. The harness streams its own direct calls (below), and Phase 2 decides whether the live client should stream.
6. Smaller: `apple_ocr` does not kill its subprocess on timeout (`apple_ocr.py:79-84`); the motion debounce default is 0 while its docstring says 100 (`frame_pipeline.py:31`, `:155`).

## The harness

**Where it lives.** In the repo, `scripts/benchmarks/sight/`, with tests, so it is durable (the November vision bench lived in a scratch folder and is gone). One command per level plus one end-to-end command. Results go to `~/.jarvis/bench/sight/<run-id>.jsonl`, 0600.

**One row format, `sight_bench.v1`, for every sense later.** Each row: run id, git commit, level, scenario, condition, provider path, the stage timestamps (monotonic ns, one clock), sizes in bytes and pixels, the outcome, and a cost in dollars where there is one. A `run` header row records the Mac (model, memory, macOS), power source, Low Power Mode, thermal state, the apps open (names and sizes only), and every policy value the run used. A summary command prints p50/p95/p99 and the counts.

**Repeatable input, not the operator's screen.** The harness opens its own test window and draws scripted scenes in it, stamping each scene change with the time it drew it:
- `static`: nothing changes for 60 s (what does an idle screen cost?);
- `typing`: one line of text grows at typing speed;
- `scroll`: a long page scrolls at a steady rate;
- `video`: full-window motion at 30 and 60 fps;
- `dialog`: a dialog with known text appears at a random moment, then a second one replaces it (the notice → read → understand case);
- `burst`: ten changes in one second, each with known text (does freshness hold, or does the queue grow?).

Each run captures that window only (a window stream), so nothing else on the screen is captured or sent to a model. Full-display runs are for levels 0–2 only, behind an operator flag (see "Locked by the operator"). The harness never moves, hides or uses the cursor.

**Two conditions for every run:** `quiet` (nothing else open) and `working` (Chrome, VS Code and node open as in the captures, Low Power Mode as the operator normally has it). No run while a comparison engine or a live JARVIS session is running; the harness refuses to start if either is found, and says which.

**Spending cap.** Every run that calls DoubleWord or Claude runs under a dollar cap from policy, reserved before each call; the run stops at the cap and records `capped` (see "Locked by the operator").

## What each level's benchmark measures

### Level 0: capture

Run at fps 15, 30 and 60 over every scenario, `skip_idle_frames` on and off.
- Frames asked for, frames delivered (ring commits), changed commits (`content_seq`), beats, the longest gap between beats.
- Glass → ring: per slot `capture_ns − display_time`.
- Ring frame size in pixels and bytes; bytes written per second.
- Cost: CPU and wakeups of the harness process, of WindowServer and of `replayd` (where SCK's work lands), footprint, energy impact, thermal state.

The question it answers: what capture rate can this Mac hold in each condition, and what does each rate cost when nothing reads the frames?

### Level 1: notice

- Dirty-rect accuracy: of commits marked changed, how many really changed in pixels (compared against the scene script); of real changes, how many were marked. If dirty rects are accurate, the Python copy-and-hash gate is unnecessary.
- Cost of today's Python gate per changed frame: `read_latest` copy time and bytes, dHash + luminance time, frame-gate thread CPU, event-loop lag while it runs.
- Notice latency, glass → "changed" known in Python, p50/p95.

### Level 2: read

- Apple Vision text recognition time by input size: whole window, the dirty region, a 400 × 100 crop. Recognition level `.fast` and `.accurate`. Compiled helper and interpreted script.
- Word accuracy against the scene script.
- From a file on disk (today's `apple_ocr` shape) and from memory (what a ring-reading helper would do), to put a number on the file round trip.

### Level 3: understand (DoubleWord and Claude)

Provider paths, each with the same fixed screens and questions:
- **A.** JARVIS → J-Prime (:8000) → DoubleWord, as live (`LocalVisionClient`).
- **B.** DoubleWord direct, streamed, same model and role (`look`: Qwen3.6-35B-A3B-FP8, `locate`: Qwen3.8-27B-FP8, reasoning off, from `DOUBLEWORD_VISION_ROLES`), with and without the priority service tier.
- **C.** Claude direct, streamed, the policy's `screen_observation` model (`claude-haiku-5-5`) and the hands' model (`claude-sonnet-5-5`) for comparison. Prompt caching on for the fixed instruction part.

A minus B is what the J-Prime hop costs.

For each path, image shape and question:
- Time to first token, total time, output tokens, input tokens billed for the image, dollars.
- Image shapes: whole window at longest side 1536 (today), 1024, 768; the changed region only; the changed region plus the text from level 2.
- Accuracy: `look` answers judged against the scene script; `locate` distance in pixels.
- Load: 1, 2, 4 and 8 requests in flight. Throughput, error and rate-limit responses, and how latency grows.
- Spread: each case repeated enough times to give a p95, at two times of day.

### End to end

The `dialog` and `burst` scenarios with every level running, as JARVIS would: notice, read, understand, with DoubleWord primary and Claude as fallback. Measures notice, read and understand latency, and freshness over the run. Run once with today's design and again after each Phase 2 change.

# Part II — The sight engine: real-time sight, private by construction

## Screenshot versus seeing

Today JARVIS takes screenshots. A screenshot answers "what is on the screen now?" once, at full cost: the whole screen copied, encoded and sent to a model, which looks at it from nothing. Seeing is different in four ways, and the design follows from them:

1. **Continuous.** It never stops noticing while it holds a lease, and it costs almost nothing while nothing changes.
2. **Incremental.** It knows what changed since the last moment, not only what is there.
3. **Stateful.** It keeps a running understanding of the screen (what app, what window, what the text says, what is being done), and every new change updates that understanding instead of replacing it.
4. **Selective.** The expensive part, the model, is asked only about what changed and only when the change matters. Everything else is native and runs at the capture rate.

Humans see the same way: the eye notices motion everywhere at once, reads where it looks, and thinks only about what is new. The engine has the same three layers, and the model is the last and rarest of them.

## Two root causes this spec found in today's capture [read]

1. **The pixels are copied on the CPU, every frame.** ScreenCaptureKit hands over each frame as a GPU surface (IOSurface). The stream locks it and copies it, row by row or with a nearest-pixel downsample, into the shared-memory ring (`fast_capture_stream.mm:289-357`). At 60 fps that is hundreds of MB/s of memory traffic before anything reads a frame. The frame was already in shared memory: an IOSurface can be shared between processes without a copy.
2. **Retina detail is thrown away on the CPU.** The stream asks for the display's size in points (`:703-714`). ScreenCaptureKit delivers at the backing scale anyway, and the stream then drops three pixels in four (`:315-345`, `write_frame_downsampled`). Small text loses its detail before OCR or a model can read it, and the CPU pays for the reduction. The scaler on the GPU (ScreenCaptureKit's own `width`/`height`) is where any reduction belongs, and only for consumers that want it.

Both are fixed at the root by the engine below, not by tuning the copy.

## The design

```
 ScreenCaptureKit ──IOSurface (GPU, shared, never copied)──┐
   │ content filter EXCLUDES protected apps' windows        │
   │ (their pixels never exist in JARVIS)                   ▼
   │                                   ┌──────────── jarvis-sightd (Swift) ────────────┐
   │                                   │ 1 Notice: dirty rects + a Metal tile signature │
   │                                   │   on the GPU → changed regions, ~1 ms           │
   │                                   │ 2 Read: Accessibility text first (exact, free); │
   │                                   │   Vision OCR on the changed region only        │
   │                                   │ 3 Facts: secure fields, secure input, app,     │
   │                                   │   window, generation, content seq              │
   │                                   └──────── change events (small, typed) ──────────┘
   │                                                        │ Unix socket, 0600
   ▼                                                        ▼
 the ring stays for existing readers            Python (kernel): DECIDES only
 until they migrate (one owner per            ┌────────────────────────────────────┐
 frame source: the engine)                    │ scene state: the running            │
                                              │   understanding, as text            │
                                              │ egress: frame_gate.evaluate_frame_  │
                                              │   egress + egress_redactor +        │
                                              │   capture_mask, all as today        │
                                              │ salience: is this change worth      │
                                              │   a model call? (learned)           │
                                              └──────────┬─────────────────────────┘
                                   cleared crop request   │   (region id, masks)
                    jarvis-sightd: crop + mask + JPEG     │   on the GPU / ImageIO
                                                          ▼
                                    DoubleWord (primary) · Claude (fallback)
                                    streamed, latest wins, budgeted
```

### Level 0: capture, zero copy
- One `SCStream` per leased source, owned by `jarvis-sightd`. Frames stay IOSurfaces. Readers that need pixels get the surface, not a copy; the existing ring is fed from the engine (one copy, only while a legacy reader holds a lease) until those readers move, then deleted.
- The capture rate is a policy value per source, and adaptive: the engine raises it while the screen moves and the lease asks for motion, and lowers it at rest (ScreenCaptureKit already sends nothing for an unchanged screen when idle frames are skipped).
- Resolution per consumer: Notice works on a GPU-reduced copy; Read and the model's crops take full Retina pixels from the region that changed.

### Level 1: notice, on the GPU
- ScreenCaptureKit's dirty rects say where the compositor redrew. A Metal kernel computes a small signature per tile only inside those rects and compares it with the last one, so a redraw that changed nothing (a blinking caret, an identical repaint) is not a change. Output: changed regions, merged, with the time the frame reached the glass.
- Level 1 of the benchmark decides the tile size and whether dirty rects alone are already good enough. If they are, the Metal step is not built.

### Level 2: read, exact first
- **Accessibility text first.** For a focused window, the Accessibility tree gives the exact text, roles and secure-field flags for free, with no recognition error. JARVIS already reads it (`ax_view`, used by `frame_gate`).
- **Vision OCR second,** for what Accessibility cannot give (images of text, canvases, video, remote desktops): `VNRecognizeTextRequest` on the IOSurface with `regionOfInterest` set to the changed region. No file, no subprocess, no copy. Fast recognition first; accurate only when the fast result is unsure or the text is going to the model.
- Text diffs, not text: Python receives what text appeared, changed or disappeared in which region.

### Level 3: understand
- **Scene state.** Python keeps one running description of the screen as structured text: the app and window, the visible text by region, what changed recently, and the last model understanding with its time. Most questions ("what does the dialog say?", "did the build finish?") are answered from it without any model call.
- **Salience.** A change is sent to the model only when it may matter: a new window or dialog, an error, text matching what the operator is doing or asked about, a large layout change. What counts is learned from the operator's turns and outcomes (the existing learned-baseline service, `sense_baseline.py`), not from a list in code.
- **The model sees the change, not the screen.** It gets the scene state as text, the changed region's text, and a cleared crop of that region, never the whole screen unless the change is the whole screen.
- **Streaming, latest wins.** Requests stream. A newer change to the same region cancels the older request in flight. Freshness therefore cannot grow without bound however fast the screen changes.
- **Budget.** Calls per minute and dollars per hour are policy values. The salience bar rises as the budget is spent, so the money runs out evenly, not on the first busy minute.
- **Providers.** DoubleWord first (priority tier when level 3 shows it pays), Claude when DoubleWord fails or misses its learned p95 (a hedge), all through the existing paid-lane authority (`paid_lanes.allowed_verdict`). Which model answers which kind of question is decided from level 3's numbers.

## Privacy by construction

The rule: **what JARVIS must not see, it never captures; what it captures but must not send, never leaves the Mac; and everything that leaves is checked by the one existing authority and recorded.** Each layer works if the others fail.

1. **Not captured at all.** The `SCContentFilter` excludes every window of every protected app (`protected_apps.is_protected_app`: the denylist, the policy's sensitive classes, the operator's forbidden apps), updated live as windows open and close (`updateContentFilter`). Today the filter excludes nothing (`fast_capture_stream.mm:678`): a password manager's pixels reach the ring and are refused later. With the filter they never exist in JARVIS's memory. If the protected-app list cannot be read, the stream does not start (fail closed, as `frame_gate` does today).
2. **Captured, never sent.** Every crop and every piece of text bound for a model passes the existing gate unchanged in authority: `frame_gate.evaluate_frame_egress` (secure fields, secure input, sensitive app, tainted fields, Accessibility failure, frame changed during the check), `capture_mask` for fields a secret was typed into, and `egress_redactor` for text. The engine gathers the facts; Python decides. A crop with a secret in its OCR text is dropped, not blurred.
3. **Minimised.** Only the changed region leaves, cropped to the smallest box that answers the question, at the resolution the question needs. Full-screen images leave only when the change is the whole screen and the gate clears it.
4. **Nothing on disk.** Frames and crops live in memory only. Text kept for scene state is redacted and capped, under the same retention rules as `ghost_observation` (0600, size and age limits).
5. **Recorded.** Every egress writes one row: time, provider, region size, the gate's verdict and checks, a hash of the bytes, the cost. Never the content. The operator can ask "what did you send today?" and get the list.
6. **The operator's controls.** "Stop looking" (voice, cockpit, hotkey) releases every sight lease at once and the stream stops; macOS's own screen-recording indicator shows while any stream runs; a private mode excludes everything until it is lifted.
7. **Notifications are excluded by default.** Banners carry other people's messages; the filter excludes the notification surfaces unless the operator opts in through policy (locked 2026-12-11).
8. **Text read from the screen is tainted.** It can inform a plan but cannot raise that plan's autonomy, the `external_web` taint cap extended to sight (checklist idea "taint from every sense"). This closes prompt injection through what is on screen.

What the providers keep is their own policy; which data terms apply to the DoubleWord and Claude accounts is an operator question (below), and the egress record shows exactly what each one received.

## Which language for which part

No new language. The operator's 2026-12-06 decision (C/C++ for native code, Swift for macOS APIs) fits sight exactly:

| Part | Language | Why |
|---|---|---|
| `jarvis-sightd`: Accessibility, Vision OCR, ImageIO, the event socket, lifecycle | **Swift** | These are Apple's Swift/Objective-C APIs; Swift calls them directly with no bridge. The engine is a sibling of `jarvis-audiod` in `JARVIS-Apple/JARVISKit` and reuses its lifecycle, launch and link patterns (`mac_audio_link.py` on the Python side). |
| The capture core (`SCStream`, content filter, frame info, dirty rects) | **Objective-C++** (exists) | `fast_capture_stream.mm` moves into the engine as a target and keeps its tests; it is not rewritten in Swift for its own sake. Its CPU copy and CPU downsample are what change. |
| Tile signatures | **Metal Shading Language** | Runs on the GPU where the frame already is. |
| The ring header, while legacy readers remain | **C++** (exists) | The shared-memory contract both sides already use. |
| Scene state, salience, egress decisions, provider calls | **Python** (exists) | Decisions, not pixels: the loop only decides. |
| Windows, later | **C++** (Windows.Graphics.Capture, Direct3D 11) | Same change-event contract, per-OS backend. |
| Linux, later | **C** (PipeWire screen cast) | Same contract. |

Python never touches a frame, so its speed does not limit sight. The native parts are where the time is.

## What the benchmark decides

Each level of the benchmark settles one design choice above; nothing in Part II is built before its level is measured:
- Level 0: the capture rate per condition, and how much zero copy saves (measured against today's copy).
- Level 1: whether dirty rects alone are enough, and the tile size if not.
- Level 2: Accessibility versus OCR coverage, fast versus accurate, region versus whole window.
- Level 3: crop size versus accuracy and cost, DoubleWord versus Claude, the priority tier, and whether a hedge pays.
- End to end: freshness under `burst`, and the salience bar's starting value.

## Targets (proposed; set for real after the baseline)

| Measure | Proposed target, `working` condition |
|---|---|
| Capture rate held | **Locked 2026-12-11 (third round):** 60 fps while the screen moves, never above the display's live refresh; at least 30; near 0 on a still screen |
| Notice, p95 | under 2 frame intervals (about 35 ms at 60 fps) |
| Read, p95 | under 150 ms for a dialog-sized region |
| Understand, p50 / p95 (DoubleWord) | about 1 s / under 2.5 s |
| Freshness during `burst` | never more than one understand-time behind |
| Cost of capture with nothing reading | a small fraction of one core; set from level 0 |
| Model spend | a per-hour ceiling in policy, from level 3's cost per call |

## Order

1. **Phase 0:** fix the instrument defects 1–4, build the harness and its tests (function limit, mutants, a comparison as sized).
2. **Privacy layer 1 now, not after the benchmark:** the content filter excludes protected apps' windows in today's capture core, live, fail closed. It removes a real exposure and is needed by every later step; the engine inherits it when the core moves.
3. **Phase 1, baseline:** levels 0–3 and end to end on today's code, both conditions. Report written into this file. **Done 2026-12-13** ("Phase 1 baseline" below).
4. **Phase 2, the engine, one PR each, each with its own before and after:** (a) `jarvis-sightd` hosts the capture core, owned process, change events over the socket, legacy ring fed from it; (b) zero copy and GPU-side scaling; (c) notice from dirty rects (+ Metal tiles if level 1 says so); (d) Accessibility-first read + region OCR; (e) scene state + salience; (f) cleared crops + streaming + latest wins + budget; (g) the egress record and the operator's controls; (h) legacy readers moved, the ring and the Python copy-and-hash gate deleted.
5. Then hearing, hands, body and promise get their own specs in the same row format, then the combined five-sense run.

## Cross-platform

The row format, scenarios and harness are OS-neutral. The capture backend is the per-OS seam: macOS ScreenCaptureKit today; Windows captures through the desktop agent's PrintWindow at 1 fps (`backend/vision/windows_desktop/`); Linux has no capture backend [read]. The Windows run happens with the 5090 work.

## Locked by the operator (2026-12-11)

**Part II is approved:** `jarvis-sightd` in Swift hosting the existing Objective-C++ capture core (Metal only if level 1 justifies it); frames kept as shared GPU surfaces, never copied; protected apps excluded at capture, fail closed; the model sees only cleared crops of changed regions, streamed, latest wins, under a budget with learned salience.

**Answers.**
1. **Spending cap.** $1.50 for one level 3 run and $5.00 for the whole baseline (the North Star's hourly and daily envelope values). Both live in `brain_selection_policy.yaml`. The cap is a reservation made before each call: a call that could breach either bound is not sent, and the run ends `capped`. This must hold with 8 requests in flight, so the reservation is atomic.
2. **Notification banners** are excluded from capture by default, so incoming messages and sign-in codes never enter JARVIS's memory. Allowing them is a policy opt-in.
3. **Full-display runs.** The test window only, by default. Level 3 (any call to DoubleWord or Claude) is test-window only, always. `--allow-full-display` is an operator flag for levels 0–2 only (local, nothing sent), and only once privacy layer 1 is live.

**Deferred until the baseline:** Retina pixels or points for the model; the final latency targets; a hotkey for "stop looking". **The providers' data and retention terms are a hard gate:** they are reviewed before any continuous egress in Phase 2 starts.

**Five structural locks.**

1. **No window-open race, and private browser windows (privacy layer 1).**
   - Protected apps are excluded as applications (`SCRunningApplication`, by bundle), not window by window, so a protected app's new window is excluded from its first frame. The system's notification and security surfaces (Notification Center, the user-notification agent, SecurityAgent) are excluded the same way. Which bundles these are comes from policy and `protected_apps`, never from a list in code.
   - A browser's private window, or a window showing a protected domain, is excluded as a window (`SCWindow`) when Accessibility reports it.
   - **`filter_epoch`:** a counter that rises each time the filter is asked to change. From the moment a change is requested until ScreenCaptureKit confirms it, every frame is quarantined: not read, not cropped, not sent. Frames carry the epoch they were captured under.
2. **A private surface ring, and crops bound to one frame (Phase 2).**
   - The engine never holds ScreenCaptureKit's sample buffer while Python decides (that starves the capture's surface pool). A changed frame is copied GPU to GPU into a bounded private ring of 3 surfaces (the slot count is a policy value), tagged `(frame_generation_id, content_seq, filter_epoch, display_time_ns)`, and the sample buffer is released at once.
   - Every crop request from Python names `(frame_generation_id, content_seq, filter_epoch)`. The engine crops from that exact slot, and refuses if the slot was evicted or if a filter change or secure-input event came in between. A crop can never be taken from a different frame than the one the gate cleared.
3. **Least privilege, and the leases reused (Phase 2).**
   - `jarvis-sightd` has its own bundle identifier and entitlements, with none of the Secure Enclave owner-authority entitlements of Item 6's signer. Its 0600 Unix socket authenticates the peer with `LOCAL_PEERTOKEN`.
   - Its capture lifetime is the existing sight leases (`backend/core/leases.py`, #71285), with the display-sleep hook and the Memory Sovereign pressure hooks. Note: the display-sleep work (F2, `feat/lease-preemption`) is not on main yet; the engine binds to it when it lands.
4. **Benchmark rigor (Phase 0).**
   - One clock. The frame's display time, the native capture time and every Python stage time are on one macOS monotonic nanosecond clock, with a test asserting `0 <= capture_ns - display_time_ns`. (Built in Phase 0; the assertion turned out not to hold on real frames. See "Phase 0 as built".)
   - The test window renders at native 2x Retina scale with 11–13 pt interface and code fonts, in dark and light themes, with exact ground-truth boxes for `locate`.
   - Level 3 rows are tagged `cache_state: cold | warm`.
5. **Scroll and video coalescing (Phase 2).** Before any model call, a motion-settle step (`scroll_debounce_ms`, `burst_coalesce_ms`, both in policy) waits for the screen to settle. While it scrolls or plays, the scene state is kept current locally from Accessibility and OCR, and no model call is started only to be cancelled.

## Locked by the operator, second round (2026-12-11, evening)

These answer what building Steps 1a and 2 left open.

**0. The build-source line in a protected file is approved.** Step 1a adds the gate header to the capture extension's build sources in `backend/core/native_build.py`, which #71310 has since placed in the owner-authority zone. Approved: it keeps a stale binary from outliving a gate edit and touches no signing rule.

**1. Lock 4's assertion is replaced by two checks.** The display time is WindowServer's scheduled scanout on the glass. ScreenCaptureKit delivers the composited surface up to about one refresh period before it, so `capture_ns - display_time_ns` is rightly negative at times. No constant is written for it.
- **Clock identity.** A native `mach_absolute_time` read (through `mach_timebase_info`) taken between two Python `time.monotonic_ns()` reads must lie between them: `py_t0 <= native_ns <= py_t1`.
- **Delivery bound from the display's live refresh.** With `frame_period_ns = 1e9 / active_refresh_hz` read from the active display (a policy `fallback_refresh_hz` only where there is no display):
  `-max_compositor_lead_frames * frame_period_ns <= capture_ns - display_time_ns <= max_delivery_lag_ns`. Both limits are policy values.
- **Rows** record the signed `compositor_lead_ns = capture_ns - display_time_ns`, and `glass_to_stage_ns = max(0, stage_ns - display_time_ns)` for the notice, read and understand times a person would feel.

**2. Allow-list capture is confirmed, and denial always wins.**
- Capture is default deny: only applications the policy allows are captured (`capture_mode: allowlist`), with no application list in code. An application nobody thought of is out of the picture from its first frame.
- **Deny over allow, in one shared evaluator.** If a password manager, `SecurityAgent`, or the notification surfaces are ever named among the allowed applications, the security denylist still wins.
- An empty or unreadable allow list captures nothing.
- A seam is left for the owner to grant an application for one session. Such a grant ends on "stop looking", on sleep and at the session's end.
- *Gap to close:* Step 1a as first built allows every running application that is not protected. It does not yet read a declared allow list. See "Step 1a as built".

**3. Step 1b: protected domains and browser windows.**
- **Public categories in the policy, personal ones in a private file.** `protected_domains` in the policy file holds generic categories only:
  - `auth_sso`: `accounts.google.com`, `login.microsoftonline.com`, `appleid.apple.com`, `auth0.com`, `okta.com`, `duo.com`, `github.com/login`, `github.com/settings/tokens`, `console.cloud.google.com/apis/credentials`, and the path patterns `/login`, `/signin`, `/oauth`, `/mfa`, `/2fa`, `/sso`, `/billing`, `/checkout`, `/api-keys`, `/secrets`;
  - `password_vaults`: `1password.com`, `bitwarden.com`, `lastpass.com`, `dashlane.com`, `proton.me`;
  - `financial_tax`: `chase.com`, `bankofamerica.com`, `wellsfargo.com`, `citi.com`, `americanexpress.com`, `amex.com`, `capitalone.com`, `fidelity.com`, `schwab.com`, `vanguard.com`, `robinhood.com`, `coinbase.com`, `stripe.com`, `paypal.com`, `venmo.com`, `mercury.com`, `brex.com`, `carta.com`, `irs.gov`, `turbotax.intuit.com`;
  - `health_portals`: `mychart.org`, `kp.org`, `onemedical.com`, `zocdoc.com`, `questdiagnostics.com`, `labcorp.com`;
  - `private_messaging`: `mail.google.com`, `outlook.live.com`, `mail.proton.me`, `web.whatsapp.com`, `messages.google.com`, `web.telegram.org`.
  - Personal additions are read from `~/.jarvis/protected_domains.local.yaml` (mode 0600, never in git). If that file exists and cannot be read or parsed, no browser window is captured.
- **Exact matching.** A URL is parsed (RFC 3986) and its host normalised (IDNA, punycode). A rule matches when `host == rule or host.endswith("." + rule)`, plus path prefixes. Never a substring: no false alarms and no lookalike that slips by.
- **Every visible browser window, fail closed.** Every visible window of every allowed browser is inspected, not only the front one. A window is excluded when it is private or incognito, when it shows a protected domain or path, or when Accessibility cannot confirm its URL. Each change goes through the `filter_epoch` quarantine.

**4. Merge order.**
- #71308 (this document): merged now.
- #71312 (Step 1a), then #71313 (Step 2): each only after its comparison against `main` shows no failure that is the branch's alone. Before comparing: the order-dependent ring test is checked on `main` (and its teardown fixed if Step 1a caused it), and the two lock 4 checks go onto #71313.
- Then the Phase 1 baseline (levels 0 to 3 and end to end, `quiet` and `working`, the test window only, inside $1.50 a run and $5.00 in all) when nothing else is running. Step 1b follows it.

## Locked by the operator, third round (2026-12-11, late evening)

**1. The rate envelope.** These are policy values (`vision_loop.capture.envelope`), never constants in code.

| Value | Meaning |
|---|---|
| `active_target_fps: 60` | The rate while the screen moves. It is never above the display's live refresh, read from the active display mode. |
| `active_floor_fps: 30` | The least while the screen moves, under both `quiet` and `working`. |
| `skip_idle_frames: true` | A still screen costs next to nothing: near 0 frames a second, not 30 of unchanged pixels. |

- **Below the floor only as an emergency valve.** Memory Sovereign may drop the rate under 30 under critical heat or memory pressure. Each time it does, it is said through `recurring_failure` (kernel audit K6), so the loss is never silent.
- **Today's streams are not changed by this.** They still run at 15 fps (`vision_loop.capture.fps`), because each changed frame is a whole-frame copy today. The engine built in Phase 2 runs to the envelope; the benchmark stamps the envelope on its capture rows so the baseline can be read against it.

**2. Two pieces of evidence, as measured.**
- **The display is 60 Hz.** This Mac's active display mode reports 60 Hz (`CGDisplayModeGetRefreshRate`, read 2026-12-11). So 60 fps is the hardware ceiling here, and the 8.7 ms a frame arrived ahead of its display time is about half a refresh.
- **Today's motion gate drops typing.** In the level 1 development run (typing, 8 characters a second, 4 s): 34 frames were copied, 32 were dropped by the gate, and 1 of 32 typed steps reached a subscriber. (The operator's note quotes 26 of 28; the run recorded here measured 32 of 34. Either way the gate loses nearly all of it.) This is the case for replacing the Python hash-and-luminance gate in Phase 2.

**3. Algorithms for Phase 2.** Recorded now so each Phase 2 PR fixes its bottleneck at the root. **None of this is built before the Phase 1 baseline is in**, and the baseline may strike an item: level 1 already found the ring's own word right for 38 of 38 changes, so whether a GPU hash is needed beside the dirty rects is the baseline's call.

*Level 1, notice: no missed edit.*
- **Tiled spatial hash on the GPU.** A Metal kernel hashes tiles (size from policy, 32 × 32 or 64 × 64 pixels) only inside ScreenCaptureKit's dirty rects. A global 8 × 8 hash averages a 12-pixel edit to nothing; a tile does not.
- **Union-find coalescing.** Changed tiles are joined into tight bounding boxes in linear time, giving the changed strips.
- **Two-state caret filter.** A single isolated tile whose hash returns to what it was two frames ago (`h_t == h_{t-2}`) is a blinking caret and is not a change. Typing is never periodic that way, so every typed edit passes.

*Level 2, read: only what changed.*
- **Incremental Accessibility diff:** work in proportion to the nodes that changed, not the tree.
- **A region OCR queue ordered by salience:** `VNRecognizeTextRequest` runs only on coalesced dirty strips that Accessibility could not give.

*Level 3, understand: the cloud is the bottleneck.*
- **One request per region, newest wins.** Each region is a single-server queue with no waiting room and preemption (M/G/1/1, latest wins). This is the discipline that keeps the age of what the model knows bounded during `burst`.
- **Settle detector on the rate of change.** An exponentially weighted average of how fast the region is changing. A step change (a dialog) is sent at once, with no added wait. Continuous typing or scrolling is held until the rate settles, for at most `max_coalesce_ms` (policy).
- **Scene cache.** A least-recently-used cache keyed by the tiled hash recognises a window or tab seen before in a few milliseconds and at no cost. It honours `filter_epoch` and every redaction rule: a cached answer is never served across a filter change.
- **Hedge on a learned tail.** Claude Haiku (first token in 0.4 to 0.5 s in the development runs) is started only when DoubleWord passes its own learned tail quantile (`hedge_quantile`, policy); the slower stream is cancelled. The quantile is kept online (the P² estimator) on top of `sense_baseline.py`, which today learns a median and a robust spread per key, so the rule is not written a second time.
- **Budget controller.** A damped proportional-integral controller moves the salience bar so that spending tracks the hourly ceiling smoothly.

## Step 1a as built: the capture scope (merged as #71312, 2026-12-12)

Privacy Layer 1 is built stricter than lock 1 words it. The lock says to exclude protected apps; the build captures only apps that are allowed.

**Not yet what the second round locks.** As first built, "allowed" means every running application that `protected_apps` does not protect. So an application nobody listed as protected is captured once it has been judged. The second round asks for a declared allow list with denial winning over it; that change goes onto #71312 before its comparison.

- **Allow list, not exclude list.** A stream's filter names the running apps that `protected_apps` does not protect. An app that was just started is in no frame until it has been judged and the filter changed, so there is no first frame to race. An app with no bundle id is never captured.
- **No scope, no stream.** The native stream refuses to start without a scope, whoever constructs it.
- **Banners and password prompts** are in the one policy list (`vision_egress.mask_gate.sensitive_app_classes`): Notification Center, alerts, SecurityAgent, the Touch ID prompt, the network password prompt and the login window. Taking an entry out of the list is the opt-in. Each bundle id was checked on this Mac.
- **`filter_epoch` quarantine.** Every frame carries the epoch of the filter it was captured under (ring layout v5). While a filter swap is in flight, and until a frame displayed after its confirmation arrives, frames are not written at all.
  - **The proof has a margin** (found in Phase 0, below). ScreenCaptureKit stamps a frame with the screen refresh it is shown at, which is up to one refresh interval after the frame was composed. So a frame composed under the old filter can carry a display time later than the new filter's confirmation. The gate now opens only for a frame displayed more than one refresh interval (or one stream frame interval, whichever is longer) after the confirmation. The interval is read from the display, not written in code.
- **A stream's first frame is kept** (a defect of the first build, found by level 1 of the harness and fixed). The gate was opened only after ScreenCaptureKit answered the start, and the first frame arrives before that answer, so it was refused. A window that does not change sends no second frame: its stream had no picture at all, and the pipeline gave up after 5 s. The gate now opens before the source is started (`FilterGate::begin`): no frame of a stream can be under a filter older than the one it starts with. Checked live, 6 of 6 starts.
- **What a change costs** (measured on this Mac, 10 fps stream, comparison engine running beside it):
  - asking macOS what is running: about 700 ms (it lists about 1,800 windows). It is asked once per change; frames keep flowing meanwhile.
  - the filter swap: about 300 ms, 3 to 4 frames quarantined. Measured again with the margin and the machine busier (load 10 to 14): 430 to 840 ms, with every frame delivered in that time quarantined.
  - an app that becomes off limits: the gate shuts at once, before the listing.
- **What you will see.** The wallpaper and the Dock are not in the picture (they belong to no allowed app), and the menu bar is off. A newly started app appears about a second after it starts.
- **Not in 1a:** browser private windows and protected domains (lock 1's second half). The mechanism for leaving single windows out is built and tested (`scope_except_windows`). Deciding which windows needs two things first: measured Accessibility facts for each browser with a private window open, and a protected-domain list in policy. That is Step 1b.

## Phase 0 as built: the instrument fixes and the harness core (merged as #71313, 2026-12-12)

**The instrument defects.**

| # | Defect | State |
|---|---|---|
| 1 | Stream statistics never count a ring frame | Fixed. A ring stream's statistics are the ring's own: frames committed, bytes, and how long after its display time each frame arrived. Checked live: 56 frames read, `total_frames` 56. |
| 2 | Both capture benchmarks write no ring | Replaced. `tests/bench_shm_60fps.py` is deleted and the capture part of `tests/benchmarks/vision_benchmarks.py` is cut; level 0 of the harness measures capture. The component parts of `vision_benchmarks.py` stay until level 1 replaces them. |
| 3 | Ring size is points, not pixels | Confirmed on this Mac, and recorded by every level 0 row. The main display's ring is 1440 × 900 (scale factor 2.0). The 1920 × 1200 pixel test window's ring is 960 × 600: one pixel in four. |
| 4 | The memory observer does not see a benchmark process | Fixed. A run starts a recorder of its own with a `sight_bench` role, its own lock and folder, and marks each case in it. Checked live. |
| 5 | Vision has no time to first token | Not built: it belongs to level 3's direct, streamed calls. |
| 6 | `apple_ocr` leaves its helper running on timeout; the debounce docstring | Fixed, with tests that fail on the old code. Note: nothing in production calls `apple_ocr_read_async`; reading goes through `vision_reflex.py` and `ocr_adapter.py`, which level 2 has to measure. |

**One clock (lock 4), and a correction to it.**

- Every time in the ring is now on one clock, in nanoseconds (ring layout v6): macOS's uptime clock, which is the clock ScreenCaptureKit stamps display times on and the clock Python's `time.monotonic_ns()` reads. Before, the capture time was on the C++ steady clock (which also counts time asleep) and the display time was in Mach ticks, so the two could not be subtracted. Tests assert that the ring's clock is Python's and that a host time converts onto it.
- **The lock's assertion `0 <= capture_ns - display_time_ns` does not hold on real frames, and the build does not assert it.** Measured on this Mac (60 Hz panel, 30 fps stream): 25 of 77 frames, then 31 of 56, arrived before their display time, by up to 8.7 ms. The display time is the refresh the frame is shown at, not the moment it was composed. So the figure is kept signed (`display_to_ring_ms` can be negative), and frames that arrive early are counted (`early_frames`). This needs the operator's word: the alternative reading of the lock, clamping at zero, would hide the lead.
- The same finding is why Step 1a's quarantine proof needed a margin (above).

**The harness core** (`scripts/benchmarks/sight/`, 64 tests).

- `sight_bench.v1` rows, one 0600 file per run under `~/.jarvis/bench/sight/`; a header row with the Mac, power source, Low Power Mode, thermal state, the apps open (name and size only) and every policy value used; a summary command with p50, p95 and p99.
- A run refuses to start beside a comparison engine, a mutation run or a live JARVIS, and names which (it refused beside the comparison engine that was running while this was built).
- The test window: its own small app (the capture scope names apps by bundle id and captures none it cannot name, and a bare Python process has none), no title bar, the system's dark or light appearance, 11 to 13 pt interface and code fonts at 2x, six scripted scenes with a seed, each step stamped when drawn, each text's box measured in pixels as it is drawn. It never becomes the active app and never touches the cursor.
- `--allow-full-display` is refused for level 3 by policy (`sight_bench.full_display.levels`).
- The caps are the shared spend ledger's own transaction, not a counter of the harness's: a run is a frame inside its baseline's frame (`task_budget.profiles.sight_bench_run` $1.50, `sight_bench_baseline` $5.00, plus a `sight_benchmark` daily pool of $5.00). Tested against the real ledger: of 8 calls reserved at once at $0.25, exactly 6 pass; four runs of one baseline get $1.50, $1.50, $1.50 and $0.50.
- **Level 0 is built** (frames, drawn steps, and one row per case with rates, sizes and costs).
- **Level 1 is built.** It runs the production pipeline unchanged on the test window and times its own calls where they run: the ring's word, the copy, the motion gate, the hand-over to a subscriber, the gate thread's CPU, and how late the event loop ran. A second kind of case holds the ring's word on "changed" against the pixels of consecutive frames. What a run's streams learn about cadence is kept beside the benchmark, never in the live session's file.
- **Level 2 is built.** A scene with known text is captured twice, with the ring at points (as live sight has it) and at the display's pixels. Chosen steps are then read four ways (the live session's own PNG round trip, the same recogniser straight from the ring's pixels, the Swift helper interpreted and compiled), at both recognition levels, over three regions (the window, the changed region widened to whole lines, a 400 × 100 pt crop). Each reading is judged by exact words against the scene's own text.
- **Level 3 is built.** Pictures of the test window (never anything else: the command has no full-display flag, and a stream that is not the test window's size is refused) are cut into shapes: the whole window at three sizes, the changed region, and the changed region with the text read locally. Each is put to each path with a `look` question (judged by the scene's own words) and a `locate` question (judged by distance to the text's measured box). Rows carry time to first token, total time, billed tokens, dollars, `cache_state`, and whether the answer was cut at its token limit. One case is then asked with 1, 2, 4 and 8 requests in flight.
  - Paths: `mind` (as live: `LocalVisionClient` → J-Prime → DoubleWord, not streamed), `dw_look` and `dw_locate` (DoubleWord direct, streamed, reasoning off, priority tier), `claude_observe` and `claude_hands` (Claude direct, streamed, the models the policy names for `screen_observation` and `hands_vision`, no thinking, lowest effort).
  - Both direct ways leave through the one paid seam (`voice_brain_lane.paid_call`), inside the run's spending frame. A call that does not fit the run's $1.50 or the baseline's $5.00 is never sent and the run ends `capped` (exit code 4). A call through the Mind spends with J-Prime's key, which this ledger cannot see, so it is held here first at the most it can cost and settled at the usage the Mind reports.
  - A path that cannot be asked at all (switched off, no key, no credit, no price, model missing) gets one row and is left. Nothing retries and nothing falls back.
  - Not built: DoubleWord without the priority tier (the provider's name for its standard tier is needed).
- **The end-to-end run is built** (`end-to-end`, level 4 in the rows). Nothing in JARVIS looks at the screen continuously today: a look is taken when something asks for one. So the run composes today's parts the one way they compose with nothing new:
  - the production `FramePipeline` watches the test window (its motion gate, its hand-over);
  - one look at a time takes the newest frame handed over. A frame that arrives while a look is in flight is replaced by the next and never queued;
  - the frame is read on this computer the way the live observer reads one, and at the same time put to the first path of a cascade (`end_to_end.cascade`: DoubleWord, then Claude). The next path is asked only when the one before did not answer.
  - Rows, per step of the scene: when it was noticed, read and understood, or that it never was (`superseded`: a later step was understood instead). Per look: its times, its cost and which path answered. Every second: `freshness`, the age of the newest understood frame, and for how long the screen has shown something the model has not understood.
  - Which step a frame shows is decided from the words read on it, not from the clock alone: a frame captured just after a step was drawn can still show the step before.
  - Same privacy and money rules as level 3: only the test window, no full-display flag, a frame that is not the window's size ends the run with nothing sent, and every call is held against both caps. The run's first look is marked `cold` (the recogniser loads, the lane and ledger open) and summed apart.

**What level 1 already shows** (short development runs beside a comparison engine: the times are not baseline numbers, the counts are).

| Scene | Steps drawn | Frames copied | Dropped by the motion gate | Steps that reached a subscriber |
|---|---|---|---|---|
| typing, 8 characters a second, 4 s | 32 | 34 | 32 | 1 |
| burst, 10 changes in 1 s | 11 | 14 | 9 | 11, half of them more than 1.3 s late |

- **Today's motion gate hides small changes.** It hashes the frame down to 8 × 8 and asks for 5% to differ. A typed character changes none of it. Every dropped frame was still copied (2.3 MB) and hashed (about 1 ms).
- **The ring already knows.** On the same scenes the ring's own word was right for every change: 38 of 38 said, 0 missed, and the regions it named held the pixels that differed every time. 5 commits said "changed" for identical pixels, which costs a look and loses nothing.
- So Part II's level 1 (notice from the capture source's regions, no copy, no hash) is supported by measurement, and the gate is a correctness defect today, not only a cost.
- The regions are exact only when the app redraws only what changed. The test window does that now (as a text view does); when it redrew everything, the region was the whole window.
- **Capture noise is not a change.** About a second after a window stops changing, ScreenCaptureKit delivers it once more with scattered pixels one or two levels off (1,371 pixels of a 960 × 600 window, the same count each time). The harness counts a difference of at most `sight_bench.noise_levels` (2) as noise, and gives such a frame its own outcome. The engine needs the same rule, or it will look at every settled window twice.

**What level 2 already shows** (same caveat: short development runs; one line of 13 pt text, dark theme).

| Reading | Ring at points (960 × 600) | Ring at pixels (1920 × 1200) |
|---|---|---|
| Whole window, accurate, as live (PNG round trip) | about 140 ms | about 240 ms |
| Whole window, accurate, from memory | about 115 ms | about 120 ms |
| Whole window, fast, from memory | about 19 ms, **reads wrong** | about 29 ms, reads right |
| Changed line only, accurate, from memory | about 43 ms | about 65 to 115 ms |
| Changed line only, fast, from memory | about 12 ms, 4 of 7 words | about 12 ms, 7 of 7 words |
| Swift helper on a file, compiled | about 380 ms | about 380 to 480 ms |
| Swift helper on a file, interpreted | about 1.1 s (5.2 s the first time) | about 0.9 s |

- **Reading only the changed line is cheaper than reading the window**: 43 ms against 115 ms (accurate, at points). At the display's pixels the fast recogniser reads the line right in about 12 ms, which fits inside one 60 Hz frame.
- **At points, the fast recogniser misreads 13 pt text.** At pixels it does not. This is the first measured input to the open question "Retina pixels or points".
- The PNG round trip costs about 25 ms at points and about 120 ms at pixels. Reading from the ring's pixels removes it.
- A helper process per reading costs 0.3 s or more before any text is read. If reading moves out of process, it has to be a long-lived helper.

**What level 3 already shows** (development runs beside the comparison engine, two asks per case, the `dialog` scene; about $0.08 spent in all, from a frame named `dev-smoke`, not from the baseline's $5.00). The changed region is the dialog and the lines it covers: 523 × 138 pt, 47 words.

| Path and question | Picture | First token | Whole answer | How right | Cost per ask |
|---|---|---|---|---|---|
| DoubleWord look (Qwen3.6-35B) | changed, points | 0.9 to 1.1 s | 1.5 to 1.8 s | 85 to 89% of words | $0.00015 |
| DoubleWord look | changed, pixels | 0.9 to 1.5 s | 1.5 to 2.3 s | 98 to 100% | $0.00019 |
| DoubleWord locate (Qwen3.8-27B) | changed, points | 1.5 to 2.3 s | same | inside the text, 4 of 4 | $0.00009 |
| DoubleWord locate | changed, pixels | 1.4 s | same | one line too high, 4 of 4 | $0.00009 |
| Claude Haiku look | changed, either | 0.4 to 0.5 s | 0.9 to 1.1 s | 96 to 98% | $0.0001 |
| Claude Haiku locate | changed, pixels | 0.4 to 0.9 s | same | 1 px from the centre | $0.00006 |
| Claude Sonnet look | changed, either | 0.4 to 1.0 s | 1.2 to 1.8 s | 98 to 100% | $0.002 to $0.003 |
| Claude Sonnet locate | window, 1024 px | 0.5 to 0.8 s | same | under 1 pt from the centre | $0.002 |

- **Claude Haiku answers first:** about half a second to its first token against about a second for DoubleWord, at about the same price for a small picture. Claude Sonnet costs 15 to 20 times more for the same answer.
- **Pixels help reading here too:** DoubleWord reads the changed region right at pixels and misses one word in eight at points.
- Eight requests in flight slowed DoubleWord's whole answer from about 1.5 s to about 2.1 s. None was refused.
- Holding a call in the ledger costs about 5 ms, and 25 to 60 ms with eight in flight. The first call of a run pays about a second (the ledger opens, the lane loads).
- No row was `warm`: the fixed instruction is far shorter than either provider caches. Caching will only matter once the engine sends a long, stable description of the screen ahead of each question.
- The whole-window `look` rows of these runs are not valid: 300 answer tokens cut the answer in half. The policy now gives 1,500, and every row says when an answer was cut.
- The Mind's path was not measured: J-Prime was not answering on this Mac, and a benchmark starts nothing.

**What the end-to-end run already shows** (two development runs beside the comparison engine, so the times are not baseline numbers; $0.004 spent from `dev-smoke`).

| Scene | Steps | Frames handed over | Looks | Steps understood | Longest the model was behind |
|---|---|---|---|---|---|
| `burst` (10 changes in 1 s) | 11 | 5 | 4 | 3 (the first, change 1, change 10) | about 2 s |
| `dialog` (2 dialogs in 30 s) | 3 | 7 | 6 | 3 | about 3.5 s after each dialog |

- **The gate swallowed the burst.** Of ten changes one frame was handed over during the burst and the next came 1.2 s after the last change. Changes 2 to 9 were never looked at. This is the level 1 finding (small changes do not pass the motion gate) seen from the other end.
- **A dialog was understood about 3.2 to 3.5 s after it appeared:** about 1 s to the first token, then 2 s for the model to write out the whole window. Asking about the changed region instead (level 3: 1.5 s whole answer) is the first thing the engine should do.
- **Half the looks were wasted.** Each step was handed over twice, and the second frame, showing nothing new, was looked at again 2 to 3.5 s later at full price. A look needs to know what changed since the last one.
- Reading the whole window here took about 0.5 s inside the run, against 0.14 s alone in level 2. The baseline will say how much of that is the run's own contention.

**Found while building it** (each is a Phase 1 or Phase 2 input).

1. A window stream is sized from the window's frame at the moment it starts. A window captured while it zooms open gave rings of 962 × 601 and 942 × 589 for the same 960 × 600 window, for the life of the stream.
2. A window that was just made is listed by ScreenCaptureKit with no size for a moment. The stream now refuses it by name ("has no size: it is not on screen") instead of "a ring of no pixels". The test window says it is ready only when the window server reports it on screen.
3. Root cause 2 of Part II needs a check: on this Mac the display stream's frames were delivered at 1440 × 900, not at the backing scale. If so, the detail is lost inside ScreenCaptureKit's scaler, not in the stream's CPU reduction, and the fix is to ask for pixels.
4. Asking macOS what is running took longer than the 2,000 ms limit once (load 30): the stream did not start, as designed. The limit is a policy value.
5. The stream never released its `SCStreamConfiguration` (one object leaked per start). Fixed.
6. `WindowServer`'s CPU cannot be read by this user; rows say `unreadable`. `replayd` can.
7. Budget profile values the operator did not set, chosen here and open to change: at most 600 paid calls a run and 4,000 a baseline.
8. A ring's first complete frame was taken for a heartbeat when ScreenCaptureKit said no region of it changed (nothing came before it). A stream that skips idle frames (the ghost display's) then wrote nothing until the picture changed. Fixed in the ring's one rule: a ring's first picture is always new.
9. A frame handed to a subscriber carries `time.time()` at the moment Python copied it, not when it was displayed or captured. The engine should hand over the ring's times.
10. Red on main before these changes, not caused by them: three tests in `tests/core/test_spend_ledger.py` (they expect a $5.00 provider cap; the policy says otherwise), `test_high_rate_allows_rapid_frames` in `tests/test_vision_intelligence_hub.py`, and one order-dependent test in `tests/core/test_sck_ring_isolation_native.py`.

11. Asked with no thinking setting, Claude Haiku spent every answer token thinking and wrote nothing. The benchmark's Claude calls are now asked as the policy says (`claude_lane.jobs.sight_bench`: no thinking, lowest effort), fitted to each model by the existing `model_profile`. The lane's request builder was split so both use the same code (`claude_lane_transport.asked_as`).
12. The lane's Claude transport drops pictures from a request (`_text_blocks` keeps text only). A hedge of a vision call to Claude through it would answer blind. Level 3 does not use it; the engine must fix it before it hedges.
13. A run from a worktree has no `.env`, so DoubleWord answered 401. A run names the checkout's file with `JARVIS_ENV_FILE` (read by `env_bootstrap`, never sourced).
14. DoubleWord's vision models answer positions on a 0 to 1000 grid (J-Prime's declaration, used here); Claude answers in the pixels of the picture it was sent.

**Found 2026-12-12, building the native parts on a clean machine** (GitHub's Macs; #71318).

15. The capture extension could not be built on a machine set up from the repository alone: its CMake build finds `pybind11` through the interpreter it builds for, and nothing declared it. The builder now names the Python modules each build needs, and `requirements-native-build.txt` pins them.
16. The audio daemon could not be built anywhere new: ONNX Runtime's only published host, `download.onnxruntime.ai`, presents a certificate for `*.azureedge.net`. The archive now comes from an unmodified mirror under the same SHA-256, which SwiftPM enforces.
17. The audio daemon needs a newer Swift than its package declares (see the status checklist's 12-12 follow-ups). GitHub's macOS pool therefore builds with Xcode 27.2, the Mac's own build, on a macOS 27 image.
18. The sight benchmark itself still runs on the Mac: it needs the operator's screen, Screen Recording permission and a real display, which a GitHub Mac does not have [inferred; the first macOS-pool run of the native capture tests will show which of them a GitHub Mac can run].

## Phase 1 baseline (run 2026-12-13)

**How it was run.** Levels 0–3 and end to end, conditions `quiet` (nobody at the keyboard) and `working` (the operator using the Mac as usual: browser, editor, terminal), the test window only, on the Mac (M1, 16 GB, 60 Hz display, mains power, Low Power Mode off, nothing else running: no comparison engine, no JARVIS, no tests). Harness from branch `fix/sight-bench-window-app-nap` at `d39ca9461b` (main `a0d8d9e848` plus two fixes to the test window, below). Spent: **$0.51 of the $5.00** baseline (level 3: $0.25 a condition; end to end: under $0.01). The run files are in `<data>/bench/sight/` (ids in the table at the end of this section); `python -m scripts.benchmarks.sight summary <file>` reads one back.

Every number below is from those runs. Levels 0 to 2 differed between `quiet` and `working` by less than the run-to-run spread, except where a row says otherwise, so one figure is given for both. Level 3 and end to end give both.

### Level 0: capture

| Scene (drawn at) | Captured at | Frames delivered a second | Drawn → in the ring, p50 / p95 | Display time → ring, p95 | CPU: harness / `replayd` / test window (ms a second) |
|---|---|---|---|---|---|
| static | 15 / 30 / 60 | 0.03 (one change a minute) | 38–54 ms (one frame) | 0.8–1.9 ms | 30–35 / 2–12 / 0.5 |
| typing (8 a second) | 15 / 30 / 60 | 7.8 | 20–27 / 27–87 ms | 1.4–1.8 ms | 41–47 / 8–17 / 40–44 |
| scroll (12 lines a second) | 15 / 30 / 60 | 12.0 | 21 / 23–77 ms | 1.2–1.7 ms | 36–38 / 10–12 / 138–142 |
| video (30 fps) | 15 / 30 / 60 | 14.8 / 29 / 30 | 34 / 15 / 19–22 ms (p95 21–65) | 1.7–2.0 ms | 63–87 / 16–37 / 126–139 |
| video (60 fps) | 15 / 30 / 60 | 14.8 / 29 / **56.4** | 34 / 17 / **10 ms** (p95 17) | 1.4–1.9 ms | 80–107 / 16–47 / 209–263 |
| dialog, burst | 15 / 30 / 60 | 0.1–1.3 | 14–55 / 41–80 ms | 1.2–2.0 ms (one 6.0) | 30–37 / 4–14 / 2–14 |

- **The capture core holds 60 fps.** A 60 fps scene captured at 60 fps delivered 56.4 frames a second, and a drawn step reached the ring in 10 ms at the median (17 ms p95). The locked rate envelope (60 while moving, at least 30) is met by today's core in both conditions.
- **The clock holds.** Every frame of every case was inside the lock-4 delivery bound (0 outside), no frame came early, and a frame was in the ring at most 2 ms after its display time (one burst case: 6 ms). The ring was never lapped and nothing was quarantined.
- **What was drawn was captured:** 8 or 9 of about 10,800 video steps were never seen (0.08%); every step of the other scenes was.
- **`skip_idle_frames` made no difference to what was delivered.** With it off, a still window still delivered 0.03 frames a second: ScreenCaptureKit sends nothing new for a still window either way, only heartbeats.
- **A change after a quiet spell is slow to arrive:** 38 to 55 ms for the first changed frame of `static` and `dialog`, against 10 to 21 ms while something keeps moving. The engine's notice target has to be read against this.
- **The harness itself wakes about 1,100 times a second even on a still screen** (30 ms of CPU a second). That is most likely the benchmark's ring listener, not the capture core [inferred]; the engine must not copy it.
- Costs at 60 fps video: `replayd` 47 ms of CPU a second, the harness 106 ms. Today's ring copy and Python read are inside the harness figure.

### Level 1: notice (today's `FramePipeline` motion gate)

| Scene | Steps noticed | Steps never noticed | Notice, p50 / p95 | Frames copied / handed over | Gate CPU (ms a second) | Copied |
|---|---|---|---|---|---|---|
| static | 2 | 0 | 57 ms | 6 / 6 | 0.1 | 0.1 MB/s |
| typing | 2 | **318** | 60 ms | 314 / 4 | 18 | 13.6 MB/s |
| scroll | 2 | **478** | 57 ms | 482 / 4 | 24 | 20.8 MB/s |
| video | 3,588 | 12 | 40 / 73 ms | 1,188 / 1,137 | 33 | 25.7 MB/s |
| dialog | 5–6 | 0–1 | 55 / 91 ms `quiet`; **6.5 / 17 s `working`** | 10–11 / 6–10 | 0.3 | 0.3 MB/s |
| burst | 12–13 | 9–10 | **2.3–3.5 s** / 2.9–4.0 s | 25–26 / 5–7 | 2.5 | 2.2 MB/s |

- **The development finding holds on the baseline: the motion gate hides small changes.** Of 320 typing steps it noticed 2; of 480 scroll steps, 2. Every one of those frames was still copied and hashed (13.6 and 20.8 MB a second).
- **The ring's own word was right.** Its dirty regions covered the pixels that changed in 107 of 107 typing changes, 239 of 239 scroll changes, all dialog and burst changes, and 1,702–1,706 of about 1,720 video frames. It never missed a change; it said "changed" for identical pixels 51 to 56 times a run (48 of them in typing), and for capture noise 6 times `quiet` and once `working`. **Level 1's design question is answered: dirty regions alone are enough for notice; no Metal tile hash is needed** (the third-round blueprint's L1 item is struck unless a later scene shows otherwise).
- **A burst is noticed seconds late.** The gate's debounce holds the next change back, so the burst's changes were seen 2.3 to 3.5 s after they were drawn, and 9 to 10 of 22 never were.
- **One figure differs by condition:** a dialog was noticed in 55 ms `quiet` and in 6.5 s (17 s p95) `working`. It is one scene of a few steps per run; it needs a repeat before it is read as an effect of load.
- The gate thread's own time per frame is small (copy 0.2–0.4 ms, hash 0.7–1.6 ms); the cost is that it runs on every frame and still answers wrong.

### Level 2: read (Apple Vision, the dialog and burst scenes)

Time is the p50 (p95 in brackets). "Words" is the mean share of the expected words read, then how many reads got every word.

| Way, recogniser | Changed region | Crop (400 × 100 pt) | Whole window |
|---|---|---|---|
| In process from the ring, accurate | **20–24 ms** (80–100); 95%, 60% whole | 21–38 ms; 94–96%, 71% whole | 60–108 ms (160–240); 98–99%, 57% whole |
| In process from the ring, fast, at points | 4–5 ms; **47%**, none whole | 4–6 ms; 36%, none whole | 9–17 ms; 39%, none whole |
| In process from the ring, fast, at pixels | 4–6 ms; 85%, 60% whole | 7–12 ms; 83%, 57% whole | 13–57 ms; 89%, 57% whole |
| Swift helper process, compiled, accurate | 175 ms; as accurate above | 171–191 ms | 215–264 ms |
| Swift helper process, interpreted, accurate | 494–518 ms | 493–511 ms | 544–588 ms |

(`live` = the live observer's way, through a PNG; `memory` = straight from the ring's pixels. They read the same; `memory` is 1 to 40 ms faster, most at pixels on the whole window.)

- **Reading the changed region is the cheap read:** about 21 ms against 60 to 108 ms for the window, at nearly the same accuracy (95% of words against 98–99%). The read target (under 150 ms p95 for a dialog-sized region) is met in process.
- **No recogniser here reads every word every time.** Accurate gets every word in 57 to 71% of reads; the misses are a word or two (its worst read found 76% of the words). This is the ceiling a read-only notice can reach; the model or Accessibility has to supply the rest.
- **The fast recogniser needs the display's pixels and is still not enough alone.** At points it read 36 to 47% of the words; at pixels 83 to 89%, in 4 to 12 ms (inside one 60 Hz frame). Pixels, then, for any fast read; and fast is a cheap first pass, with accurate (about 21 ms) as the read that counts.
- **A process per read costs 150 to 500 ms before any text.** Reading must stay in process (or in one long-lived helper).

### Level 3: understand (the dialog scene, 56 asks a path a condition)

| Path (model) | First token, p50 / p95 `quiet` | `working` | Whole answer, p50 `quiet` / `working` | How right | Cost an ask |
|---|---|---|---|---|---|
| Claude, `screen_observation` (Haiku 5.5) | **0.46 / 0.64 s** | 0.47 / 1.07 s | 0.85 / 0.86 s | 99% of words (64–71% of asks every word); inside the target 28 of 28, about 1 pt from its centre | $0.00013 |
| Claude, `hands_vision` (Sonnet 5.5) | 0.65 / 1.58 s | 0.59 / 1.25 s | 1.45 / 1.17 s | 99.7% (86% every word); inside 24–26 of 28 | $0.0026 |
| DoubleWord look (Qwen3.6-35B) | 1.68 / 1.95 s | 1.24 / 1.74 s | 3.49 / 1.70 s | 95–96% of words (33–37% every word; worst ask 40%) | $0.00017 |
| DoubleWord locate (Qwen3.8-27B) | 1.28 / 1.82 s | 1.12 / 1.38 s | 1.36 / 1.17 s | inside the target **18–19 of 28**; 8–16 pt from its centre (p95 83–89) | $0.00009 |

(43 DoubleWord look asks and 28 locate asks a condition: the policy asks DoubleWord fewer shapes. The Mind's path was not measured: J-Prime was not running, and a benchmark starts nothing.)

- **Claude Haiku answers first and more right, at DoubleWord's price.** Half a second to the first token, 99% of words read and the target located every time, for $0.00013 an ask. DoubleWord starts 0.8 to 1.2 s later, reads 95–96% of words, and locates inside the target only two times in three.
- **Claude Sonnet costs 20 times Haiku here** for slightly better reading (99.7% against 99%) and slightly worse locating (24–26 of 28 against 28).
- **DoubleWord's whole answer varies between runs** (3.5 s `quiet`, 1.7 s `working`); its first token does not (1.2–1.7 s). The difference is answer length, not load.
- **Pixels or points for the model:** DoubleWord's median ask read 99% of words at points and 98% at pixels; Claude's read all of them at both. For the model, points are enough on this scene; the fast recogniser (level 2) is what needs pixels.
- Target check: DoubleWord's first token is over the proposed "about 1 s" and its whole answer over "under 2.5 s" at p95 in `quiet`. Haiku meets both.

### End to end (notice → read → understand, cascade DoubleWord then Claude, one run a scene a condition)

| Scene | Steps | Handed over / looked at | Steps understood | Drawn → understood | Longest the model was behind |
|---|---|---|---|---|---|
| dialog, `quiet` | 3 | 6 / 3 | 3 | 7.7 s (a 479-token answer: 6.8 s look) | 9.2 s |
| dialog, `working` | 3 | 6 / 5 | 3 | 1.7 s | 3.0 s |
| burst, `quiet` | 11 | 2 / 1 | 1 (10 superseded) | 1.8 s | 9.0 s |
| burst, `working` | 11 | 4 / 3 | 3 (8 superseded) | 0.9 s | 2.0 s |

- **End to end is bounded by the gate and by DoubleWord's answer length, not by capture or reading.** Capture-to-ring is about 10 to 20 ms and reading about 0.1 to 0.4 s inside the run; the rest is the gate holding changes back and the model writing out the whole window.
- **In a burst most changes are never understood** (8 to 10 of 11 superseded): the gate hands over one or two frames during the burst. The freshness target ("never more than one understand-time behind") is not met.
- These rows are one run each, and the two conditions differ more by chance (answer length) than by load. The engine's before-and-after must run each scene several times.

### What the baseline decides for Phase 2

1. **Notice from the capture source's dirty regions; delete the motion gate.** It misses 99% of typing and scrolling while copying every frame, and holds bursts back by seconds; the ring's word was right throughout. No GPU tile hash is needed for notice (level 1).
2. **Read the changed region in process, accurate** (about 21 ms, 95% of words); the fast recogniser only at the display's pixels and only as a first pass (83–89%); never a process per read. No recogniser reads every word every time, so the reading is a hint for salience, and the model or Accessibility is the authority (level 2).
3. **Claude Haiku first for a screen look, DoubleWord as the cheap second opinion,** not the other way round as the cascade has it today: Haiku is faster to the first token (0.46 s against 1.2–1.7 s), reads more (99% against 95–96%), locates every time (against two in three), and costs the same. This reverses the end-to-end cascade order the harness assumed; it is the operator's call, since DoubleWord-first was a cost choice (level 3).
4. **Ask about the changed region, not the whole window:** the whole-window answers are what made end to end slow (6.8 s for one look).
5. **Capture stays as it is for now:** today's core already meets the locked envelope at 60 Hz. Zero copy and GPU scaling are for cost (the harness's 106 ms a second at 60 fps), not for rate.

### Found while running it (all fixed or recorded)

1. **The test window crashed or stalled about once in three 60 fps video runs.** It asked AppKit for a system font on every step (about 120 times a second) and now and then got nil: inside `drawRect_` AppKit then ended the window (`+[NSApplication _crashOnException:]`, SIGTRAP); inside the step timer the scene stopped and "done" never came. No crash report was written (the crash reporter was not running), and `lldb` cannot attach to this Python (no `get-task-allow`), so it was found with a native backtrace taken in the window itself. Fixed: fonts are made once before the window shows (`d39ca9461b`); the video scene then passed 8 runs of 8. The window also opts out of App Nap (`a3653cb4dc`), so macOS cannot coalesce its step timers.
2. **The checkout's compiled capture extension was about two weeks older than its sources** and lacked a setting #71312 added. Nothing rebuilds it except a JARVIS boot. Run `python -m backend.core.native_build fast-capture-stream` before any sight run (the baseline script does).
3. **A hands-off run locks the screen** at the display's sleep timer, and the harness then refuses, as designed. Wrap runs in `caffeinate -d -i` (display, not only system).
4. **Low Power Mode is set per power source** (`pmset -g custom`): it was off on battery and on on the charger.
5. **A paid run from a worktree had no keys** (finding 13 above, again): DoubleWord answered 401, Claude's lane was off, and the run still ended `ok`, because each path's refusal is a row outcome. Read the outcomes, not the end line; the baseline script now sets `JARVIS_ENV_FILE`.
6. **One `working` end-to-end run handed over no frame of the window for 42 s** (all steps `not_noticed`); the same run repeated a minute later was clean. Levels 0–2 under `working` were unaffected. The discarded run is kept (`20261214T054015Z-507149`). What its rows show: the test window drew all 14 steps on schedule, the same as the clean re-run; each case's pipeline handed over only the frame from before its scene, then nothing; the Mac was less loaded than during the clean run. **Cause, from the operator (2026-12-13):** Terminal, Chrome and Sublime Text were full screen and the operator had switched to another Space, so the test window was not on the screen being shown, and ScreenCaptureKit delivered no new frames of it [operator-reported; consistent with the rows, not recorded by them]. The run still ended `ok`: neither the harness nor today's pipeline says that a window it watches has left the screen. JARVIS live would have been blind the same way, silently.

| Level | `quiet` run | `working` run |
|---|---|---|
| 0 | `20261213T205831Z-99f89b` | `20261214T050420Z-c6ec84` |
| 1 | `20261213T211701Z-3c8421` | `20261214T052250Z-848378` |
| 2 | `20261213T212616Z-800eb4` | `20261214T053205Z-c7d114` |
| 3 | `20261213T213129Z-71381b` ($0.2512) | `20261214T053504Z-955110` ($0.2507) |
| end to end | `20261213T213845Z-94a957` ($0.0015) | `20261214T054156Z-87f083` |

## Locked by the operator, fourth round (2026-12-13, after the baseline)

Every value below lives in `brain_selection_policy.yaml` as each step lands; nothing is hard-coded.

1. **Cascade order: Claude Haiku first.** `screen_observation` (Haiku 5.5) is the primary look: 99% average word recall, every word in 64–71% of asks, located 28 of 28, first token 0.46 s, $0.00013 an ask. DoubleWord is second and the fallback: 95–96% average, every word in 33–37%, located 18–19 of 28, first token 1.2–1.7 s, $0.00017 an ask. A slow primary is hedged to the second at an online tail quantile of its own latency (a P² estimator; `sense_baseline.py` has none today [read], so it is added there and reused). Sonnet 5.5 is escalation only. The Mind (J-Prime on the 5090) plugs in later as one more path. **Prerequisite before any live call is flipped:** `claude_lane_transport._text_blocks` keeps validated image blocks (finding 12), and each role has its own bounded `max_tokens`, so one long answer (the baseline's 479 tokens, 6.8 s) cannot hold a look.
2. **Resolution: points to the models, pixels to the local reader.** A region crop goes to a cloud model at points (1×) by default, and at Retina pixels (2×) only when the local OCR's confidence is under `sight.ocr_confidence_retina_threshold` or the crop is shorter than `sight.small_crop_retina_pt`. The in-process recogniser always reads pixels (fast: 83–89% of words at pixels against 36–47% at points).
3. **Targets (`working` condition).** The column on the right is the baseline against each.

| Measure | Target | Baseline |
|---|---|---|
| Capture | 60 fps moving, never under 30, about 0 when still | met (56.4 fps of 60; 0.03 fps still) |
| Notice, moving | ≤ 35 ms p95 | video 17 ms; **typing and scroll 23–87 ms p95 from capture alone**: not met by capture as it is |
| Notice, first change after a still spell | ≤ 65 ms p95 | 41–80 ms p95: at risk |
| Read, changed region | ≤ 100 ms p95 | 80–100 ms p95 (accurate, in process): at the edge |
| Understand (Haiku, changed region, streamed) | first token ≤ 0.65 s p50, ≤ 1.10 s p95; whole answer ≤ 1.0 s p50, ≤ 1.8 s p95 | first token 0.46–0.47 / 0.64–1.07 s, met; whole answer p50 0.85 s, met; p95 not yet read out |
| Freshness during `burst` | at most one understand-time behind | not met (8–10 of 11 superseded) |
| Wake-ups on a still screen | < 5 a second | the harness: about 1,100 a second; the engine's own not measured yet |

4. **Data terms: a hard gate, fail closed.** `sight.continuous_egress_terms_verified: false` blocks continuous live cloud sight until the operator has verified Anthropic's commercial API terms and DoubleWord's (retention, training use) and set it `true`. Local-only work is not held by it: Step 1b part 2, notice from dirty regions, Accessibility and region OCR, scene state, `jarvis-sightd`.
5. **"Stop looking" hotkey: yes.** A global macOS hotkey, set in policy, beside voice and the cockpit, revokes every sight lease with no grace, in under 50 ms, with the microphone muted or the cockpit hidden.

**Three baseline findings to close before live egress.**
- The transport and `max_tokens` prerequisite of decision 1, with prompts in a stable prefix order (fixed rubric, then running scene state, then the crop), so the provider's prompt cache can warm.
- The 42-second blind `working` run (finding 6 of "Found while running it": the window was on another Space). Phase 2a gets a stream liveness watchdog, and both the engine and the harness record whether the watched window is on the screen being shown (a window off screen is said as that, not as "nothing changed"; a benchmark case it spoils is marked, not `ok`). When a running stream has delivered neither a frame nor a heartbeat for `sight.stream_stall_timeout_s`, it is said through `recurring_failure` (kernel audit K6) and the `SCStream` is restarted cleanly, so JARVIS is never silently blind while the recording indicator is lit.
- Stale native builds and single runs. The process already loads the capture extension only through `backend/vision/capture_extension.py`, which never loads a build older than its sources (`native_build.stale_reason`); the benchmark's level 0 imported the module directly and went around it (`scripts/benchmarks/sight/level0.py`, `extension()`), which is how the baseline met a stale build. Fix: level 0 asks `capture_extension`, no second checker. And Phase 2's before-and-after end-to-end runs repeat each case `sight_bench.e2e_repeats` times (at least 5, seeded; median, p95 and MAD reported), under `caffeinate -d -i`, refusing at start when the keys `JARVIS_ENV_FILE` names are missing.

**Order from here.** Merge #71331 and #71330 in the agreed queue order; Step 1b part 2 (the operator's Chrome and Safari probes); then Phase 2 in the baseline's order. The Metal tile hash is struck unless later telemetry asks for it.
- **2a, notice:** the Python dHash motion gate deleted; notice from ScreenCaptureKit's dirty regions, event-driven (under 5 wake-ups a second when still); the settled-capture noise rule (at most `sight_bench.noise_levels` levels); a two-state caret filter; the liveness watchdog. Regions are merged only while the merged box wastes little: `Area(hull(A, B)) ≤ α · (Area(A) + Area(B))`, α from policy, so two small changes in opposite corners never become one whole-window crop. A crop is padded out to whole text lines, so no word is cut. One mapping between points, Retina pixels and DoubleWord's 0–1000 grid, used everywhere.
- **2b, understand:** changed-region crops; Haiku first, DoubleWord hedged; streamed; one look in flight, the newest frame wins (a look in flight is preempted by a newer change); a settle detector with two regimes (no added lag on a step change such as a dialog; adaptive coalescing for continuous scroll or typing); a damped PI controller holding spend to its budget; prompt prefix order for caching; the stop-looking hotkey.
- **2c, read:** Accessibility first, then in-process accurate OCR of the region (about 21 ms); redacted running scene state; learned salience; the egress audit log.
- **2d, the host:** `jarvis-sightd` in Swift; a bounded three-slot zero-copy `IOSurface` ring (at most 150 MB wired on this 16 GB M1); GPU scaling; the legacy ring deleted.

## Phase 2b as built: understand (2026-12-14)

`backend/vision/understand/`, one unit per locked part, every bound in `sight.understand` (policy):

- **Crops** (`crops.py`): the change notice's regions (#71336) cut from the kept frame at points, and at Retina pixels only under `sight.small_crop_retina_pt` or `sight.ocr_confidence_retina_threshold` (decision 2). More than `max_crops` regions go as the one box holding them. The frame's pixels per point is the capture source's own word, per delivery (ScreenCaptureKit's frame-info scale, through the ring), carried by the notice (`FrameData.scale_factor`, which the ring path had stamped 1.0); a delivery that does not say keeps the last scale said, and a source with no ring keeps its frame's own.
- **Settle** (`settle.py`): a CUSUM over the gaps between changes chooses the regime. A step after quiet is asked about at once; a run of changes waits `coalesce_factor` EWMA gaps for the motion to stop, never past `max_coalesce_s` (freshness).
- **One look in flight** (`latest.py`): a newer change cancels the look in flight (M/G/1/1, preemptive).
- **Hedge** (`hedge.py`): Haiku (`screen_observation`) first; DoubleWord (`screen_understand_second`) too when Haiku fails or passes the `quantile` of its own answer time, a P² estimate now in `backend/core/streaming_quantile.py` (#71343; `sense_baseline` re-exports it, so the desktop engine imports no O+V); the first good answer wins. A Haiku cut off by the hedge, or out of time, still teaches its tail at the time it was cut (right-censored, so a slow spell never vanishes from the tail); a refusal teaches nothing.
- **Spend** (`spend.py`): a damped PI controller fed by the spend ledger's own total for the job (`spend_ledger.job_spend`: settled at cost, in flight at its hold -- a hedge's losing leg and a cancelled look included; sight's jobs are held at their ceiling, `allocator.hold_at_ceiling`), its EWMA rate against `budget_usd_per_hour` (operator: $0.20/h; pool `sight_understand` $1/day) spaces the looks between `min_gap_s` and `max_gap_s`. Anti-windup: no integration while the brakes are full, and the integral bleeds to 0 and stops there under budget; an unreadable ledger is full pressure. Phase 2c's salience bar reads the same pressure.
- **Prompt order** (`lanes.py`, shared with the benchmark's `ask.py`): instruction (cache-marked), the running context, the crops, the question; `max_tokens` bounded by the role (`claude_lane.jobs.sight_understand`). DoubleWord's request body comes from `voice_brain_lane.doubleword_body` (#71343), not from O+V's provider.
- **Privacy**: every crop passes `frame_gate.evaluate_frame_egress` as caller `sight_understand` (strict profile) with the window's facts; the TOCTOU mark is (stream epoch, frame number), so a frame that changed during the check is refused. The stage will not start for the operator's screen while `sight.continuous_egress_terms_verified` is not `true` (decision 4); only the benchmark's own test window is exempt.

Not yet: the stage runs only in the benchmark (`end-to-end --design phase2b`, operator's choice 2026-12-14), not live; a display-wide stream's crops are refused (a crop is checked against one window's facts until 2c maps regions to windows); the stop-looking hotkey is its own PR (merged as #71339, 2026-12-14). It first ran live in the benchmark on 2026-12-15, after #71342 (see "Merged 2026-12-15").

## Merged 2026-12-14

In merge order, each as its own merge commit:

| PR | What | Phase |
|---|---|---|
| #71330 | The test window makes its fonts once and opts out of App Nap; the harness never loads a stale capture build | baseline |
| #71331 | The Phase 1 baseline results (this file) | baseline |
| #71333 | Pictures reach Claude through the lane (validated image blocks kept); each job's `max_tokens` bounds its requests | fourth round, decision 1 prerequisite |
| #71335 | One supervisor owns each capture stream's liveness and restarts it (a stall is said through K6, never silent) | 2a (bug 3) |
| #71336 | Notice from the capture source's dirty regions; the dHash motion gate is deleted. Wasted-area clustering, line-snapped padding, the noise rule, a two-state caret filter | 2a (bug 1) |
| #71337 | Understand from the changed regions' crops: Haiku first, DoubleWord hedged, streamed, latest wins, spend controller, egress gate (see "Phase 2b as built") | 2b |
| #71339 | "Stop looking": one capture gate before all 58 direct capture sites (AST-enforced), revoke of every sight lease (epoch + pause latch), audit and confirmation, and the global hotkey in its own helper process (press to stop about 3–24 ms, measured live) | fourth round, decision 5 |
| #71340 | The voice-unlock lock probe no longer runs `screencapture -c` (it put the whole screen on the operator's clipboard) | found during #71339 |
| #71332 | A window's identity is the window server's exact id, never a frame match (an Incognito window stacked on a normal one took its id) | found during Step 1b part 2 |

**Combos (operator-confirmed):** stop `ctrl+option+cmd+escape`, resume `ctrl+option+cmd+return` (`sight.stop_looking`). The hotkey starts with JARVIS's next boot.

**Owed after these merges.**
- Live at the Mac: ~~`end-to-end --design phase2b`~~ (done 2026-12-15, see below); level 1 re-run for typing and scroll (kept frames should now track captured ones); wake-ups on a still screen (target under 5 a second); the end-to-end p95 and freshness during `burst`.
- The local comparisons for #71333–#71337 (merged without them, by the operator's word).
- 2a, not yet built: one mapping between points, Retina pixels and DoubleWord's 0–1000 grid (today only a `grid` field in `understand/lanes.py` [read]); what to do when a watched window leaves the shown screen (open question 5 below).
- Stop looking: the HUD app shows no `sight_stopped` / `sight_hotkey_unavailable` yet (voice and the event spine carry them); Windows and Linux hotkey helpers.

## Merged 2026-12-15

| PR | What | Phase |
|---|---|---|
| #71342 | A window named by its exact window-server id is found whatever its kind. The benchmark's test window is borderless (`AXUnknown`), so the screen gate had refused every crop as `ax_unavailable`: 2b's live path had never worked, on main before #71332 too | 2b, found by the live run |
| #71343 | The desktop engine imports no O+V again (D2): `P2Quantile` moves to `backend/core/streaming_quantile.py`, and DoubleWord's request body comes from `voice_brain_lane.doubleword_body`. Also two other red tests | 2b follow-up |
| #71347 | main's last 9 red tests: the DoubleWord and Claude daily caps back to $5.00 (`1437587dbf` had raised them to $6.00), the state-folder resolver imported the either-name way at every site (a last resort for runnable files; the audio host could not start when spawned by path), contract-checked test doubles | testing |

### The first live 2b run (2026-12-15, `20261215T000509Z-0dd9fd`) [measured]

Quiet condition, AC power, Low Power Mode off, $0.0004 spent. Before #71342 the same run (`20261214T235246Z-364120`) made no look at all.

| Scene | Understood | Time |
|---|---|---|
| dialog | 3 of 3 steps | first token 524 ms p50 / 592 ms p95; whole answer 880 ms p50 / 928 ms p95; the run's first look 2.59 s |
| burst | 2 of 11 steps | newest change wins, plus look spacing; up to 2.1 s behind; one crop refused, its reason not recorded |

Notice in this run: 94–130 ms p95, against the 35 ms target.

**Owed after these merges** (replaces the list above):
- Live at the Mac: the level 1 re-run for typing and scroll; wake-ups on a still screen (target under 5 a second); repeated end-to-end runs for the p95 and freshness during `burst`; why one burst crop was refused.
- The local comparisons for #71333–#71337.
- 2a: one mapping between points, Retina pixels and DoubleWord's 0–1000 grid; what to do when a watched window leaves the shown screen (open question 5).
- Stop looking: the HUD's display, and the Windows and Linux hotkey helpers. On GitHub's machines, `test_stop_looking` and `test_global_hotkey` fail on Linux and `test_sight_bench_core` needs a no-Quartz skip on its Macs (the next PR).

### Progress (estimate, 2026-12-15)

No official measure, so 13 milestones with partial credit where something is built but not finished:

| Milestone | Status | Credit |
|---|---|---|
| Phase 0: instrument fixes and harness | ✅ #71313 | 1 |
| Step 1a: protected apps never captured | ✅ #71312 | 1 |
| Step 1b part 1: protected-web-page rules | ✅ #71314 | 1 |
| Phase 1 baseline | ✅ #71330, #71331 | 1 |
| Live-egress prerequisites (pictures through the lane, `max_tokens`, no stale build) | ✅ #71333, #71330 | 1 |
| 2a notice | 🟡 dirty regions, motion gate deleted, liveness supervisor (#71335, #71336); missing the points/pixels/0–1000 mapping and a window leaving the screen | 0.8 |
| 2b understand | 🟡 works live in the benchmark (#71337, #71342, #71343); bursts do not keep up, not live for real use | 0.8 |
| Stop-looking hotkey | 🟡 macOS (#71339); missing the HUD's display, Windows and Linux | 0.8 |
| Live measurements owed at the Mac | 🟡 the 2b run is done; missing the level 1 re-run, still-screen wake-ups, repeated end-to-end runs | 0.25 |
| Step 1b part 2: Chrome and Safari probes | ❌ design approved, not built | 0 |
| 2c read: Accessibility first, region OCR, scene state, salience, egress audit log | ❌ | 0 |
| 2d host: `jarvis-sightd`, zero-copy ring, GPU scaling, legacy ring deleted | ❌ | 0 |
| Data terms verified (before continuous live sight) | ❌ the operator's check | 0 |

**7.65 of 13, about 59%.** Against the seven targets, 2 are met (capture rate; understand speed, dialog, warm), 2 are not (freshness during bursts; notice at p95, 94–130 ms against 35 ms), and 3 are not measured yet (notice after a still spell, read time for a changed region, wake-ups on a still screen). The biggest pieces left are 2c and 2d.

## Still open (after the baseline)

1. ~~Retina pixels or points~~: decided, fourth round, decision 2.
2. ~~The final latency targets~~: decided, fourth round, decision 3.
3. The data terms for the DoubleWord and Claude accounts (retention, training use): now a policy gate that fails closed (fourth round, decision 4); open until the operator verifies the terms.
4. ~~Whether "stop looking" also needs a hotkey~~: yes, fourth round, decision 5.
5. ~~Why the `working` run `20261214T054015Z-507149` was blind for 42 s~~: the test window was on another Space (finding 6). What JARVIS should do when a watched window leaves the shown screen (say it, follow it, or watch the display) is a Phase 2a design question.

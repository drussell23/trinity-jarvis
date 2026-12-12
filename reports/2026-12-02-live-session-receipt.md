# Live session receipt: main f8c3510e84, 2026-12-02 18:59–19:24

**Sources** (read only, after JARVIS stopped):
- kernel log `~/Library/Logs/JARVIS/supervisor-20261202-185936.log` (2,900 lines);
- O+V session `.ouroboros/sessions/bt-2026-12-03-030150/debug.log`;
- `loop-stalls.log`;
- the voiceprint hashes taken before boot;
- the operator's screenshots (19:07–19:09) and terminal output.

## Verdict
**Blocked at step 1.** The kernel never admitted O+V. The O+V the cockpit showed was a second one that `ov` booted by itself, outside the kernel. A–C cannot be graded on it. The session ended at 19:24:04 with a hard crash (P0, below).

## Findings
| # | Sev | What | Evidence | Root cause |
|---|---|---|---|---|
| F0 | **P0** | Kernel aborted with SIGABRT when the Mac was plugged in | 19:24:03 `[PowerLeases] AC`; then `OC_PythonException … Events._observe.<locals>.<lambda> … did not return None, expecting void return value` | `power_source.Events._observe` registers `lambda _note: self.changed()` as an NSNotificationCenter block. `changed()` returns the new `PowerReading` when the reading changed. PyObjC refuses a value from a void block, raises into ObjC, and the uncaught NSException aborts the process. It needs only one real power or thermal change. **The same class of bug exists at three more sites:** `sovereign_governor.py:145` returns `on_thermal_change()`'s value; `macos_space_detector.py:671` returns `callback(...)`; `lifecycle_controller.py:459` calls `asyncio.create_task` off the loop, which raises inside the block. |
| F1 | P0 | O+V deferred and never asked again | 19:01:13 `[OvSibling] deferred: the memory authority refused 1500 MB … Insufficient headroom`; no later OvSibling line in 23 min | The broker signals an admission change only on a phase move, a returned grant, or a pressure-tier change. Headroom changing inside a tier signals nothing. |
| F2 | P0 | `ov` booted its own O+V | pid 87061 `ouroboros_battle_test.py --headless`, child of `ov` (pyenv python), about 860 MB RSS | `thin_client.ensure_daemon` cold-boots when no socket is live. It never asks whether a live kernel has deferred O+V. It also runs under `~/.pyenv` python, not `~/.jarvis/venv`. |
| F3 | P1 | Claude 401 in O+V | debug.log 19:06:37 `401 invalid x-api-key`. Verified: the `.env` key → 200; the `backend/.env` key → 401 (key suffixes withheld) | `ouroboros_battle_test._load_env` loads `.env` and then `backend/.env`, with API keys forced to override, so the stale file wins. The kernel reads `.env` only. The operator removed the stale line. |
| F4 | P1 | The cockpit says "anthropic is out of credit" for a 401 | debug.log 19:05:49 `[Capability] unfunded — anthropic is out of credit` | Any dry lane is reported as "out of credit": the provider's error kind is not carried through to `capability_state._decide`. |
| F5 | P1 | Every lane was dry | DoubleWord: `unpriced: … not in paid_model_prices (2026-11-22.1)`; local `qwen2.5-coder:7b`: `LocalLatencyLockup … budget=39000ms` | DoubleWord's models are missing from the price table. The local model times out under 87–90% memory pressure with Low Power Mode on. |
| F6 | P1 | 12.16 s event-loop stall | 19:08:17 `stall #31, worst 12.16s`. Not dumped: the sampler cap of 8 in 900 s was reached at 19:04:30. Discord's heartbeat traceback caught the loop in `file_watch.py` `drain` | Not yet known. Page-ins ran at 957/s at the time. Needs a dump; the sampler cap hid the worst one. |
| F7 | P2 | The truth line shows a literal `[dim]` | Screenshots | Markup passed through as text. |
| F8 | P2 | The greeting says "verbs or plain words both work" | `conversation_orchestrator.py:70` | Hand-written text contradicting Item 2. |

## Sections
- **Boot.**
  - Audio daemon: PASS. Restored from the build cache, same sources and toolchain.
  - O+V admission: FAIL (F1).
- **A, cockpit:** INCONCLUSIVE. It ran against the rogue O+V (F2), so nothing there says anything about the kernel's.
- **B, burst wait:** NOT RUN. The kernel's O+V never ran, so there were no `work burst` lines and no `burst_grant.json`.
- **C, chaos:** NOT RUN. Superseded by F0.
- **D, Item 7:** NOT EXERCISED.
  - 84 VoiceLoop lines, all `not addressed to an assistant: ignored` (room speech of 1–68 words).
  - No `taken without the name` and no `not the owner's voice`.
  - The logs show no JARVIS question left open for an answer. The steps were either not tried or never reached a question.
- **E, no learning from rescued turns:**
  - PASS for "no calibration pollution". `voiceprint_ledger.jsonl` and `enrollment_progress.jsonl` match the before hashes exactly; the ledger was last written Nov 30.
  - Vacuous, because no turn was rescued.
- **Loop health.**
  - 77 stalls, worst 12.16 s.
  - Availability dipped to 60.6% during boot (19:00:32) and later held at about 91–95%.
  - Memory tier: `elevated → emergency` at 19:00:31.

## Next
Fixes in this order:
- **F0:** one void-callback boundary for every PyObjC block, plus a static guard;
- **F1 + F2:** admission that follows headroom; an `ov` that knows about the kernel;
- **F3 + F4:** one `.env` loader; typed provider errors;
- **F6–F8.**

F5 (pricing DoubleWord, and the local lane under pressure) is the operator's decision. Then rerun Sections A–E.

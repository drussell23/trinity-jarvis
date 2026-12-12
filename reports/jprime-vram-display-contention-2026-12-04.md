# J-Prime VRAM vs. the shared host display: green-box flicker (2026-12-04)

**Host:** Windows 11 Hyper-V VM with an RTX 5090 shared from the host through
GPU-PV (32,607 MiB; driver 621.01), 24 GB RAM, 8 vCPUs. The operator uses it
remotely: Sunshine (NVENC encode) streams to Moonlight. The physical host's
own desktop runs on the same card.

**Status (corrected 2026-12-08):** mitigated, and the fix is built. J-Prime is
stopped and its self-healing task is disabled. The launcher now refuses to load
any plan that would leave less than the host-safe reserve free (§6). The local
lane stays off until the live check in §7 passes on the host.

> **Correction, 2026-12-08.** The first version of this report said the
> corruption was confined to the Moonlight stream ("the desktop itself was not
> reported broken"). That was wrong. The physical host's operator reported, with
> a photo of the host's own monitor, that **Chrome on the physical host**
> flickered solid green blocks as soon as J-Prime loaded. The cause is not only
> Sunshine's encoder inside the VM. Under GPU-PV the host's own desktop (DWM, the
> browser's GPU compositor) draws from the same VRAM, and the VM left it 2.2 GiB.
> A reserve that applies only while Sunshine runs would not have protected it.
> §1, §3 and §6 are rewritten to match.

## 1. Symptom

As soon as J-Prime loaded its model:

* the **physical host's monitor** showed solid green blocks across Chrome
  (operator report with a photo, 2026-12-04 16:15);
* the Moonlight stream of the VM flickered with green boxes.

Both stopped when J-Prime was stopped.

## 2. Measurements

All numbers come from `nvidia-smi` inside the VM. Under GPU-PV it reports the
**whole card**, host usage included: the "no engine" row was 2,052 MiB, and on
2026-12-08 the same state read 4,034–4,096 MiB while the host was busier.

| State | VRAM used | VRAM free | Notes |
|---|---|---|---|
| No engine (2026-12-04) | 2,052 MiB | ~30.1 GiB | baseline: both desktops + Sunshine |
| J-Prime, reserve 2,300 MiB (the tuned config) | 29,959 MiB | **2,229 MiB** | host and stream flicker |
| J-Prime, reserve 5,300 MiB | 26,935 MiB | 5,253 MiB | context collapsed to 4K/slot |
| J-Prime stopped, task disabled | 2,059 MiB | 30,129 MiB | after mitigation |
| No engine (2026-12-08) | 4,034 MiB | 28,154 MiB | the host was using ~2 GiB more |

What the engine held in the tuned config:

* **Weights:** `orcarouter_Qwen3.8-27B-Uncensored-Q6_K.gguf`, 21.9 GiB.
* **MTP speculative draft and compute buffers:** about 3.0 GiB
  (`draft_overhead_mib` 3,036 in
  `%LOCALAPPDATA%\JARVIS\jprime\state\vram-calibration-8000.json`).
* **KV cache:** q8_0, 3 slots of about 31K tokens each.

## 3. Root causes

1. **The physical host draws on the same VRAM, and nothing reserved room for
   it.** With GPU-PV and no partition limits, the guest can allocate almost the
   whole card. The host's desktop compositor and its browser's GPU process then
   run short, and the host's own screen corrupts. Sunshine's capture and encoder
   inside the VM compete for the same remaining memory. That second effect is
   what the first version of this report described, and it is the smaller part.
   Evidence: the timing (both displays broke when the model loaded and recovered
   when it stopped) and the 2.2 GiB left. The threshold has not been measured;
   see §7.
2. **The reserve was tuned against the wrong signal.**
   `JPRIME_VRAM_RESERVE_MB=2300` was set by watching llama-server's own speed
   (decode fell from about 130 to about 20 tok/s when it spilled). That protects
   inference. Nothing protected either display.
3. **The VM hides the evidence.** Under GPU-PV, `nvidia-smi` reports
   per-process VRAM as `N/A` and the "shared GPU memory" counter reads 0. The
   guest cannot see the host's processes, only the card's total free memory.
4. **The sizing gave up context before slots, with no floor.** At a 5,300 MiB
   reserve, `Get-DynamicCtx` kept 3 slots and cut `-c` to 12,288 (4K per slot).
5. **Restarts read the calling shell's environment.** A restart from a shell
   older than the user's `JPRIME_ENGINE_*` settings launched with no preload and
   default flags.

## 4. Current state and what it affects

* **J-Prime is off.** llama-server is stopped and the scheduled task
  "J-Prime Engine (8000)" is **disabled**.
* **O+V** routes to the paid lanes (`backend/core/paid_lanes.py`).
* **JARVIS boot.** `trinity_siblings` requires J-Prime only when
  `JARVIS_LOCAL_PRIME_ENABLED` is truthy, and it is unset in `JARVIS\.env`. An
  offline J-Prime is reported, not fatal. This was checked in the code, not by a
  boot.
* **Trinity learning loop.** Auto-train is off (`JARVIS_GRPO_AUTOTRAIN_ENABLED`).

## 5. What the card can hold with the host protected

Measured with `llama-fit-params` on 2026-12-08, with 27,968 MiB free and a
7,168 MiB reserve (the policy defaults in §6, Sunshine running):

| Q6_K rung | Total context that fits | Per slot |
|---|---|---|
| MTP on, any slots, any KV type | none (fit-params falls to its 4,096 minimum) | – |
| MTP off, 3 slots, q8_0 KV | 32,256 | 10,752 |
| MTP off, 2 slots, q8_0 KV | 36,352 | 18,176 |
| **MTP off, 1 slot, q8_0 KV** | **41,216** | **41,216 → capped at 32,768** |
| MTP off, 1 slot, q4_0 KV | 72,960 | 72,960 |

So the existing Q6_K can run with 32K context and the full reserve, but only
without MTP. Decoding without MTP was measured at about 58 tok/s on 2026-12-04,
against about 136 with it. Keeping MTP with the host protected needs a smaller
quant: the weights must shrink by roughly the 3 GiB that MTP costs. A Q4_K_M of
the same fine-tune is the obvious candidate. It is not on disk, and whether it
keeps the MTP layer depends on how it was converted. Check both before relying
on it.

## 6. The fix (jarvis-prime)

* **One policy, three reserves** (`config/jprime_vram_policy.json`,
  `jarvis_prime/engine/vram_policy.py`):
  * `wddm_floor_mib` (1,024) always applies;
  * `host_shared_reserve_mib` (5,120) applies whenever the VM is a GPU-PV
    guest, whether or not anyone is streaming. The guest is detected by the
    host driver projected into `HostDriverStore`;
  * `stream_display_reserve_mib` (1,024) applies while a Sunshine-class
    process runs.

  On a dedicated or headless host only the first applies. Every value can be
  overridden by an env var, and none is hardcoded in the launcher.
* **Joint solver** (replaces `Get-DynamicCtx`). It holds `free after load >=
  reserve` and `ctx/slot >= min_ctx_per_slot` (16K), and reaches for the
  target (32K) first. It sheds in the policy's order: slots, then matched KV
  quantization (`q8_0` → `q4_0`), then MTP, then the next model in
  `model_ladder`. If nothing fits, it refuses and logs each rung's arithmetic.
* **Post-load check.** After the load, the launcher measures what is actually
  free. On a breach it records the deficit in the calibration file, stops the
  engine and retries one rung lower (at most `max_post_load_retries`). After
  that it stops for good. The old code served anyway.
* **The same floor everywhere.**
  * The engine's runtime admission headroom is now the live reserve.
  * `/health` reports it.
  * A lease grant carries it (`host_floor`).
  * `scripts/engine/gpu_lease.py` exports `JPRIME_GPU_BUDGET_MIB` and
    `JPRIME_HOST_FLOOR_MIB` to the job and watches free VRAM. A job that holds
    the card below the floor past the grace period is terminated (exit 76).
* **Environment-safe restarts.** `jprime_engine.ps1` replaces the calling
  shell's `JPRIME_*` values with the persisted Machine/User ones unless
  `-AllowProcessEnv` is passed. It logs the full plan receipt on every start.
* **Tests.** `tests/engine/test_vram_policy.py` covers the reserve split, shed
  order, refusal, post-load step-down under injected overshoot, lease watchdog
  and termination, and stale-shell immunity (it runs the launcher's own
  function).

**Optional hard wall on the Hyper-V host.** `Set-VMGpuPartitionAdapter` has
`-MinPartitionVRAM`, `-MaxPartitionVRAM` and `-OptimalPartitionVRAM`. They are
not in MiB but on a 0 to 1,000,000,000 scale of the adapter. Community
reports disagree on whether NVIDIA's GPU-PV driver honours them as a hard limit.
Treat them as defense in depth only once a test shows they cap what the guest
can allocate. The software floor above does not depend on them.

## 7. Before re-enabling

1. Run a one-shot start with the existing Q6_K (no task). Confirm on the
   **physical host's monitor** and in Moonlight that nothing flickers, and that
   `nvidia-smi` shows at least the reserve free.
2. If it is clean, lower the reserve step by step to find the real threshold,
   or keep the defaults. A threshold found this way replaces the guess in the
   policy file.
3. Only then: `Enable-ScheduledTask -TaskName "J-Prime Engine (8000)"`.

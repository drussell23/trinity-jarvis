# #6: one spawn seam, and a boot that never holds the loop (design)

Root causes are in `2026-11-25-live-rca_loop_stalls.md`. The live session had 52 loop stalls, the worst 5.10 s, and
availability fell to 47.7% during boot. The other sessions agreed the file split on 2026-11-26.

## 0. What I measured before designing, and why it changes the plan

The report's proposed seam overrides the loop's `_make_subprocess_transport`, so every
`create_subprocess_exec` (530 call sites, Playwright's included) forks on a worker thread. Before building it, I
measured `fork` in a scratch process of kernel-like size (2.5 GB resident, every page touched), five runs each:

| How the child is created | Spawn time | Worst gap seen by another thread |
|---|---|---|
| `Popen` on the loop thread | 11.5 ms | 6.5 ms |
| `Popen` on a worker thread | 5.9 ms | 3.0 ms |
| `os.posix_spawn` on a worker thread | 2.9 ms | 2.0 ms |

A large but **compact** process forks in milliseconds. The live kernel's stall was 1.17–1.48 s for one Playwright
`create_subprocess_exec`. The difference is the kernel's state at the time: 3.3 GB private with only 0.5–1.3 GB
resident (70–85% compressed or swapped), many threads, and many mappings. A fork has to walk and mark every
mapping. On macOS, CPython's `_posixsubprocess` fork path is believed to keep the GIL until `fork()` returns, which
would make a worker thread no help at all. `os.posix_spawn` is believed to release the GIL around the call, and on
macOS it never copies the parent's address space. Both beliefs are unconfirmed.

So the mechanism is chosen **on live numbers**, not assumed. If the GIL is held through the fork, moving it to a
thread buys little. This is the same "instrument first" rule the operator set for #7.

## 1. The spawn seam (PR 6a): one place every child is created, measured, recorded and reaped

- **One seam.** The kernel's event loop becomes a subclass of the default loop. Python 3.11's `asyncio.Runner`
  takes a `loop_factory`, and `unified_supervisor.py:98467` (`asyncio.run(...)`) becomes
  `Runner(loop_factory=...)`. The subclass overrides `_make_subprocess_transport`, which every `create_subprocess_*`
  goes through, Playwright included. The existing `bounded_subprocess.run_bounded*` goes through the same seam.
  - **How it builds the transport:** the child is created by a pluggable spawner, then handed to CPython's own
    `_UnixSubprocessTransport` through a subclass whose `_start` adopts the ready `Popen`. Pipes, the child watcher
    and `create_task` all stay on the loop thread, unchanged. Only the creation moves.
  - **The spawners**, chosen per call by policy and capability, never by name:
    1. `thread`: `Popen` on a worker thread (works for every argument set).
    2. `posix_spawn`: when the call needs nothing it can't express: no `preexec_fn`, no `cwd` (Python doesn't
       expose `addchdir_np`), `start_new_session` mapped to `setsid=`, and the default non-inheritable fds
       (PEP 446) standing in for `close_fds`.
  - The policy (`spawn:` section) says which spawner is preferred. A call the preferred spawner can't express falls
    to `thread`, and the log says why.
- **Measured at the seam, for every child.**
  - What's recorded: the spawn's wall time, which thread it ran on, the loop's own lag sampled during it, and
    resident vs private memory at that moment, in the stall log and the turn trace.
  - **This is what decides between the spawners** in the next live session. It needs no instrument beyond the seam.
- **A ledger of children** (`owned_process`, in StateDirs, 0600): each child's pid, process group, start time and
  what started it.
  - **Reaped at kernel exit:** process group, TERM then KILL, bounded, as `bounded_subprocess._reap` already does.
  - **Swept at the next boot:** a recorded group whose leader is still alive is checked against its recorded start
    time (so a reused pid is never touched), then reaped. That closes the 12-hour `say` gap, a child orphaned when
    the kernel itself died.
- **The guard test changes shape.** `tests/core/test_no_spawn_on_event_loop.py` checks that the kernel's loop
  class is the seam's, and that a `create_subprocess_exec` through it (with a stand-in slow spawn) leaves the
  loop's worst gap under the bound. It no longer checks a list of 14 function names.
- **Policy section:**

  ```yaml
  spawn:
    prefer: thread | posix_spawn
    max_loop_gap_ms: ...
    sweep_at_boot: true
  ```

  The gap bound is the one the stall sampler already uses, so no second number is introduced.

## 2. Boot builds nothing on the loop (PR 6b)

Each item below is the same defect, synchronous construction or import inside an `async` function. Each moves
through the **one** existing offload seam (`async_offload` / `cooperative_fs_io.offload`), never as a one-off fix.

| Cause (report) | Where (main `332e7e716c`) | Change |
|---|---|---|
| 5.10 s worst: the agentic runner built inline | `agentic_task_runner.py:397` `_check_component_availability` (~20 imports), called from the supervisor | the availability check and construction run off the loop; `module_identity.unify` added (it was loaded twice, so two runners were built) |
| 28,000-line import for three names | `web_research_service.py:422` | lazy, on first research, off the loop |
| langfuse client built inside the governance stack | `governance/comms/langfuse_transport.py:89` | built off the loop on first send |
| Playwright/Chromium forked at boot | `browsing_agent.py:92-98`, started through `jarvis_bridge` | started on the first browsing action (and through the seam) |
| Window-server display query on the loop, on every Space change | `situational_awareness/core_engine.py` → `native_display.py` | displays come from the desktop-watch event that triggered the scan, or a read off the loop; the always-true "changed" check (a timestamp in the hash) is fixed |
| First spoken turn builds the 10,489-line command processor | `mac_voice_loop.py:1735` `_default_processor()` | built off the loop at `install()`, before the microphone opens (only `install()` and `_default_processor`, as agreed with `trinity-ai-d3`) |
| yabai health probed synchronously on the loop | `yabai_spatial_intelligence.py:235` `yabai_health_sync()` | the async version `desktop_truth` already provides |
| screencapture fallback: PIL encode and artifact writes on the loop | `lean_loop.py:1609-1667` only (agreed with `trinity-ai-af`) | spawn through the seam; encode and writes off the loop |

**A boot test** that fails when any stretch of loop work between two awaits runs past the policy's
`max_loop_gap_ms`. It's measured with the same loop-lag probe the stall sampler uses, over a boot of the real
initializers with their external effects stubbed. This catches the *next* blocker, instead of fixing frames one
at a time.

## 3. Fewer GIL holders at once during boot (PR 6c, sized by 6a's numbers)

Work moved "off the loop" still holds the GIL, and each page fault taken while holding it stretches the hold.

- **Boot jobs gated by the memory tier.** `parallel_initializer` already has an admission gate. The number of
  GIL-heavy jobs allowed at once is read from the memory tier the kernel already computes, from the policy,
  replacing a fixed fan-out.
- **`thread_manager` stops formatting a full creation stack** for every thread pool by default
  (`capture_stack=True` at `thread_manager.py:380`). It stays available behind a policy flag for debugging.
- **The neural mesh's private event loop is retired.** `parallel_initializer.py:2713` builds the mesh on a loop that
  is closed right after; it runs on the kernel's loop through the offload seam instead.
- **The stall sampler** gets separate dump budgets for boot and for the session (policy), so turn-time stalls get
  stacks. On 11-25 all 8 dumps were used up by 22:21:42.

## 4. Order, size and tests

1. **6a, the seam and measurement:** the loop subclass, the two spawners, the ledger and boot sweep, the guard test
   reshaped. Each spawner is tested with real children (`/usr/bin/true`, harmless subjects only), against both
   argument sets it accepts and refuses, through Playwright's own call shape, under stand-in slow spawns.
   The ledger sweep is tested against a reused-pid stand-in. Then mutation testing and a same-order comparison.
   **This PR is what yields the live numbers.**
2. **6b, the boot blockers:** the table above plus the boot loop-gap test. This is independent of 6a's numbers.
3. **6c, GIL holders:** concurrency gate, `capture_stack`, the private loop, the sampler budgets. It is sized by
   6a's live numbers. If `posix_spawn` proves its case live, the policy's `prefer` flips there, a one-line change.

6a and 6b touch different files apart from `unified_supervisor.py`, which 6a touches only at loop creation, so they
can be built in parallel. 6c follows 6a's live session.

## 5. Decisions for the operator

1. **Spawner default until the live numbers are in:** `thread`, the same behaviour as today's
   `run_bounded_async`, extended to every caller. The alternative is `posix_spawn` for calls it can express.
   **Recommended:** `thread` first, measure, then decide.
2. **Boot sweep:** should it reap a dead kernel's recorded children automatically at the next boot, or only report
   them?
   **Recommended:** reap, but only after the recorded start time matches, so a reused pid is never signalled.
3. **Split:** three PRs (6a → 6b in parallel → 6c after a live session) as above, or one large PR.
   **Recommended:** three.

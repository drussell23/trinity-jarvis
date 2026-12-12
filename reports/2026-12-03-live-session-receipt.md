# Live session receipt: the rerun, main 48181a3148, 2026-12-03 10:54–11:33

**Sources** (read only; the operator stopped JARVIS at 11:33):
- kernel log `~/Library/Logs/JARVIS/supervisor-20261203-105413.log` (3,773 lines);
- O+V session `.ouroboros/sessions/bt-2026-12-03-185656/` (`debug.log`, `summary.json`);
- `loop-stalls.log`;
- `~/.jarvis/ov_sibling/{work,ov_lifecycle,footprint}.json`;
- `.jarvis/provider_liquidity.json`;
- the operator's 11:07 screenshot.

## Verdict
**The foundations passed for the first time. The operator's goal did not land.**
- O+V started under the kernel, the memory wait worked, the paid lanes answered, and `ov` attached to the kernel's O+V.
- The goal failed on budget and scheduling bugs (S1–S5), under heavy memory pressure.
- `senses.mode` stays `observe`: Section B passed only in part.
- Section C was not run.

## What passed live (each a first)
| Check | Evidence |
|---|---|
| The kernel starts its own O+V (#71221, #71232) | 10:56:37 `[OvSibling] starting: started PID 69117 … 1500 MB granted`; `ouroboros_battle_test.py` is a child of the kernel, in `~/.jarvis/venv` |
| `ov` runs in the Body's interpreter (#71235) | both cockpits ran as `~/.jarvis/venv/bin/python3 -m backend.core.ouroboros.cli.ov` |
| `ov` attaches to the kernel's O+V and never boots a second (#71232) | one O+V the whole session; `ov_lifecycle.json` = `starting`, written by kernel PID 66833 |
| The memory wait (#71226) | 11:14:20 `[OvSibling] work burst: 600 MB granted`; `work.json` `working: true, ops: 1` |
| Paid lanes answer (#71231, #71234) | `provider_liquidity.json`: `verified_ok_unix` 11:19 for anthropic and doubleword; session spend $0.1596 (claude $0.159, doubleword $0.0006) |
| "Out of credit" clears on proof of service (#71231) | 11:01 badge `unfunded — anthropic is out of credit` (the August row); after 11:19 the header reads `blocked — lane recovered but no op has completed yet` |
| The stall recorder captures the worst stall past its cap (#71233) | `STALL DUMP past the cap of 8 in 900 s, the worst stall yet: capture 17 … 5.13s` (the 9.45 s stall), and capture 26; no `9/8` counter |
| No crash on a power change (#71229) | 11:31 `[PowerLeases] AC · …` (plugged in); the kernel ran on until the operator stopped it |
| No literal `[dim]` (#71230) | screenshot |
| Voiceprint untouched (Section E) | `voiceprint_ledger.jsonl` and `enrollment_progress.jsonl` still match the 2026-12-02 hashes |

## Sections
- **A, cockpit: PARTIAL.**
  - `/memory`, `/memory topics`, `/risk` and `/budget 0.40` answered (screenshot: budget `$0.00 / $0.40`).
  - Attach worked.
  - Detach and reattach replay, and `/status` under load, were not confirmed.
- **B, memory wait: PARTIAL PASS.**
  - The burst was granted (above).
  - Not seen: a refused burst, the voice-pause header, `/cancel` on a waiting op, and the 30 s burst return (the kernel stopped first).
- **C, kernel kill:** NOT RUN.
- **D, Item 7:** NOT EXERCISED. 33 VoiceLoop lines, all room speech, ignored correctly. No question was open.
- **E:** PASS (the hashes match), vacuous again.
- **Section 0 prep:** the memory sampler was not started, so there is no per-process footprint. The rerun's voiceprint hash was not taken; E used yesterday's.

## Findings

### Why the operator's goal did not land
| # | What | Evidence | Root cause (status) |
|---|---|---|---|
| S1 | The goal could never fit its budget, and the refusal was misnamed | 11:19:41 `[SBA] preflight REFUSED: provider=claude … est=$0.5000 > effective_remaining=$0.3363` → `circuit_breaker_tripped:terminal_structural` → `all_providers_exhausted` → 11:20:48 `generation_exhausted_unrepairable` | Confirmed. The estimate is the reservation's upper bound (largest allowed reply), not a prediction. A budget refusal is reported as provider exhaustion. IMMEDIATE routes to Claude only, so nothing cheaper was tried. |
| S2 | The operator's own op was preempted and restarted from the top | 11:14:20 `[PANIC] OperationPreemptedError: Task exception was never retrieved … request_intent_and_emit` → `resubmit_resurrected … ABSOLUTE PRIMACY` → CLASSIFY and context ran again | Confirmed symptom; cause to trace. A person's op must never be preempted. |
| S3 | Context expansion took about 2 minutes, twice | 11:12:08→11:14:18 and 11:14:24→11:16:14 for a trivial op | O+V's loop starved: 111 `ControlPlaneStarvation` events, worst `lag_ms=21205`. |
| S4 | One work lane | `Fleet topology: lane target=1 (locked=True) -- lanes track the serving mesh` | Confirmed. The lane count follows the local-model mesh, and there is no local model. The goal waited 11:07→11:12 behind an autonomous op, which yields only at a generation round boundary. |
| S5 | Autonomous work arrives while the Sentinel is dormant | `sentinel dormant` at boot; `trigger=roadmap`, `signal_source=backlog`, `origin=security_advisory`, planner proposals; queue depth reached 7; screenshot `SecurityAdvisory(requirements.txt +1) queued` under `mode OBSERVE / sentinel dormant` | Confirmed. Dormancy gates one intake source, not every autonomous source. |

### Kernel and O+V health
| # | What | Evidence | Root cause (status) |
|---|---|---|---|
| S6 | 9.3 s and 9.45 s kernel loop stalls | 10:55:32 and 11:13:30; captured: `settled_reader.run → memory_extraction.step → voice_memory.scrub → egress_redactor.redact_text → spoken_secrets._cues` on the event loop | **Confirmed.** Secret-redaction of memory text runs synchronously on the kernel's loop. It must go off the loop. |
| S7 | O+V's loop starves (S3) | 111 events; 166 % CPU; 1.0 GB | To trace, with S3. `StallAttribution` names `asyncio/tasks.py:555`. |
| S8 | Memory pressure all session | 80–85 % used; tier elevated; `Critical RAM pressure … 85.2%` at 11:19; swap 7.2 of 8 GB | See `2026-12-03-memory-sovereign-design.md`. Also the "four judges" in one log: tier `elevated`, `memory_ok:thrash=healthy`, `Critical RAM pressure`. |
| S9 | A boot probe asks for a retired model | 10:57:53 `unpriced: doubleword/qwen/qwen3.5-35b-a3b-fp8` (`preflight_probe`, slice39 surface) | Confirmed. Missed by #71234. |
| S10 | A stale refusal read as present tense until the first paid call | 11:01:12 `unfunded — anthropic is out of credit` (August row) | Confirmed. A lapsed refusal should read as "last known, unverified". |
| S11 | Routing narration names a model that does not exist | `INTENT … 'Routing light task to Qwen 2.5 Coder 7B on G-C…'` | Confirmed. Narration text is stale; dispatch went to Claude. |

### Test pollution in live state
| # | What | Evidence | Root cause (status) |
|---|---|---|---|
| S12 | Pytest wrote into the operator's preference memory | `/memory` shows `rejection_4b_parity` and `rejection_plan_plan_parity` with `…/pytest-of-<user>/pytest-685/…` and `…/pytest-8/…` paths; files in `.jarvis/user_preferences/` dated Jul 8 and Jul 21 | Confirmed. Same class as the `.jarvis/provider_response_cache` leak found on 2026-12-03. Fix: remove the two records, plus one fail-closed hermetic guard for `.jarvis/*` and `.ouroboros/*`. |

### Cockpit (operator's screenshot, 11:07)
| # | What | Evidence |
|---|---|---|
| S13 | Three contradictory modes on one screen | the table's `Auto-apply is gated` (min-risk-tier ON); `mode: Governed (SAFE_AUTO auto-apply)`; `mode OBSERVE / sentinel dormant` |
| S14 | Wrong counts | `0 ops · 1 agent` with one op running and the queue at 2–7 |
| S15 | Copy and wrapping | `'detach' to leave` (no `/`); the prompt echoed twice (`❯ …` then `you: …`); the truth line cut mid-parenthesis (`landings HELD (while JARVIS`) and wrapped into `IDLE` |
| S16 | No scrollback | the cockpit runs full-screen on the alternate screen (`bipartite_layout` `full_screen=`), which has no terminal scrollback |
| S17 | Nothing said what happened to the goal | queued, waiting for a lane, refused on budget: none of it reached the transcript |
| S18 | The same health text in three places | header, status row, truth line |

## Next (operator's order, 2026-12-03)
1. The unified North Star design doc: allowance and allocator with Aegis, the five senses as a closed loop, the inline scrollable cockpit.
2. Fixes: S12 with the hermetic test guard; S1; S2, S4 and S5; S6; S9–S11.
3. One clean baseline capture with `footprint_watch.py` from before boot, plus boot-stage import attribution.
4. Memory Sovereign Phase A, from those numbers.

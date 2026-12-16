# Product requirements: JARVIS's five senses, together, on a 16 GB Mac

**2026-12-16 · Proposed, for the operator to lock.**

This PRD states **what** the product must do and how it is judged. It makes no new design decisions; every
requirement cites the doc that decided it. Status lives in one place, the status checklist
(`reports/2026-12-09-status-checklist-and-l4-additions.md`, section "📋 Product PRD"), never here.

**Sources:**
- `reports/2026-12-03-memory-sovereign-design.md` (the 16 GB foundation; its locks and measured captures)
- `reports/2026-12-11-sight-benchmark-spec.md` (sight targets, four rounds of locks)
- `reports/2026-12-15-sight-live-design-note.md` (live sight, the five privacy controls)
- `docs/architecture/desktop_distribution.md` (consumer decisions D1–D8)
- `docs/architecture/OUROBOROS_VENOM_PRD.md` (O+V, which stays its own PRD)

---

## 1. The product

JARVIS is a personal assistant that lives on the user's own Mac and works through five senses, declared in
`brain_selection_policy.yaml` (`senses.declared`):

| Sense | What it is for the user |
|---|---|
| **Hearing** | Hears the user, knows it is them, and answers by voice |
| **Sight** | Sees what is on screen and understands what changed |
| **Hands** | Operates apps for the user, without taking their cursor |
| **Body** | Knows its own cost (memory, CPU, money) and stays inside it |
| **Promise** | Does what it said it would do, and notices when it did not |

**The direction (operator, 2026-12-15):** not a race. The five senses work **together, smoothly, on a 16 GB
Mac** first. The Ghost Workspace comes after.

**The machine it must run well on:** an Apple Silicon Mac with 16 GB of memory, beside the user's own heavy
apps (browser, editor). This is the development Mac and the consumer v1 floor (D3: arm64, macOS 14+).

## 2. Who it is for

1. **The operator, on the development Mac.** All five senses, plus O+V improving them.
2. **Consumers, later** (distribution D1–D8):
   - Bring-your-own-key, with keys in the OS keychain (D1).
   - **No O+V** (D2) and no voice unlock (D8).
   - Developer ID, outside the Mac App Store.

## 3. Why now: measured on this Mac

From Memory Sovereign's third capture (2026-12-06, 40 minutes, with the browser and editor open):
- **Memory:** JARVIS peaked at **8.40 GB**. The kernel alone reached 3.85 GB and the O+V engine 3.18 GB. The
  Mac was under memory pressure in **97%** of readings, with up to **13.2 GB** in swap.
- **Freezes:** 107 kernel loop stalls, the worst 3.22 s.
- **Not idle when idle:** with nothing to do, the kernel used about 744 ms of CPU every second and woke
  1,215 times a second.
- **Voice:** first sound median **2.9 s**, worst **7.0 s**. No end-to-end bound is set (paper §115.10).
- **Sight:** production capture ran at 15 fps, which added 84–119 ms at p95 before a change was even seen.
  Fixed by #71353.

## 4. Requirements

Each requirement is judged by §5. The checklist tracks its status.

### Hearing
- **H1** A voice turn is **never affected** by memory pressure, background work or O+V. The voice path
  (`jarvis-audiod`, the Core ML voice models, the turn in progress) is **Tier 0: never shed**.
  *(Memory Sovereign lock 1, merge bar "no effect on a voice turn")*
- **H2** The speaker check runs in Core ML inside `audiod`, not in Python. *(Memory Sovereign five-senses
  change (3), B2)*
- **H3** Hearing is back on as a sense O+V can learn from. *(North Star, "hearing back on")*
- **H4** Time to first sound has a **target, set from measurement**, and the product meets it. *(Open: P1)*

### Sight
- **S1** Capture follows the display's refresh (up to 60 fps), and a still screen costs next to nothing.
  *(#71353; benchmark plan)*
- **S2** Notice, read and understand meet the fourth-round targets:
  - notice ≤35 ms p95 while moving, ≤65 ms on an idle wake;
  - read ≤100 ms p95;
  - Haiku first token ≤0.65 / 1.10 s, whole answer ≤1.0 / 1.8 s;
  - fewer than 5 idle wake-ups a second.
  *(Sight spec, fourth round)*
- **S3** Live sight runs only under the five privacy and security controls:
  1. sensitive content masked on the Mac;
  2. one checked and logged exit;
  3. screen text never becomes instructions;
  4. least privilege;
  5. visible and stoppable.
  *(Live-sight note §3)*
- **S4** No continuous cloud sight of the user's screen until the providers' data terms are verified.
  *(Sight spec, fourth-round decision 4)*

### Hands
- **K1** JARVIS **never moves, hides or borrows the user's cursor**. Clicks are cursor-free. *(Operator rule)*
- **K2** A step that reaches another person, deletes, spends or changes security needs the user's approval,
  and silence is a no. *(agentic_safety_gate, operator 2026-11-10 and 11-14)*
- **K3** A named control is found from the Accessibility tree without a model when it is unambiguous.
  *(Live-sight note, Tier 0)*
- **K4** One hands helper holds Accessibility, and only that. *(Memory Sovereign (9)/B4; live-sight note §3.3)*

### Body
- **B1** One memory authority sheds in tiers:
  - Tier 1 caches;
  - Tier 2 paused work;
  - Tier 3 O+V on standby at a true **0 MB**.
  It never touches Tier 0. *(Memory Sovereign locks 1–2, architectural locks)*
- **B2** JARVIS plus O+V stay within a **total footprint budget**, idle and working, **set from the baseline**.
  The target is "idle well under 1 GB together, with no local model resident". *(Memory Sovereign targets and
  merge bars; open: P2)*
- **B3** No steady-state loop freeze over a bounded lag, in the kernel or in O+V. *(Memory Sovereign merge bars)*
- **B4** The user's own apps are observed for context only: JARVIS may suggest, and never touches, signals or
  throttles them. *(Memory Sovereign lock 3)*

### Promise
- **P1** What JARVIS says it will keep doing matches what is actually running, and a mismatch is reported.
  *(`promise_sense`)*

### Together
- **T1** All five senses run **at once** on the 16 GB Mac and meet every requirement above in the same run.
  *(Benchmark plan: each sense alone, then together)*
- **T2** The user can see what each sense is doing and stop it. *(Live-sight control 5; cockpit)*

**Constraints on every requirement:**
- Every number is policy in `brain_selection_policy.yaml`, never a constant in code.
- Paid lanes obey `JARVIS_PAID_LANES_ENABLED` and the spend ledger's caps.
- Every fix works on macOS, Windows and Linux through a per-OS seam (cross-platform goal), with macOS first.
- Failure is loud and safe: guards fail closed, and recurring failures are said through K6.

## 5. Acceptance: one measured run, no new harness

The product is accepted by the senses benchmark's **"together" run** on the 16 GB Mac:
- the five senses live;
- the browser and editor open, recorded as context and not judged (Memory Sovereign merge bar 9);
- mains power, Low Power Mode off.

| Requirement | Measured by | Bar |
|---|---|---|
| H1, B1, B3 | The Memory Sovereign observer (`footprint_watch` / sovereign capture): stalls, generation-2 pauses, shed events | No voice turn slowed by a shed or stall; lag under the policy bound |
| H4 | The voice-turn ledger: first sound p50 / p95 | P1's target |
| B2 | The observer: JARVIS + O+V footprint, idle and working; page-ins attributed to JARVIS | P2's budget |
| S1, S2 | Sight benchmark levels 0–3 and end-to-end | Fourth-round targets |
| S3, S4 | The live-sight negative tests (TOCTOU, overlap, prompt injection, stop looking, coverage) | All fail closed |
| K1, K2 | Hands guard tests: cursor untouched; risky step refused without approval | All pass |
| P1 | The promise sense's findings over the run, against what was left running | Every mismatch reported |
| Spend | Spend ledger per job | Within the policy budget; still screen ≈ $0 |

## 6. Non-goals

- **Racing other products.** OpenAI's Skydive is related work (paper §116), not a target.
- **A local model on this Mac.** It cannot host one. J-Prime runs on the 5090 machine, as a lane.
- **O+V in consumer builds** (D2). O+V keeps its own PRD.
- **Voice unlock in consumer builds** (D8). The code is kept.
- **The Ghost Workspace.** Next, after this PRD is met.

## 7. Open decisions for the operator

- **P1** The time-to-first-sound target (H4). Proposed: set it from the next capture's p50 and p95, not now.
- **P2** The JARVIS + O+V footprint budget, idle and working (B2), from the next capture.
- **P3** Which senses get autonomy first. Per-sense autonomy is still open (cockpit §18.3).
- **P4** Which senses ship in consumer v1. For example, hands and sight under BYOK, and promise as a
  developer-only sense.
- **P5** The live-sight note's D1–D5.

# North Star in the running organism: authority, money, senses and the cockpit (design, 2026-12-03, main 48181a3148)

One design for four things that must agree:
1. who may decide what (the constitution);
2. how O+V spends (the allocator, inside Aegis);
3. how JARVIS's five senses create and verify work (the closed loop);
4. how the operator sees all of it (the cockpit).

It sits beside the North Star (`docs/architecture/OUROBOROS_VENOM_NORTH_STAR.md` §51.8) and the Memory Sovereign (`reports/2026-12-03-memory-sovereign-design.md`). The North Star says fully autonomous is "a migration of authority, from per-PR reviewer to quarterly roadmap-signer", and "Tier D is earned, not flipped".

Every bound named here lives in `brain_selection_policy.yaml`. Nothing is a number in code.

## 0. What the live sessions proved, and what they broke on
- **Proved** (2026-12-03 receipt):
  - the kernel starts O+V;
  - the memory wait grants;
  - the paid lanes answer;
  - refusals clear on proof of service.
- **Broke:**
  - a trivial owner goal was refused on a $0.50 worst-case reservation against a $0.40 session budget, reported as "all providers exhausted" (S1);
  - the owner's op was preempted and restarted (S2);
  - there was one lane (S4);
  - autonomous work arrived under a dormant Sentinel (S5);
  - the cockpit showed three modes, wrong counts and no goal status (S13–S18).

Each section below removes one of those as a class, not as a patch.

---

## 1. The constitutional layer: what O+V can never decide

| Constitutional item | Held where | Changed by |
|---|---|---|
| The allowance envelopes (money) | **Aegis**, a separate process that holds the keys and sits on every paid response | the operator only |
| The signed roadmap (scope of autonomous work) | `.jarvis/roadmap.yaml`, signed (Item 6a: Secure Enclave key O+V cannot read) | the operator's signature |
| Protected zones, and the Memory Sovereign's Tier 0 | `protected_zones.yaml` | the operator only |
| Whether a sense or kind of work may reach `act` | the trust ledger (§3), capped by the roadmap's grant | earned by record, inside the operator's cap |
| Publishing outside this Mac | the zero-push air-gap | the operator only |

**Aegis is immutable to O+V.** Aegis already has a budget state machine with caps and a mid-stream cut-off (`aegis/budget_state_machine.py`: `session_cap_usd`, `hourly_burn_cap_usd`, `route_caps_usd`). It becomes the single enforcer of the operator's **allowance envelopes**:

```yaml
allowance:                      # read by Aegis at start; O+V has no write path to it (locked 2026-12-06)
  per_day_usd:        5.00      # every paid call, all principals
  per_hour_usd:       1.50      # velocity: a runaway is cut within the hour
  per_op_usd:         1.00      # runaway ceiling for one op (a larger goal is split, §2.6)
  per_month_usd:      {soft: 50.00, hard: 75.00}   # soft: the owner is told; hard: Aegis refuses
  owner_direct_reserve_usd: 2.00   # carved out of per_day: autonomous work gets $3.00 at most
  gated_models:       {require: owner_direct_or_roadmap_grant}   # Opus, Fable
```

**The owner's reserve.** Autonomous work (every `AUTONOMOUS_*` source) draws only on `per_day − owner_direct_reserve`. Goals the owner asked for (`owner_first.is_owner_direct`) draw on the whole envelope. So background work can never spend what the owner's own goals need; the reserve's size is the operator's (§6).

- The existing `spend_pools` (`live_interactive`, `ouroboros_autonomous`, provider daily caps) fold into these envelopes: one table, not two.
- `/budget` shows and proposes; the operator's signature changes it.
- The session budget authority that refused the goal on 2026-12-03 is removed as a separate judge.

**Autonomous `act` is locked behind Item 6.**
- Until a request's principal is signed (`owner_voice`, `owner_cockpit`) and the roadmap is verified, nothing a sense proposes may land without the operator.
- The ladder in §3 tops out at `propose` until then.

---

## 2. The economic brain: a value-of-information allocator inside the allowance

O+V decides **every** spend itself, inside the envelope. Three parts.

### 2.1 Prediction, not worst case
- **Reservation = exact prompt tokens + a calibrated output estimate** for the task's class, priced from `paid_model_prices`.
  - The class is route × complexity × phase.
  - The calibration is the measured distribution of settled calls in the spend ledger. The reserved amount is a policy quantile of it (`allocator.reserve_quantile`).
  - With no history for a class, the policy's cold-start prior is used and widened.
- **Reserve → settle → refund is atomic:** settle at the provider's reported usage; refund the difference to the envelope at once.
- **The estimator's error is itself recorded.** A class whose predictions run low gets a wider reserve; a class that runs high gets a tighter one.

### 2.2 Two axes that never mix (S1's root cause)

| Axis | Question | Signals | Consequence |
|---|---|---|---|
| **Provider liveness** | can this lane answer? | 5xx, timeouts, 401/403 (AUTH), transport | circuit breaker, failover |
| **Economic admission** | may this call be paid for? | `ALLOWANCE_INSUFFICIENT`, envelope exhausted, unpriced | **never** trips a breaker, never marks a provider unhealthy |

An economic refusal returns a typed verdict the allocator acts on (§2.3). "All providers exhausted" can no longer be said about money.

### 2.3 Value of information: which model, how much, or not now
For each task the allocator scores the candidate lanes that are policy-eligible, priced and alive:

`expected value = P(success | lane, task class) × value(task) − predicted cost`

- **`P(success)`** comes from the track record per lane and class (validation pass rate, landing rate).
- **`value(task)`** comes from who asked (owner > roadmap > self-found), urgency, and what the task unblocks.
- **Cheapest capable first.** `IMMEDIATE` owner goals evaluate **all** eligible lanes (DoubleWord Flash and Nemotron as well as Claude), not Claude only. A lane is escalated (DW → Haiku → Sonnet → gated Opus/Fable) only when the cheaper lane's expected value is lower, or it failed validation on this task.
- **When nothing fits,** the allocator chooses and narrates one of:
  - a cheaper lane;
  - a smaller task (split);
  - defer to the next envelope window;
  - **ask the owner with a concrete proposal**, e.g. "≈$0.12 on Sonnet, or ≈$0.01 on Flash with a lower success estimate".

### 2.4 One pre-flight gate for money and memory
An op is admitted by **one** check that asks both authorities and commits to neither until both say yes:
- **Aegis:** does the predicted cost (§2.1) fit the envelope and the principal's share of it (§1)?
- **Memory Sovereign:** does the op's forecast footprint fit? The forecast is the op's class history in `ri_phys_footprint` (`process_tree_probe`).

Both are reserved together or neither is, so money is never reserved for an op that memory will defer, and burst RAM is never taken for an op Aegis will refuse. A refusal is typed by which authority refused (budget or memory), and §2.3 narrates the choice that follows.

### 2.5 Expected cost to complete, in one unit
§2.3's score is made unit-consistent:
- `value(task)` is in dollars: a policy table of dollar-equivalent utility per (principal, task class), never a free weight.
- Cost is the **expected cost to complete (ECC)** across the expected attempts, not one call:

  `ECC(lane) = Σ over attempts k of P(attempt k is needed) × predicted cost of attempt k (with escalation)`

  The attempt probabilities come from the same track record as `P(success)`.
- **Identical failure stops retries.** A failed attempt's failure signature (error class, failing test, validator verdict) is matched through `adaptive_exemplars.AdaptiveExemplarIndex`. When the same signature recurs twice on one task, no further attempt on that lane is admitted: the allocator escalates (§2.3) or asks.

### 2.6 A goal too large is split, not refused
A goal whose predicted ECC exceeds `per_op_usd`, or whose plan spans more subsystems than the policy's scope bound, is decomposed into **slices**. Each slice is small (inside the 30-line function rule), independently verifiable and independently revertible.
- The slices form a dependency graph on the existing `autonomy/goal_dag` (which already holds `dependency_verdict` and `plan_substitution`).
- Each slice is admitted, verified and landed on its own, so a failed slice reverts alone.
- A goal is refused for size only when no split yields slices that each fit.

### 2.7 One lane description for every endpoint
Every inference endpoint is one `LaneDescriptor`: DoubleWord, Claude, and an optional remote $0 J-Prime node (the operator's RTX 5090 host).

| Field | Content |
|---|---|
| models | the models it serves, with capabilities (vision, tools, context) |
| price | per million tokens, from `paid_model_prices`; $0 for an owned GPU |
| liveness | the provider-liveness axis (§2.2) |
| admission | whether it is host-safe and allowed now (policy, Memory Sovereign) |
| track record | `P(success)` per task class |

The allocator scores descriptors only, so a $0 node that is live and host-safe is chosen whenever its expected value wins, and its absence is just a missing candidate. No lane has special-case code.

---

## 3. The five senses as a closed loop, with earned autonomy

The five declared senses (`senses.declared`): **hearing, sight, hands, body, promise**. Each gets the same four-step contract.

```
sense ledger ──► finding ──► proposal (if mode ≥ propose) ──► O+V pipeline ──► landing
     ▲                                                                              │
     └──────────── the SAME sense verifies the effect ◄────────────────────────────┘
                              │
                     trust ledger (per sense × kind of work)
                     observe ──► propose ──► act      (act locked behind Item 6)
```

### 3.1 Same-sense effect verification
A landing that came from a sense's finding is not done at VERIFY. It registers an **effect claim** with that sense: "the stall in `X` stops", "phrase `Y` is no longer misheard", "clicking `Z` succeeds".
- The sense watches its own ledger for exposures after the landing.
- It answers with the existing sequential test of `proof_of_effect` (`min_exposures`, `alpha`, `beta`, `min_distinct_sessions`): **held**, **regressed** or **not yet exposed**.

Per sense:

| Sense | A finding is | The effect check is |
|---|---|---|
| Hearing | a phrase misheard across sessions | the same phrase heard right over the next N exposures |
| Sight | a recurring screen error or gate defect | it does not recur where the same screen is seen |
| Hands | an action that keeps failing in an app | the same action's success rate afterwards |
| Body | a stall or cost that recurs | the same frame no longer appears in stall captures; the footprint drops |
| Promise | something JARVIS said it would do and did not | the promise is kept or explicitly released |

**Attribution when several landings share one restart.** Every landing is stamped with its blast radius: `touched_files`, `touched_symbols` (from the AST of its diff) and the `batch_id` of the restart that applied it.
- A regression a sense sees after a restart is attributed only to the landings whose blast radius overlaps the regressed path, as the sense's finding locates it.
- If two or more landings overlap it, none is demoted yet. They are bisected first: each is applied alone in a scratch worktree and replayed against the finding's witness. Only the landing the bisect convicts is demoted.
- If the finding cannot be located, the whole batch's effect is "not yet attributed" and no trust record moves.

So an innocent landing is never demoted for a neighbour's regression.

### 3.2 The Bayesian trust ledger
One record per (sense × kind of work × risk tier). Kinds of work are, for example, test file, docstring, config, production code. Promotion has **two stages, each earned by evidence the current stage can actually produce** (operator, 2026-12-06). A sense in `observe` never lands code, so it can never earn verified effects; requiring them to leave `observe` would be a deadlock.

- **`observe → propose`, the observation fidelity gate.** Earned by *shadow* findings: what the sense would have proposed.
  - Bar: ≥ 5 recurring, high-signal shadow findings across ≥ 2 sessions, with a low duplicate and false-positive rate.
  - Each must pass `capability_contract` and `protected_zones` cleanly.
  - The operator may bootstrap a proven sense straight to `propose`.
- **`propose → act`, the execution trust gate.** Earned by landings:
  - ≥ 12 `proof_of_effect` verified effects across ≥ 3 sessions;
  - a lower confidence bound (Wilson interval or Beta posterior) above the policy bar, never raw counts alone;
  - a signed roadmap scope covering that kind of work (Item 6).
- **Demotion is asymmetric and instant.** Any of these drops that record one rung at once:
  - a verified post-landing regression;
  - a dry-run revert;
  - an Aegis violation.

  Re-promotion waits out a policy hysteresis.
- **One core.** The existing `TrustLedger` classes on main (`cross_repo_trust_ledger`, `domain_trust_ledger`, …) are audited and unified onto one `TrustLedgerCore`, persisted through `state_dirs.atomic_update_json` (0600). No trust arithmetic exists twice.
- **Caps:**
  - the roadmap's grant caps the top step per kind of work;
  - `act` is locked behind Item 6;
  - protected zones are never reachable.
- **Visible:** the ledger is structure-only and shown in the cockpit, e.g. `Body: propose (7 held, 0 regressed)`.

### 3.3 One dormancy seam (S5's root cause)
Every intake source is tagged `OWNER_DIRECT` or `AUTONOMOUS_*` (roadmap, backlog, security advisory, each sense, the planner). **One gate at the intake router** applies the organism's state:
- dormant: `OWNER_DIRECT` only;
- observing: findings recorded, nothing enqueued.

No source implements its own check.

### 3.4 Owner work is structurally first (S2 and S4's root cause)
- `OWNER_DIRECT` ops are immune to voice and autonomous preemption at the scheduler root.
- An **Owner Express Slot** is always reserved.
- Autonomous lane count comes from policy, cloud limits and the Memory Sovereign, never from a local-model mesh.

### 3.5 One incident from many senses
The senses see one fault from several sides. A 9 s kernel stall (body) can also cause a missed phrase (hearing), a failed click (hands) and an unkept promise (promise). As four parallel pipes, that is four competing proposals for one cause.

`sense_sensor` gains an **`OrganismCorrelationWindow`**:
- Every ledger record carries its `mono_ns` on the shared clock (k7b's markers use the same clock).
- Findings whose evidence falls within the policy's correlation window are compared against a policy **causal precedence graph**: body → hearing, sight, hands → promise.
- Correlated findings fuse into **one composite incident**. Its root is the most upstream finding; the downstream findings are attached as corroborating **witnesses**.
- One incident yields one proposal (the root's). The witnesses add to its weight, and each witness's sense also verifies the effect (§3.1), so the fix must clear the downstream symptoms too.
- A downstream finding with no upstream partner in the window stays its own finding.

### 3.6 A landing that breaks boot is undone and kept out
**What exists on main:**
- `landing_apply` records the last known good commit before applying anything (`.jarvis/last_known_good.json`).
- `restart_landings` applies held landings at a restart, then starts `landing_boot_watch`: a standard-library witness in another process.
- If the kernel exits before it says `settled`, the witness rolls back with `git reset --keep`, which keeps the operator's edits and refuses rather than overwrite one.

**The gap (found 2026-12-06).** Nothing reads the witness's `rolled_back` verdict. The landing "stays on its branch, still written down as ready", so the next restart applies it again: a boot-crash loop with one rollback per lap.

**The design:**
- The next `restart_landings.before_boot` reads the witness's last record first. Every landing in a `rolled_back` batch is **quarantined**: moved out of ready, with the witness record attached and shown in `/landings`.
  - If the batch held one landing, its trust record is demoted (§3.2).
  - If it held several, they are bisected (§3.1) before any demotion, and the innocent ones return to ready.
- `settled` must also **hold**. The kernel stays up and its Tier 0 components healthy for `landing_boot.hold_s` (policy) before the witness records `verified`. An exit inside the hold counts as a failed boot.
- After `landing_boot.max_failed_boots` (policy) failed boots on one batch, no landing from that batch is applied again without the operator's `/landings approve`.

All of this stays in the standard-library witness and the existing applier. No second rollback path is added.

**Where the verdict lives.** The quarantine record lives in the state directories (`state_dirs`, 0600, written through `atomic_update_json`), outside the git working tree, so no `git reset --keep` and no checkout can erase a quarantine verdict. The same record feeds the trust ledger's demotion (§3.2) and the body sense (a failed boot is a body finding).

---

## 4. The cockpit: one view model, inline, scrollable

### 4.1 One source of truth: `CockpitViewModel`
The organism emits one typed snapshot. Every region of the cockpit renders from it and from nothing else:

```
CockpitViewModel
  tier                  North Star tier now (A–D) and what the next tier needs
  canonical_mode        ONE of: dormant | observe | propose | act   (+ why)
  sentinel_state        armed | dormant (reason)
  landing_policy        auto-apply | notify | approval required | held (reason)
  active_ops, queued_ops    counted from the pool, by owner / autonomous
  health_snapshot       one sentence, one place
  aegis_allowance       per envelope: spent, reserved, remaining, window resets at
  memory                the Sovereign's verdict and what is shed
  sense_modes           per sense: mode, trust record, last finding
  goal_lifecycle_events per goal: accepted → queued(why) → working(phase) → needs you(what) → landed | failed(why, typed)
  next_steps            proactive suggestions, each with the exact command it would run
```

With one model:
- three contradictory modes (S13), wrong counts (S14) and triple health text (S18) cannot be rendered;
- the goal's fate (S17) is a required field.

### 4.2 Inline rendering in the normal buffer (S16)
The transcript is printed into the terminal's normal buffer, as Claude Code does. Scrollback, search and copy are the terminal's own. Only the prompt and a compact footer are pinned (a bottom region; no alternate screen).

### 4.3 Before and after

**Before (2026-12-03, 11:07):**
```
 O+V v0.1.0
 ● blocked · ouroboros + venom · lane recovered but no op has completed yet — holding blocked until work verifiably lands
 │ paranoia │ off │ …  (a leftover table border)
 ✓ At least one paranoia gate is on. Auto-apply is gated.
 Lanes — paid claude, doubleword
 ┌ OUROBOROS + VENOM … /help /preflight /organism /expand ┐
   cwd: ~/Trinity AI/jarvis · budget: $0.00 / $0.40 · mode: Governed (SAFE_AUTO auto-apply)
   /Users/…/.ouroboros/sessions/bt-2026-12-03-185656/debug.log
 ● SecurityAdvisory(requirements.txt +1)  queued
 ❯ add a missing docstring to one function in a non-protected file
   you: add a missing docstring to one function in a non-protected file
 voice: off ('wake') · 0 ops · 1 agent · ^X ^L lanes · 'detach' to leave · Space ⇄ Mic
 ❯ █
   health blocked — lane recovered but … · mode OBSERVE / sentinel dormant · … · landings HELD (while JARVIS
   IDLE · 24 sensors · $0.00/$0.40 · prev:cau · landed 0 · 6m in
```

**After (signed off by the operator, 2026-12-06):**
```
 ⏺ O+V  attached to JARVIS (PID 66833) · Tier B · propose

 ❯ add a missing docstring to one function in a non-protected file

 ⏺ Goal g-12 · yours · trivial                                          14:02
   ⎿ queued — the express slot is free; starting now
   ⎿ working — generating (DoubleWord Flash, ≈$0.004)                   14:02
   ⎿ verified — 3 tests, 0 regressions                                 14:03
   ⎿ landed — c4f1a2e, held for the next restart

 ⏺ [Loop A]  hearing adapted live — bias "Ironcliw" → "JARVIS" (MacBook mic)  14:04
   ⎿ 3rd compensation this session: ceiling reached → finding written for Loop B

 ⏺ [Loop B]  Hearing noticed "JARVIS" heard as "Ironcliw" on the MacBook mic (3 sessions)
   ⎿ proposed — o-77: a regression test + mic-profile fix                 14:04
   ⎿ needs you — production code on hearing is at propose, not act
        ▸ approve o-77 for the next restart       /landings approve o-77   [tab]
        ▸ show the finding                         /senses findings hearing
        ▸ leave it                                 /defer o-77

 ⏺ [Loop B]  Incident i-9 · Body: the kernel loop froze 9.4 s in memory redaction (P0)
   ⎿ witnesses — Hearing (1 missed phrase), Hands (1 failed click) in the same 2 s
   ⎿ proposed — o-78 · working (context)                                  14:05

 ⏺ [Trust]  Sight · config   observe → propose   6 shadow findings · 3 sessions · 0 dupes
 ⏺ [Trust]  Hearing · tests  propose ▸ act  ████████░░░░  9/12 effects · bound 0.86/0.90
 ⏺ [Effect] o-61 held — body stall gone over 14 exposures (2 sessions)

 ❯ █
 ─────────────────────────────────────────────────────────────────────────────
 Tier B · propose │ Aegis $0.42/$5.00 day · $0.10/$1.50 h │ H·S·Ha·B·P p·p·o·p·o │ 1 op · memory ok
```

- **The Aegis field shows each share:** when the autonomous share ($3.00) is spent and the owner's reserve ($2.00) is not, it says so, e.g. `Aegis auto $3.00/$3.00 (full) · owner $0.40/$2.00`. Autonomous work then waits for the next window; the owner's goals still run.
- **One footer line, four fields:** tier and mode, Aegis, senses, memory. It is truncated per field, never mid-word.
- **One echo of the operator's input.**
- **A goal is a card** with its lifecycle. Each state says why, and a refusal is typed (budget, authority, provider, memory).
- **Next-step chips** are the proactive layer. O+V states the options and the exact command each runs.
  - `Tab` **prefills** the first chip's command into the prompt, where it can be read and edited; `Enter` then runs it. It does so only when the prompt is empty: it never overwrites what the operator has typed.
  - No chip runs on a bare `Enter`, so a chip that renders just as the operator presses `Enter` can never fire.
  - Nothing destructive is ever one key.
- **Each event carries its loop:** `[Loop A]` is an in-session adaptation, `[Loop B]` is O+V's code work; `[Trust]` and `[Effect]` report progress and verdicts. One ID (`o-77`, `i-9`) follows a finding through its proposal, landing and effect.
- **`/` stays strict:**
  - a line that starts with `/` is a command;
  - anything else is talk or a goal;
  - a chip never runs without the operator's key.
- **Boot is quiet:** one attach line. `/preflight`, `/organism` and `/risk` hold the detail.
- **The theme stays:** the ⏺ and ⎿ glyphs, the palette, the mark at first launch.

---

## 5. Build order
1. **Fix series from the receipt** (already ordered):
   - F1, the hermetic test guard;
   - F2, reservation and the two-axis verdict, with multi-lane IMMEDIATE (the allocator's first slice, §2.1–2.2);
   - F3, owner immunity, lanes and the dormancy seam (§3.3–3.4);
   - F4, the redaction freeze and O+V starvation;
   - F5, one active-model catalog and stale refusals.
2. **Baseline capture, then Memory Sovereign Phase A.**
3. **`CockpitViewModel` and the inline cockpit** (§4). The model comes first, behind the current renderer; then the renderer.
4. **Allowance envelopes in Aegis, and the full VOI allocator** (§1, §2.3).
5. **Effect claims and the trust ledger** for the five senses, then `senses.mode: propose` (§3.1–3.2).
6. **Item 6a–6e.** Only then can a trust record reach `act`.

Each is its own PR with adversarial tests, 100 % mutant kills and a clean comparison.

### 5.1 After Capture #3: order and structural locks (operator, 2026-12-06)
1. **`CockpitViewModel` and the live feed.**
   - It streams **both loops** in one feed: Loop A's in-session adaptations and Loop B's restart-landed fixes.
   - It carries the senses, the goal lifecycle and trust promotions, emitted over Item 5's replay ring.
   - When a Loop A compensation hits its ceiling, it writes a finding into the sense ledger, so Loop B fixes the cause.
2. **Event-driven senses.**
   - `sense_sensor` is woken by its ledger's directory changing, with a policy debounce (`sense_wakeup_debounce_ms`) so writes coalesce.
   - It reads only new bytes through a persisted byte-offset and inode cursor, which survives log rotation.
   - Target: a finding in the cockpit within 2 s.
   - Recurrence is tiered by severity: noisy heuristics still need recurrence across runs; a deterministic P0 crash or invariant is fast-tracked to `propose`.
3. **`TrustLedgerCore` (§3.2)**, then `senses.mode: propose` and hearing back on.
4. **Item 6a–6e.** Signed roadmap scopes widen from L4 (`act` within a signed domain) toward L5 as senses earn trust; O+V never grants itself a scope.

## 6. Decisions for the operator: locked 2026-12-06
1. **Allowance envelopes.** All live in `brain_selection_policy.yaml` and are enforced by Aegis. O+V cannot change them; its allocator chooses lane and spend freely inside them.

   | Envelope | Starting value |
   |---|---|
   | Daily | $5.00 |
   | Hourly velocity | $1.50 |
   | Per op (runaway ceiling) | $1.00 |
   | Monthly soft / hard | $50.00 / $75.00 |

2. **When the allocator must ask.** As proposed:
   - only when nothing fits the envelope;
   - and before any gated model (Opus, Fable) outside a roadmap grant.
3. **Trust bars.** The two-stage contract of §3.2:
   - fidelity (shadow findings) for `observe → propose`;
   - ≥ 12 verified effects over ≥ 3 sessions, with a confidence bound and a signed scope, for `propose → act`;
   - instant asymmetric demotion with hysteresis.

   All values in policy.
4. **The cockpit mockup.** §4.3's "After" is redrawn with both loops (`[Loop A]`, `[Loop B]`), fused incidents, trust progress, the $5.00 day envelope and `Tab`-to-prefill chips. Signed off by the operator on 2026-12-06.
5. **Dormancy.** As proposed: dormant admits `OWNER_DIRECT` only. Senses keep recording, and nothing autonomous is enqueued.
6. **The owner's reserve** inside the day envelope (§1): **$2.00** of the $5.00, so autonomous work gets $3.00 at most (operator, 2026-12-06).

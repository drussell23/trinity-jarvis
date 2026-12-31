# O+V cockpit: Claude Code's grid, O+V's theme, L5 autonomy (spec, 2026-12-07, for approval)

Operator direction (2026-12-07):
- **Must have:** a live op view (tool calls, diffs, elapsed time, tokens, cost); talking to it like Claude Code (plain words, streamed answers, context kept); approving in line.
- "O+V is the opposite of Claude Code … we're trying to make O+V L4/L5 autonomous."
- **Look:** "every single detail of Claude Code's grid", keeping the O+V theme. The snake chasing the ball around the prompt area stays.
- **Scope:** the cockpit must show O+V monitoring JARVIS's five senses in real time while the operator interacts with JARVIS, and the same events must appear in the unified supervisor's log and backlog.

This extends §4 of `reports/2026-12-03-north-star-autonomy-and-cockpit-design.md` (one `CockpitViewModel`, inline in the normal buffer). Its §4.3 "after" view is superseded **only in layout**: it used right-aligned clock times, `[Loop]` brackets, and a footer dashboard, which break the grid below. Its rules on chips, `/`, quiet boot and one echo all stand.

**Input frame:** decided from the operator's screenshot of the current cockpit (§14): keep its two purple rules with the snake on the top rule. A screenshot of Claude Code itself is no longer needed.

## 0. Names: the autonomy ladder, and what "L" means here (added 2026-12-11)
The design docs used several numberings that look alike. In this spec and the status checklist, from 2026-12-11:

**Autonomy levels: L4 and L5 are rungs of one ladder, not a choice between them.** L5 is reached sense by sense, through L4 (§18.3). Each rung is named by what the operator signs and what O+V may decide alone:

| Level | The operator | O+V decides alone | North Star tier (PRD §41.2) |
|---|---|---|---|
| today | approves each op (`approval_required`) | nothing lands unreviewed | Tier A: per-PR reviewer |
| — | approves batches | proposals within a batch | Tier B: batch-approver |
| **L4** | signs a domain per sense ("Sight may act on screen reads") | fixes inside a signed domain; asks only outside it and for the critical classes | Tier C: dashboard overseer (proposed mapping, 2026-12-11) |
| **L5** | signs a roadmap each quarter: goals, budget, limits | its own goals inside the roadmap | Tier D: roadmap signer |

At every level the operator keeps the protected zones, O+V's own budget ceiling, the kill switch and any change to O+V's own authority (§18.3).

**What these names are not:**
- **Autonomy stages 1–4** (operator, 2026-12-07) unlock *capabilities*: Stage 1 proactive mode, Stage 2 the swarm, Stage 3 evidence-gated workspace promotion, Stage 4 GRPO auto-training. A stage's gate says when O+V may run that capability at all; the level says how much of what it then does needs the operator. Stage 1, for example, runs today at `approval_required`.
- **Locks 1–6** (§17) are this spec's structural rules. They were first written L1–L6; code comments and tests that say "lock L1" or "lock L4" mean Lock 1 and Lock 4.
- **Memory tiers 0–3** (Memory Sovereign) say what may be shed under memory pressure.
- **"L3 worktree isolation"** (PRD) is O+V's parallel fan-out layer, as in `autonomy/l3_memory_governor.py`.
- **Tier A/B/C** in North Star §51 and in the PRD's Claude-cost section are work-priority and cost buckets, not autonomy tiers.

## 1. The one difference from Claude Code
Claude Code waits for a prompt and works only on what it was told. At L5, O+V works by itself, and the operator reads over its shoulder, talks and steers.

| | Claude Code | O+V cockpit |
|---|---|---|
| What the screen is | the conversation you started | the organism's journal: its own work, with yours mixed in |
| Who starts work | you | a sense, the organism, or you |
| Your input | a prompt | talk, a goal, or a steer of running work |
| Interruptions | before risky tool calls | only at constitutional limits (§7) |
| Parallel work | subagents, listed as background tasks | ops and their workers, listed as agents (§6) |
| Idle | an empty prompt | what it is watching, what is next, the snake at rest |

## 2. The grid (the renderer's contract, copied from Claude Code)

| Element | Rule |
|---|---|
| `⏺` block | glyph at column 0, text at column 2, one blank line between blocks |
| `⎿` result | `  ⎿  ` with text at column 5; always on its own line, never inline after a call |
| wrapped text | aligns to its text column (2 or 5), never back to 0 |
| your input | echoed once, dim, after `> ` |
| spinner line | column 0: `✻ Verb… (elapsed · ↓ tokens · cost · esc to …)`, all in one parenthesis |
| clock times | never right-aligned; durations in parentheses; clock times only in the expanded view (ctrl+o) |
| who is speaking | the first word of the sentence, coloured (`Hearing heard…`), never `[brackets]` |
| parallel work | one `Task(…)` block per op, steps nested under `⎿` |
| paths | relative to the repo (`~` for home), never absolute; too long → shortened in the middle, file name kept |
| bottom | spinner line, framed input with the snake, one hint line that changes with state (§5) |
| boxes, banners, tables | none in the transcript |

### 2.1 Tool calls and shell commands
- The call goes in the parentheses: `⏺ Bash(cmd)`, `⏺ Read(path)`, `⏺ Write(path)`, `⏺ Update(path)`, `⏺ Search(pattern: "…", path: "…")`.
- A long command wraps inside its parentheses, aligned under its first character.
- Output starts on its own line at `  ⎿  `; every further output line is at column 5.
- Long output shows its first lines, then `… +N lines (ctrl+o to expand)`.
- A failure shows `Error (exit N): …` in red on the result line.
- Diffs: a one-line summary (`Updated <file> with 1 addition and 1 removal`), then a fixed-width line-number gutter, with removals and additions marked and coloured, all aligned.

```
⏺ Bash(python -m pytest tests/governance/test_pay_after_veto.py -q)
  ⎿  58 passed, 1 skipped in 12.9s

⏺ Bash(git grep -n -w -F "content[0].text" -- backend/core/ouroboros
      backend/core/anthropic_seam.py)
  ⎿  backend/core/ouroboros/governance/providers.py:12951
     backend/core/ouroboros/governance/visual_comprehension.py:297
     … +3 lines (ctrl+o to expand)

⏺ Read(backend/core/ouroboros/battle_test/daemon_provenance.py)
  ⎿  Read 312 lines

⏺ Update(backend/core/ouroboros/battle_test/daemon_provenance.py)
  ⎿  Updated daemon_provenance.py with 1 addition and 1 removal
       239          running = _running_binary()
       240          on_disk = _binary_on_disk()
       241 -        if str(running) != str(on_disk):
       241 +        if not _same_file(running, on_disk):
       242              return Stale(running, on_disk)

⏺ Bash(swift build -c release)
  ⎿  Error (exit 1): cannot find 'IOSurfaceRef' in scope
     … +14 lines (ctrl+o to expand)
```

## 3. The theme: colour and voice, never structure
- **The colour of ⏺ carries meaning:** purple is O+V's own work, teal is live in-session adaptation, green is landed, amber is needs you, red is failed. Secondary text is dim.
- **The input frame** has the O+V accent colour.
- **The spinner verbs** are O+V's own (Sensing…, Weaving…, Validating…).
- **The snake around the prompt** (the ouroboros chasing the ball) stays:
  - while O+V works, it travels along the input frame's border chasing the ball;
  - when something needs the operator, it stops and the ball turns amber;
  - when idle, it rests still on the frame. Nothing animates, so idle CPU is zero (Capture 3 measured the cockpit at 430 ms/s idle);
  - only the frame redraws, never the transcript, so there is no flicker, and the frame rate has a fixed cap;
  - a reduced-motion setting turns it into a still glyph.
- **The O+V mark** is shown once, at first launch.

```
✻ Weaving… (2 ops · 1m 12s · ↓ 8.4k tokens · $0.014 · esc to steer)
─────────────────────────────────●──━━━━━━━━◆─────────────────────────────
> 
──────────────────────────────────────────────────────────────────────────
  esc to steer · ctrl+o to expand                        2 ops · 4 in backlog
```

## 4. The screen at L5: the organism's journal
- **It starts work itself.** Each block opens with the sense that noticed something and why it acted.
- **It runs several ops at once,** each a `Task(…)` block.
- **It checks and undoes its own work.** A landing that makes a sense worse is rolled back without asking, and the rollback is journaled.
- **Every landing shows its undo** (`/undo o-81`), and every decision its reason (`/why o-76`).
- **Every block states the autonomy it ran under.** Its second line says whether it may act or may only propose, for that category (for example "kernel tests are at act"), so the operator can watch O+V earn L4/L5.
- **The North Star tier (A–D) is shown** in the attach line and in `/organism`, with what the next tier needs. It is not in the hint line.
- **Coming back:** when the operator returns (JARVIS senses presence), one "while you were away" block summarises what landed, what was held, what needs the operator, and the spend.

```
⏺ O+V attached to JARVIS. While you were away (2h 10m) I landed 2 changes,
  held 1, and need you for 1. Spent $0.21 of $3.00.
  ⎿  /away for the full list

⏺ Body saw the kernel stall for 9.4s in memory redaction.
  I'm fixing it now; kernel tests are at act.

⏺ Task(o-82 · move redaction off the event loop)
  ⎿  Read 3 files
  ⎿  Update(backend/core/redaction.py)
  ⎿  Running 42 tests…

⏺ Task(o-83 · cache the Calendar layout for Sight)
  ⎿  Planning…

⏺ I undid o-76 myself. Hands' click success fell from 98% to 91% after it
  landed, so I rolled it back and opened f-35 to find out why.
  ⎿  /why o-76
```

### 4.1 The finished op
When an op ends, its final block goes into the transcript:
- its steps with durations;
- its tool calls, collapsed (`ctrl+o to expand`);
- one totals line: outcome, elapsed time, tokens in and out, and cost.

The outcome is one of: `landed` (with its commit, and whether it is held for restart), `proposed`, `vetoed — <rung>: <reason> · $0.00`, `undone — <why>`, or `failed — <typed reason>`. The cost is read from the op's CostGovernor entry, which counts every phase since fix/ov-pay-after-veto, so the block and the hint line cannot disagree.

## 5. The bottom: spinner line, framed input, hint line
The hint line under the input changes with state, as Claude Code's does. It shows only what matters now. It is not a dashboard; the senses strip is gone (§8).

| State | Left side | Right side |
|---|---|---|
| idle | `? for shortcuts` | `watching 5 senses · 4 in backlog` |
| O+V working | `esc to steer · ctrl+o to expand` | `2 ops` |
| agents running | `↓ to view agents` | `3 agents · 4 in backlog` |
| operator talking to JARVIS | `JARVIS is listening` | `Hearing live` |
| needs you | `1 needs you · tab to review` (amber) | — |
| typing `/` | the command list opens under the input, with descriptions | — |
| shift+tab | cycles autonomy `watch → explore → approval → notify → safe_auto` (as Claude Code cycles its modes) | — |
| just returned | `while you were away: 2 landed · 1 needs you` | — |
| autonomous budget spent | — | `autonomous budget spent · resumes 00:00` |
| standing grant in use | — | `grant $6.40 of $20 this month` |
| grant ceiling reached | — | `grant ceiling reached · free lanes only until 1 Jan` |
| close to the cap | — | `$2.76 of $3.00 · autonomous work pauses at the cap` |
| account credit low | — | `credit low · auto-reload on` / `credit low · top up in Console` |
| memory tight | — | `memory tight · 2 optional parts shed` |

When two states apply at once, the higher one in this table wins. Each side is truncated at a field boundary, never mid-word.

## 6. Agents: the list under the prompt
This is what Claude Code calls subagents, shown as background tasks under the prompt. In O+V, each op, or each parallel worker inside an op (generation streams, the subagent orchestrator), is an agent.

```
  ↓ to view agents                                     3 agents · 4 in backlog

  ⏺ o-82  Body · move redaction off the event loop      running tests · 1m 10s
  ⏺ o-83  Sight · cache the Calendar layout              planning · 22s
  ⏺ o-84  Sight · profile the screen read (shadow)       reading · 8s
```
- **↓ from an empty prompt** moves into the list; **Enter** opens that agent's full transcript on the §2 grid (every call, output, diff, tokens and cost).
- **Inside an agent:** steer it, pause it at its next phase boundary (the same per-phase gate as the rung veto, so no paid call follows a pause), or stop it (the cancel path to POSTMORTEM). **Esc** returns to the journal.
- **Each row names the sense that started it.** A finished agent leaves the list, and its final block (§4.1) goes into the journal.

## 7. Talk, steer, approve
**Talk.**
- A line not starting with `/` is talk or a goal. One classifier decides, from the live capability contracts (no phrase lists), and its verdict is visible.
- Answers stream in a `⏺` block, with markdown rendered after each line ends.
- Context is kept per session: the last turns (count set by policy) plus the view model, so "what are you doing and why" is answered from facts.
- **Steer:** talk that names a running op is offered to that op as guidance. `esc` on the live work opens a one-line steer prompt.
- **Autonomy by talk as well as keys:** "be more careful" or "go ahead on tests" becomes the proactive-mode request (the same one shift+tab makes). The new rung and the reason are echoed in one line, and it is never applied silently.
- **Pasted text collapses** to `[Pasted text #1 +40 lines]` in the input, as in Claude Code, and expands on demand.

**Interruptions are graded:**
1. Routine work: a dim one-line block.
2. Notable work: a full block.
3. Needs you: amber, pinned in the hint line until handled.
4. Away and urgent: also spoken by JARVIS, if the operator allows it (open decision, §12).
   JARVIS may say "one thing needs you in O+V". **Approving by voice** is allowed only after Item 6's voice-gated signed token exists. Until then, a spoken "yes" never approves anything.

**Only constitutional limits interrupt:**
- money beyond the standing grant (§13);
- protected zones;
- anything irreversible;
- anything outside the repo;
- trust below `act` for the category.

**Approve in line.** The decision block sits under the visible diff. The §4.3 chip rules stand:
- `Tab` prefills into an empty prompt and `Enter` runs it;
- no chip runs on a bare `Enter`;
- nothing destructive is ever one key.

```
⏺ Hearing: o-77 needs you. Production code on hearing is at propose (9/12
  toward act).

⏺ Update(backend/voice/mic_profiles.py)
  ⎿  Updated mic_profiles.py with 1 addition and 1 removal
        88 -    bias_terms = ["JARVIS"]
        88 +    bias_terms = profile.learned_bias_terms()

  ▸ approve o-77            /landings approve o-77      tab
  ▸ reject with a reason    /landings reject o-77 …
  ▸ edit before landing     /landings edit o-77
  ▸ later                   /defer o-77
```
A rejection's reason goes to the trust ledger. Approvals raise the category's trust record, shown as progress toward `act`.

## 8. The five senses, live
When the operator talks to JARVIS, the cockpit shows the turn as it happens:
- while the turn runs, the spinner line carries it: `✻ JARVIS is answering… (2.1s · Hearing ✓ · Hands ✓ · Sight reading)`;
- when it ends, one block goes into the transcript, with one `⎿` line per sense and O+V's reading under it.

```
⏺ You said to JARVIS: "open my calendar and read tomorrow's first meeting"
  ⎿  Hearing   heard you in 0.4s · voice verified
  ⎿  Hands     opened Calendar in 0.6s
  ⎿  Sight     read 3 events in 2.3s (usually 1.2s)
  ⎿  Body      first sound at 4.9s · memory ok
  ⎿  Promise   nothing new to keep

⏺ Sight was slow on Calendar for the 3rd time today. I'm profiling the
  screen read in a shadow copy; nothing on your Mac changes.
  ⎿  finding f-36 → o-84 queued
```
- A sense appears only when it has something to say, as the first word of a block. `/senses` shows the full table: each sense's mode, trust record and last finding.
- "Usually" values are learned latencies from the sense ledgers, never constants.
- Raw audio and screen pixels are never shown or stored by the cockpit; only the sense ledgers' derived facts are.

## 9. One event stream: cockpit, supervisor log, backlog
- Senses, findings, incidents, ops, landings, undos and budget changes are **typed events with one ID each** (`f-36`, `i-9`, `o-82`), published once.
- **The cockpit** renders them as blocks. **The unified supervisor's log** writes the same events as timestamped lines with the same IDs, so `grep o-82` tells the same story in both:
  ```
  01:31:07 O+V     o-76 undone · Hands click success 98%→91% · finding f-35
  01:31:09 Body    stall 9.4s in redaction · incident i-9 → o-82
  01:32:40 Sight   Calendar read 2.3s (usual 1.2s) · finding f-36 → o-84
  ```
- **The backlog is one queue.** The hint line's `4 in backlog`, `/backlog` in the cockpit, and the supervisor's report all read it. Each entry shows its origin sense, priority, expected cost and next window.
- At attach, the supervisor contributes one line (kernel, O+V, memory verdict). Boot detail stays behind `/organism`.

## 10. Architecture
- **`CockpitViewModel`** (§4.1 of the North Star report) gains:
  - `ops`: per op, its origin sense, reason, autonomy, steps (phase, elapsed, tokens, cost), tool calls, diff refs and outcome;
  - `agents`;
  - `conversation`: turns, plus the streaming turn;
  - `decisions`;
  - `sense_turns`;
  - `hint_state`;
  - `budget`: allowance, grant use, credit forecast.
- It is built in the daemon only from existing sources: the event stream (§9), the CostGovernor entries, the phase dispatcher's per-phase events, the SerpentFlow tool-render chokepoint, the landings queue and the trust ledger.
- **One pure renderer:** `render(view_model, width) -> lines`, the same in the in-process REPL and in `ov attach`, so the two cannot differ. The attach protocol gains a `view` frame; the `line` and `markup` frames are removed in the last slice.
- **Library:** prompt_toolkit for the input, live region, snake frame and hint line (already used, and cross-platform), with Rich for markdown and diffs. Textual only if a measured requirement fails.
- **Borrowed patterns, not code:**
  - Claude Code: the grid, subagents as background tasks, mode cycling;
  - Gemini CLI: a static transcript plus a live region;
  - Codex CLI: approvals beside diffs;
  - opencode: session context.

## 11. Fixes this removes (from the 2026-12-06 screenshots)
1. **Three mode names:** one canonical mode, cycled with shift+tab.
2. **$0.00 vs $0.25 spend:** one CostGovernor source, now complete.
3. **"0 ops" while an op ran:** counted from the pool.
4. **False stale-binary warning:** `samefile`, in Step 3A.
5. **Double echo:** one echo.
6. **Raw op id with no outcome:** the totals line.
7. **Gap, half box, cut footer, absolute path:** the §2 grid, no boxes, a width-aware hint line, relative paths.

## 12. Build slices and acceptance
Each slice is its own PR, with the full test, mutant and comparison bar.

**Status (2026-12-12):** slices 1–3 merged (#71299, #71300; the event stream earlier). Slice 4: the agent list and hint states merged (#71301); the five-senses turn blocks are slice 4b (§18.1), next. Slice 5 and slice 7 not started; slice 6 partly done. Item-by-item status is in `reports/2026-12-09-status-checklist-and-l4-additions.md`.
1. The event stream with shared IDs (§9), and the supervisor log writing from it.
2. `CockpitViewModel` plus `render()` with golden tests on the §2 grid (fixes 1–3).
3. Op blocks, `Task(…)` blocks, tool-call formatting (§2.1), the spinner and the snake frame (fix 6).
4. The agent list (§6), the hint-line states (§5), and the five-senses turn blocks (§8).
5. Talk and steer, inline decisions, the away summary, undo, and the budget states (§7, §13).
6. The attach `view` frame, then removal of the `line`/`markup` duplicates, the boxes and the banners (fixes 5 and 7).
7. Commands at L5 (§16): automatic surfacing, plain-words routing for every command, and the reserved operator powers.

The six approved L5 features (§15) are built inside these slices: the five-sense snake and thinking-on-demand in slice 3; announce-then-act, the tab title and the notification in slice 4; the daily brief and `/replay` in slice 5.

**Golden tests** render a scripted session (a fake organism with recorded events) at 60, 80, 120 and 200 columns, and assert:
- every column position in the §2 table;
- no inline result after a call, and no right-aligned clock time;
- no line wider than the terminal, and no absolute path;
- one echo, and one mode name;
- spend equal to the CostGovernor total;
- the correct hint line for each §5 state;
- no redraw outside the live region and frame;
- zero frames drawn while idle.

**Decisions (locked by the operator, 2026-12-07):**
1. **The layout and the seven slices are approved.** The input frame is the two purple rules with the snake on the top rule (§14), not a rounded box; the golden tests assert the two rules and the snake.
2. **`esc` is the steer key.**
   - Pause stops at the next phase seam, through the per-phase gate, so no paid call follows a pause.
   - Stop cancels at once and the op goes to POSTMORTEM.
3. **A rejection requires a reason:** a category declared in policy (`wrong_fix`, `unsafe_scope`, `style`, `timing_defer`) plus optional detail.
   - Only `wrong_fix` and `unsafe_scope` demote in TrustLedgerCore.
   - `timing_defer` never counts against code-quality trust.
4. **The spoken away summary and urgent items are approved, gated by presence and privacy.**
   - One concise, structure-only summary on a verified return.
   - At most one urgent notice per `policy.urgent_voice_cooldown_s`.
   - Never read aloud: file paths, diffs, secrets or dollar amounts.
   - No speech during quiet hours, an active call, a microphone in use by another app, or macOS Focus / Do Not Disturb. The notification and the amber tab title are used instead.
   - No approval by voice until Item 6's Secure Enclave voice-signed token exists.

The structural rules the slices are built to are in §17.

## 13. Locked decision: the standing budget grant (operator, 2026-12-07)
- O+V may raise its own autonomous daily allowance **without asking**, only for work it rates **P0 or P1**, up to **$20 per calendar month** in total. The ceiling lives in `brain_selection_policy.yaml`, not in code.
- It decides alone, from expected cost against value (the cost governor's allocator), and **tells after**:
  ```
  ⏺ I raised today's autonomous budget from $3.00 to $3.60 to finish o-85
    (Body kernel stall, P0). Standing grant: $6.40 of $20.00 used this month.
    ⎿  /budget why o-85 · /budget revoke
  ```
- At the ceiling it stops raising, says so once, and continues on the free lanes (J-Prime; DoubleWord within budget). P2 and lower work waits for the next window.
- **The owner's reserve is separate.** When the autonomous share is spent, the operator's own goals still run from the reserve.
- **The operator can always raise by hand:** for P2+ work, or beyond the ceiling, with `/budget raise <usd> --for <op>`. This is approved by the operator's key, never by O+V or an agent.
- The grant is signed once with the Item 6 key. `/budget revoke` ends it instantly. No message, peer or agent can create, raise or extend it, and O+V can never change its own ceiling.
- **Account credit:** O+V never buys credits or holds payment details. Top-ups come from the Anthropic Console's automatic reload, set by the operator. O+V forecasts the credit from its ledger. On a credit refusal it skips the Claude lane at once, with no retry, and shows one amber line. After a top-up, `/lanes recheck` brings the Claude lane back.
- **Hint-line states:**
  - `grant $6.40 of $20 this month`;
  - `grant ceiling reached · free lanes only until 1 Jan`;
  - `credit low · auto-reload on` or `credit low · top up in Console`.

## 14. Audit of the current cockpit (operator's screenshot, 2026-12-06 19:35, session bt-2026-12-07-030940)

**Keep (these are the O+V theme):** the pixel ouroboros-and-V mark; the green-to-purple palette; the two purple rules around the prompt with the snake on the top rule; the `●  Name(argument)` call line, which is already Claude Code's shape.

**Input frame decision:** keep the existing two-rule prompt (a rule above, a rule below, snake on the top rule). It replaces the rounded box drawn in the mockups of §3, §5 and §6.

| # | What the screenshot shows | Why it is wrong | Fix (section) |
|---|---|---|---|
| 1 | The mark, then about 6 empty rows before any content | a third of the screen is spent on nothing | the mark only at first launch, with content directly under it (§3) |
| 2 | Identity stated 3 times: `O+V v0.1.0`, `ouroboros + venom`, and a box `OUROBOROS + VENOM autonomous coding organism` | one fact, three places | one attach line (§9) |
| 3 | Six names for one system: O+V, Ouroboros + Venom, Karen, the organism, JARVIS, sentinel | the operator cannot tell who is speaking | O+V speaks as "I"; senses are named by sense; Karen is named only when voice is on |
| 4 | The `Karen ▸ attached …` line carries 3 instructions and wraps | onboarding text in the transcript | `? for shortcuts` in the hint line (§5) |
| 5 | A bold amber "stale ov binary" warning with two absolute paths, advising `pip install -e` | false alarm: the two paths differ only by letter case (`jarvis` / `JARVIS`) on a case-insensitive disk; the advice would change the environment; it is the loudest thing on screen | `os.path.samefile` (Step 3A); a real mismatch becomes one amber line, with no install advice |
| 6 | The help box: its side borders are broken, it has an empty row inside, and it lists 4 commands | boxes break at widths; help is not transcript content | no boxes (§2); `/` opens the command list (§5) |
| 7 | `mode: Governed (SAFE_AUTO auto-apply)` above, and `mode OBSERVE / sentinel dormant` plus `IDLE` plus `landings HELD` below | "auto-apply" and "held" contradict each other | one canonical mode (§5, §10) |
| 8 | Budget shown twice (`$0.00 / $0.60`, `$0.00/$0.60`), health twice, cwd twice | duplicates | each fact once, and only when it matters (§5) |
| 9 | An absolute debug-log path on its own line | noise; breaks the path rule | relative, and only in `/organism` (§2) |
| 10 | Three rule styles and lengths: dotted (top), green half-width (middle), purple full-width (prompt) | no visual system | only the two prompt rules remain |
| 11 | The input is echoed twice (`❯ add a…`, then `you: add a…`) | double echo | one dim echo (§2) |
| 12 | `● OperatorChat(add a missing docstring to one function in a non…)  queued` | an internal class name; the text is underlined like a link and cut; "queued" has no reason, elapsed time or outcome, after 20 minutes | a goal block with its lifecycle and reason (§4, §4.1) |
| 13 | `0 ops · 1 agent` while a request is queued, and `IDLE` | wrong counts | counted from the pool (§10) |
| 14 | A grey strip mixing status and keys: `voice: off ('wake') · 0 ops · 1 agent · ^X ^L lanes · 'detach' to leave · Space ⇄ Mic` | a status-and-key dashboard, partly highlighted, with mixed quote styles | the hint line (§5); keys in `?` |
| 15 | A two-line footer ending in a comma (`… landings HELD (while JARVIS runs),`), with `53 held`, `prev:chat` and `24 sensors` | cut mid-sentence; internal jargon; "24 sensors" against five senses | one hint line, truncated at field boundaries (§5); plain words |
| 16 | Almost all text is the same bright green | no hierarchy: body, commands, echoes and status look alike, so only the false warning stands out | colour carries meaning; secondary text is dim (§3) |
| 17 | At least five different left indents (0, 1, 2, 3, 4) | no grid | the §2 grid |
| 18 | The terminal tab reads `…n3 -m backend.core.ouroboros.cli.ov` | the tab says nothing useful | the tab title is set to `O+V · jarvis · 1 op`, with a mark when something needs the operator |

## 15. L5 features (approved by the operator, 2026-12-07; all six are in the build plan)
Slices: features 1 and 6 in slice 3; features 2 and 3 in slice 4; features 4 and 5 in slice 5.
1. **The snake is the five senses.** Its body has five segments, one per sense. A segment lights when that sense reports, and the ball is the work being chased. The snake's speed follows the real load. Idle means still.
2. **Announce, then act.** Before a notable autonomous op starts, one line appears: `Next: o-84 profile Sight's screen read · starts in 10s · esc to hold`. The countdown length is set by policy. This makes it proactive without surprises.
3. **The tab title and one notification.** The terminal tab shows the state. A needs-you item raises one system notification (never sound, unless voice is allowed).
4. **A daily brief.** At the first attach of the day: what it learned, what it landed and undid, trust gained per sense, spend against the grant, and its top three plans.
5. **`/replay <id>`.** Replays any op or sense turn step by step from the event stream (the session-replay ring already exists).
6. **Thinking out loud, on demand.** With `ctrl+o` on live work, O+V's reasoning for its current step is shown dim, as Claude Code shows thinking.

## 16. Commands at L5: the operator never has to type one (operator direction, 2026-12-07)
The cockpit has about 60 `/` commands today. At L5 they are O+V's own tools, not the operator's chores. Each command falls into one of three groups:

| Group | Examples today | At L5 |
|---|---|---|
| **Looking** (it shows something) | `/status` `/organism` `/preflight` `/ops` `/tasks` `/cost` `/spend` `/liquidity` `/risk` `/lessons` `/postmortems` `/provenance` `/memory` | O+V shows it by itself when it matters: a hint-line state, a block, the daily brief. Otherwise the operator asks in plain words ("how much have you spent?") and O+V runs the command itself and answers. |
| **Housekeeping** (it does routine work) | `/expand` `/verify-confirm` `/resume` `/review` `/test` `/tdd` `/plan` `/accept` and `/approvals` for categories already at act | O+V does it itself and journals one line. No key is needed. |
| **Operator powers** (only the operator may decide) | `/stop` `/stop-all` `/pause` `/undo` `/reject` `/deny` `/budget` `/permissions` `/allow` `/always` `/mutation-gate` `/shutdown`, and approving below-act or protected-zone work | They stay the operator's. But they are offered, not memorised: a chip under the relevant block, `Tab` to prefill, or plain words ("stop that", "undo the last one"). O+V repeats what it understood before anything destructive runs. |

Rules:
- **Plain words reach every command.** One router maps talk to a command through the live capability contracts (each command declares what it does). There are no phrase lists in code. The chosen command is echoed dim (`⎿  ran /cost`), so the operator always sees what happened and learns the shortcut for free.
- **`/` stays as a power-user shortcut** with the command list and descriptions, exactly as in Claude Code. It is never required.
- **Destructive or authority-changing commands are never run from an ambiguous sentence.** O+V asks one confirming question, or shows the chip.
- **Nothing in the operator-powers group is ever automated.** O+V can propose it, with its reason, but the key is the operator's (or the Item 6 signed grant).
- **Commands the cockpit no longer needs are removed.** Anything whose only purpose is covered by automatic surfacing is deleted in slice 7, after a use count from real sessions. Slice 7 lists each removal.

```
> how much have you spent today, and is anything stuck?

⏺ $0.21 of $3.00 today; the standing grant is untouched. Nothing is stuck:
  2 ops are running and o-79 is waiting for you.
  ⎿  ran /cost and /ops

> stop the calendar one

⏺ Stop o-83 (cache the Calendar layout for Sight)? It is 40s into planning
  and has spent $0.002.
  ▸ stop o-83      /stop o-83      tab
  ▸ let it finish
```

## 17. Structural locks (operator, 2026-12-07)
These bind every slice. Each names the slice that builds it.
They were first written L1–L6, which clashed with the autonomy levels L4 and L5 (§0); "lock L4" in code and tests means Lock 4.

**Lock 1. Budget labels come from policy (slice 5).**
- Every budget figure the cockpit shows is read from a named envelope in `brain_selection_policy.yaml`: `autonomous_daily_usd`, `owner_reserve_usd`, `hourly_velocity_usd`, `standing_grant_monthly_usd`. No figure is written in code or in a test as a constant.
- North Star §6 sets the values: $5.00 a day, of which $3.00 is autonomous and $2.00 is the protected owner reserve. $1.50 is the hourly velocity cap, not a daily budget.
- The dollar figures in this document's mock-ups are examples of those envelopes.

**Lock 2. `esc` is a deterministic four-level stack (slice 5).** Each press does the first of these that applies:
1. dismiss the `/` menu or a chip's prefill;
2. leave the agent drill-down;
3. hold the announce-then-act countdown that is running;
4. open the one-line steer bar. With more than one op running, a one-key target selector comes first (`1: o-82 | 2: o-83`).

- A bare `esc` is told from an escape sequence by a POSIX `ttimeoutlen` guard.
- `shift+tab` steps autonomy down freely. A step up into `notify` or `safe_auto` is capped by Item 6, `protected_zones.yaml` and TrustLedgerCore, and the cockpit echoes the exact mode reached and the cap that applied.

**Lock 3. The snake and the attach protocol (slices 3 and 6).**
- The five-sense snake is animated inside `ov`, from semantic state only (`load`, `sense_pulse_mask`, `needs_you`, `idle`), at no more than `policy.snake_max_hz`.
- Every timer is disarmed when idle or under `reduced_motion`: zero frames are drawn while idle, and a golden test asserts it.
- Attach sends one `view_snapshot` on attach and on reattach, then coalesced `view_patch` frames at no more than `policy.cockpit_max_hz`. A phase completion or a decision block is flushed at once.

**Lock 4. The event spine (slice 1, built: `backend/core/event_spine.py`).**
- One bounded, monotonically numbered ring of events in owner-only (0600) files, with shared `f-`, `i-` and `o-` identifiers.
- One publisher path. A publish is an enqueue: it takes no file and no lock, and never blocks or raises.
- `ov attach`, the unified supervisor's log writer (through its queued handlers), the backlog view and `/replay <id>` each read from their own position.
- A slow or detached reader can never slow O+V or the kernel. A reader that fell behind is told how many events it missed.
- A search for an identifier in the supervisor's log finds every line the cockpit shows about it.

**Lock 5. `ctrl+o`, the live region and `$EDITOR` (slices 3 and 5).**
- The live region is at most `floor(rows * policy.max_live_region_ratio)` lines, and reflows cleanly on SIGWINCH.
- On a live block, `ctrl+o` toggles tool output and dim thinking in place.
- On finalized scrollback, `ctrl+o` or `/replay <id>` appends a read-only detail block. Scrollback is never redrawn.
- `/landings edit <id>` suspends the raw TTY for `$EDITOR`.
  - An unchanged file is a cancel.
  - A changed file is validated again: `git apply --check`, `protected_zones`, then the tests.
  - The landing records `operator_edited_from(<id>)`, so TrustLedgerCore never credits O+V for code a human edited.

**Lock 6. Prompt-injection isolation (slice 7).**
- The plain-words router accepts only verified `owner_cockpit` input, and `owner_voice` once Item 6 exists.
- Text from a file, a diff, the screen or an MCP server can never invoke a command.
- A `Looking` command runs at once and echoes what ran (`⎿  ran /cost`).
- An `Operator powers` command always needs a confirm chip (`Tab`, then `Enter`).

## 18. Five-senses turn blocks, the improvement loop, and L4/L5 (operator, 2026-12-09)
Added after research on the built Slice 4 branch (`c56-cockpit-hints`, with Slice 3 and PR W under it). §8 said what a turn block shows; this section says why it isn't built, what it is built from, how O+V's own work on a sense looks, and what L5 looks like on screen.

### 18.1 Five-senses turn blocks (slice 4b)

**Why they don't exist yet (found in the code, 2026-12-09):**
1. **No sense or turn event reaches the cockpit.** `event_spine.KINDS` holds only op, backlog, finding/incident (reserved) and `spine.dropped`; its comment defers sense events to "the slice that brings their ledgers onto this stream". Nothing publishes a finding or a sense event today.
2. **The snake's segments never light (a Slice 3 bug).** `cockpit_live` lights a segment when an event's `who` is a sense, but every spine event's `who` is a process role (`JARVIS` or `O+V`).
3. **One spoken turn has three IDs, and two senses have none.** `turn_trace` keys the turn by `command_id`; the hearing outcomes by the utterance's `turn_id`; the promise audit by memory row numbers. The hands ledger and Sight's observation ledger record only the session and a time. Joining them on time windows would be a workaround, not a fix.
4. **The senses are listed twice.** `cockpit.senses: [Hearing, Hands, Sight, Body, Promise]` sits beside `senses.declared`, which `sense_registry` reads. They will drift.
5. **"Usually" exists in one place only.** The only learned latency is the per-stage median inside `body_sense`'s clustering. Nothing else can reuse it, and it has no context (Sight in Calendar versus Sight in Safari).

**What it is built from (all on main already):** `turn_trace` opens every voice turn as a root span carried by contextvars; `turn_trace.structure()` strips a turn to what a sense may read (never the words, audio or a stage's attributes); its `looks` and `acts` already record what Sight and Hands did inside the turn; the spine is cross-process and costs its publisher one `put_nowait`.

**The design:**
1. **One turn ID, carried ambiently.** A `v-N` family joins `f`, `i` and `o` in `event_spine.ID_PREFIX` (`v-`, not `t-`: `t-` is the tool body's; see §19). Every ledger writer stamps the turn it runs inside from the contextvar (`asyncio.to_thread` copies the context), so no ID is threaded through code.
2. **The kernel publishes structure, never meaning.** New kinds `turn.opened`, `turn.milestone`, `turn.look`, `turn.act` and `turn.settled`, carrying only what `structure()` allows. The runtime still never imports O+V.
3. **Each sense describes its own part of a turn.** The `Sense` declaration gains `turn_line(turn, own_records, baseline)`, returning that sense's `⎿` line or nothing. The renderer has no per-sense table. The snake's segment count, order and labels come from `sense_registry`, and `cockpit.senses` is deleted. A sixth sense needs no cockpit code.
4. **One learned-baseline service.** A streaming median and spread per `(sense, stage, context)`, extracted from `body_sense` so both read one source. "(usually 1.2s in Calendar)" appears only when the turn is surprising against that sense's own spread, and only past `baseline_min_samples`. No fixed thresholds.
5. **Findings and senses on the spine.** `SenseSensor` publishes `finding.opened` with the `v-N` IDs that formed the cluster, and each sense publishes under its own name. O+V's reading block joins turn → finding → op by ID, and the snake lights from real sense events.
6. **Adaptive commit.** A turn block stays in the live region until every sense that took part has settled, or that sense's learned settle time (its p95) has passed. Only then does it go to scrollback. Facts that arrive later go into O+V's reading block, so scrollback is never rewritten (§2).

**During the turn** (live region; the snake lights Hearing and Hands):
```
⏺ You said to JARVIS: "open my calendar and read tomorrow's first meeting"
  ⎿  Hearing   heard you in 0.4s · voice verified
  ⎿  Hands     opening Calendar…

✻ JARVIS is answering… (2.1s · Hearing ✓ · Hands … · Sight waiting)
━━━━━━━━━━━━━━━━━━━━━━━━━━━●●○○○◉━━━━━━━━━━━━━━━━━
>
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  JARVIS is listening                                            Hearing live
```

**After it** (two blocks; the reading arrives once the senses have settled):
```
⏺ You said to JARVIS: "open my calendar and read tomorrow's first meeting"
  ⎿  Hearing   heard you in 0.4s · voice verified
  ⎿  Hands     opened Calendar in 0.6s
  ⎿  Sight     read 3 events in 2.3s (usually 1.2s in Calendar)
  ⎿  Body      first sound at 4.9s

⏺ Sight was slow on Calendar for the 3rd time today. I'm profiling the
  screen read in a shadow copy; nothing on your Mac changes.
  ⎿  v-212 → f-36 → o-84 queued
```

**ctrl+o on a turn:** the stage timeline, the one view where clock times appear.
```
  ⎿  Sight     read 3 events in 2.3s (usually 1.2s in Calendar)
               ├ look  ax_tree       0.3s
               ├ look  screen_read   1.9s   1.6× its usual
               └ parse               0.1s
```

**Edge cases:**

| Case | What the cockpit shows |
|---|---|
| Interrupted turn | One block ending `↳ you cut in at 3.1s`; a turn that continues it links to it by ID |
| Speaker not verified | `⏺ Someone spoke; not your voice. Words not kept.` with Hearing's line only |
| Cockpit attached mid-turn or afterwards | Recent turns replayed from the spine; dropped events become `1 turn not shown`, never a silent gap |
| A turn while ops run | Ordered by spine number; a turn never splits an op's `Task(…)` block |
| Kernel restarts mid-turn | `turn.opened` with no settle closes as `unfinished` after the turn's learned length |

**Privacy:** the words never go on the spine or into the supervisor log. Only the owner's verified cockpit reads them, from the 0600 turn-trace file, and only when `words_kept` allows. The supervisor log line is `v-212 Sight read 2.3s (usual 1.2s) · f-36`.

**Build order** (on main; the waveform, PR W, merged as #71302): (1) the turn ID, spine kinds and ledger stamps (merged, #71286); (2) the baseline service extracted from `body_sense` (it exists and body and hands use it, #71286; its context keys and "only when surprising" remain); (3) `Sense.turn_line`, findings on the spine, the snake from the registry; (4) view model, renderer and golden tests at 60/80/120/200 columns, with the full test, mutant and comparison bar.

**Decided by the operator (2026-12-12):**
1. **The quote line is derived, never the words:** `⏺ You spoke to JARVIS → open_app(Calendar), check_calendar`. It names each capability the turn ran (declared code names, as a tool call is shown in §2.1) and, inside the brackets, only an argument the action's contract declares as naming an **app** (`ActionContract.names`). Never a window, a file or a person.
2. **Quiet senses are folded into one dim line:** `Body ok · Promise —`. `ok` means the sense watches turns and this one had nothing of it; `—` means the sense has no turn line.
3. ~~The dark snake~~ Decided 2026-12-09: fixed in `c56-cockpit-ops` (Slice 3) before it merges, not in 4b.

**4b part 1 as built (each sense says its part of a turn):**
- **An action keeps the app it acted in.** `turn_trace.acted(..., app=)`: the orchestrator passes the value of the first argument the action's contract names as an `app` (`runtime_task_orchestrator._app`). Kept in `turn.act` and in the settled turn's `acts`.
- **One reader, no per-sense code.** `governance/sense_turns.py` reads the spine in O+V's process (held by the intake layer with its sensors). On each `turn.settled` it publishes one `sense.turn` event per sense that the policy's `sense_turns.senses` declares, in `senses.declared` order, under the sense's own name (so the snake lights from a real sense event), with `refs: [v-N]` and `of` (how many lines the turn has, so the cockpit knows when the block is whole).
- **A sense's part is declared, not coded.** Each entry names the turn stages that are the sense's (a name ending in `.` is a family: `hands.`, `screen.`) or the milestone it reads (`first_sound`), and its words (`says`, with one `{t}`). Its time is the span its stages cover; nested stages count once.
- **Lines come from the turn's structure, not the sense ledgers.** The ledgers are written on their own schedule (hands off the loop, hearing only for unsure hearings) and the senses read them only after `senses.settle_s` of quiet: too late for a block drawn as the turn ends.
- **"Usually" only when surprising.** Learned per app (when enough turns acted in it) and over every turn, from the last `recent_turns` settled turns in the kernel's turn ledger, by `sense_baseline` under the section's own rule. The turn itself is never its own history.
- Not built in part 1: the view model, the renderer and the golden tests (part 2); the live per-sense lines while a turn runs (the spinner line carries the turn until it settles); findings on the spine (`finding.opened`).

### 18.2 The improvement loop: O+V writing code to improve a sense
Every fix to a sense is one chain, and each step is one block on the §2 grid:

**finding → announce → plan → code → test → measure in a shadow copy → land at the next restart → prove it on real turns → keep or undo**

The mockups are at L4 for Sight: it may change Sight's own code, nothing in a protected zone.

1. **The finding**, out of the turn blocks:
```
⏺ Sight was slow on Calendar for the 3rd time today (2.3s, usually 1.2s).
  The time goes to the screen read, not the app.
  ⎿  v-212 · v-219 · v-231 → f-36
```
2. **Announce, then act** (feature 2; the countdown is policy's):
```
⏺ Next: o-84 make Sight's Calendar read faster · Sight is at act
  ⎿  starts in 10s · esc to hold
```
3. **The work**, one `Task(…)` block; the thinking line shows only on ctrl+o (feature 6):
```
⏺ Task(o-84 · make Sight's Calendar read faster)
  ⎿  Read(backend/vision/loop_step.py)
  ⎿  Read 4 turn traces (ctrl+o to expand)
  ⎿  Thinking: the screen read re-captures the whole display on every look;
     the accessibility tree already names the window. Read only that region.
  ⎿  Update(backend/vision/loop_step.py)
       212 -        frame = capture.full_display(display_id)
       212 +        frame = capture.region(display_id, window.bounds)
  ⎿  Bash(pytest tests/vision -q)
     ⎿  214 passed (38s)
  ⎿  Shadow: replaying 12 recorded Calendar reads…
```
4. **The result**, measured on the same ledger the finding came from, landed and held for restart (O+V never changes a running JARVIS):
```
⏺ o-84 landed (a41f2c9), held for restart. Sight's Calendar read in shadow:
  2.3s → 0.9s over 12 replays; nothing else got slower.
  ⎿  4 steps · 3m 12s · ↓ 18k ↑ 2.1k tokens · $0.06
  ⎿  /undo o-84 · /why o-84
```
5. **Proof after the restart**, from real turns:
```
⏺ Sight's Calendar reads since o-84: 0.8s over 9 turns (usually 2.3s before).
  Kept. Sight earned trust on screen reads (31 kept, 1 undone).
  ⎿  f-36 closed
```
6. **Or the undo**, without asking, when any sense got worse (every landing is checked against all the senses, not only its own):
```
⏺ I undid o-84 myself. Sight's Calendar reads got faster, but Hands' click
  success in Calendar fell from 98% to 91%: the smaller region missed the
  toolbar. Opened f-41 to find out why.
  ⎿  /why o-84
```

**The bottom while it runs:**
```
✻ o-84 measuring in shadow… (2m 40s · ↓ 18k tokens · $0.06 · esc to steer)
━━━━━━━━━━━━━━━━━━━━━━━━━●●●◉○━━━━━━━━━━━━━━━━━━━━━━━━━━━
>
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  esc to steer · ctrl+o to expand                        1 op · $0.06 of $3.00
```

**Several fixes at once** (↓ from an empty prompt, §6). A change to a protected zone, such as the voiceprint, stops for the operator at every level:
```
  ⏺ o-84  Sight · Calendar read faster            measuring · 2m 40s
  ⏺ o-85  Hearing · re-enrol the MacBook mic      needs you · consent
  ⏺ o-86  Body · move redaction off the loop      running tests · 40s
```

| | Claude Code | O+V improving a sense |
|---|---|---|
| Who starts it | you | a sense's finding, from your real turns |
| Proof it worked | tests pass | tests, then shadow replays, then real turns after the restart, on the same ledger |
| When it goes live | when you accept it | at the next kernel restart, never into a running JARVIS |
| A bad change | you notice and revert | it undoes itself and says why |
| Trust | none | each sense earns trust per kind of change, shown in every block |

### 18.3 L4 and L5
L5 is the destination, not a switch: the North Star's "Tier D is earned, not flipped". It is reached sense by sense, so Sight can be at L5 while Hearing is still at L4.

| | L4 | L5 |
|---|---|---|
| What the operator signs | a domain per sense ("Sight may act on screen reads") | a roadmap each quarter: goals, budget and limits |
| What O+V picks | fixes inside a signed domain | its own goals inside the roadmap, across the senses |
| The operator's role | review what it proposes outside its domains | read the journal, steer, sign the next roadmap |
| Interruptions | anything outside a signed domain | only constitutional limits |

**Human at every level, L5 included:** protected zones (voice unlock, the Iron Gate, voiceprints), O+V's own budget ceiling (the standing grant's $20/month), the kill switch, and any change to its own authority. That last one is the recursion bound: O+V is structurally unable to widen its own limits.

**What L5 needs first** (the locked autonomy stages and the North Star): Item 6's Secure Enclave key, so only the operator can sign a roadmap; boot quarantine and the persistent trust ledger; Slice 6 and the swarm audit; and a track record that holds per sense.

**The daily brief at L5** (feature 4):
```
⏺ Good morning. While you were away (9h) I landed 4 changes and undid 1,
  all inside roadmap Q1-2027. Nothing needs you. Spent $0.84 of $3.00.
  ⎿  Sight     2 landed · Calendar reads 2.3s → 0.8s · trust 31/1
  ⎿  Hearing   1 landed · mis-hearings on the MacBook mic −40%
  ⎿  Body      1 undone (o-91 slowed boot by 1.2s) · f-44 open
  ⎿  Next: reduce first-sound time (roadmap goal 2) · starts 10:00 · esc to hold

⏺ Roadmap Q1-2027: 3 of 5 goals on track · 41 days left
  ⎿  /roadmap
```

**The hint line** names each sense's level:
```
  ? for shortcuts                       L5 · Sight, Body · L4 · Hearing, Hands
```
shift+tab can always step a level down; stepping up needs the operator's signature.

**Path:** 4b turn blocks → Item 6 → quarantine and the persistent trust ledger → signed per-sense domains (L4) → the roadmap signature (L5), sense by sense.

## 19. Reference prefixes: one registry (slice F1, 2026-12-09)
Every short reference a person reads or types back (`/expand t-3`, `/btw cancel a-2`, `/replay v-212`) is declared once in `backend/core/ref_prefixes.py`, with exactly one owner. Every minting site and prefix constant in `backend` imports it; `tests/core/test_ref_prefixes.py` fails on a duplicate (no allowlist) and on any 1–2-letter `x-` literal written anywhere else in `backend`. `/expand` routes by the registry's kind (`ref_prefixes.kind_of`), not by a chain of literals.

| Prefix | Names | Owner |
|---|---|---|
| `o-` `f-` `i-` `v-` | op, finding, incident, turn (the event spine's families) | `event_spine` (`ID_PREFIX` is derived from the registry) |
| `t-` | tool-call body | `tool_render_store` |
| `d-` | diff | `diff_archive` |
| `n-` | narrative frame | `narrative_channel` |
| `ms-` | transcript milestone | `transcript_milestones` |
| `bg-` | background command | `command_plane` |
| `a-` | `/btw` aside | `side_channel` |
| `s-` | foreground session (persisted logs) | `foreground_session` |
| `m-` | Moltbook post (persisted) | `moltbook` |
| `p-` | permission decision | `permission_decision_archive` |
| `q-` | fast-path Q&A | `fast_path_qa` |
| `b-` | repair-tree branch | `repair_tree_archive` |
| `r-` | operation timeline | `operation_timeline` |
| `c-` | commit authority | `commit_authority_archive` |
| `bk-` `l-` `mf-` `pb-` `ga-` `mg-` `ma-` | bookmark, link frame, context manifest, phase-boundary call, grant, meta goal, memory admission | their governance modules |
| `cp-` `rc-` | workspace checkpoint, refactor checkpoint | `workspace_checkpoint`, `multi_file_refactor` |
| `u-` `cu-` `ws-` `dw-` `wk-` `fd-` | utterance, computer-use session, websocket request, DoubleWord op, wakeup, console fold | their modules |
| `op-` `bt-` | operation engine id, battle-test session | `operation_id`, `harness` |
| `cf-` `ct-` `ce-` `cd-` `cq-` `cx-` | context-ledger entries by kind | `context_ledger` |

Collisions this closed: `t-` (tool body vs background command → `bg-`), `s-` (`/btw` aside → `a-`; the session keeps `s-` because its logs are on disk), `m-` (milestone → `ms-`; Moltbook keeps `m-`, persisted), `p-` (unnamed reasoning plan → `plan-N`), `r-` (console fold → `fd-`), `cp-` (refactor → `rc-`), context-ledger `f t e d q x` → `cf ct ce cd cq cx`, and `o-`: with no spine the op-block buffer names a block by its op id instead of inventing an `o-N`, so the spine's counter is the only minter. Keyboard names (`c-`/`s-` for ctrl/shift) are `ref_prefixes.KEY_CTRL`/`KEY_SHIFT`, kept apart from references. The spine's counters survive a restart and a lost or corrupt `ids.json` (re-seeded above the highest ID on the stream); `test_event_spine.py` pins this for every family.

# Live session: Item 5 (one command plane) + burst-wait gate + Item 7 (who a turn was said to)

Run once all are merged and the checkout is fast-forwarded. JARVIS boots normally, with `senses.mode` still `observe`. Each step names what to look for, and what failure looks like.

## 0. The rerun (after the first session on 2026-12-02, `reports/2026-12-02-live-session-receipt.md`)
Every blocker that session found is fixed on main: #71229 (plug-in crash), #71230 (cockpit text), #71231 (keys and DoubleWord prices), #71232 (O+V asked again; `ov` waits), #71233 (loop stall). Before booting:
1. **Measure while it runs (Phase A).** In a separate terminal, before booting JARVIS:
   `python3 ~/.jarvis/tools/footprint_watch.py --every 5`
   It only reads, and writes `~/.jarvis/footprint-<time>.csv` (0600): each JARVIS process's real memory, page-ins and the system's free memory. Leave it running until JARVIS is stopped, then Ctrl+C.
2. **The voiceprint hash** (Section E): `shasum -a 256 ~/.jarvis/voiceprint/*.jsonl > ~/.jarvis/live-rerun-voiceprint-before.sha256`
3. Optional: in `jarvis/.env`, set `JARVIS_LOCAL_PRIME_ENABLED=false` and `JARVIS_JPRIME_PRIMACY=false` (no local model is installed any more).

**New things to see:**
- Kernel log (`~/Library/Logs/JARVIS/supervisor-<time>.log`, grep `OvSibling`): either `starting: … granted`, or `deferred: …` followed later by `the memory authority changed (memory now admits the … request refused …): asking again` and then `starting`. A deferral that is never asked again while free memory rises is a FAIL.
- `ov` opened while O+V is deferred says `JARVIS (PID …) runs O+V itself — deferred: …; waiting for it, never a second O+V`, and attaches once it starts. Any `ouroboros_battle_test.py` process that is not a child of the kernel is a FAIL (`ps -axo pid,ppid,command | grep battle_test`).
- The truth line has no literal `[dim]`, and the funding badge never says "out of credit" while Claude answers.
- Plugging the Mac in or out never ends JARVIS.

## A. One command plane (Item 5)
1. Open `ov`, attached to the kernel's O+V. Type `/risk`.
   - Pass: it shows the floor and the tiers.
   - Fail: nothing happens (the old harness `pass`).
2. Type `/budget 0.40`, then `/spend` (or the status line).
   - Pass: the enforced ceiling reads 0.40.
   - Fail: only the shown one changed.
3. Type `/plan` with no arguments.
   - Pass: the usage line names both halves (plan approval and plan review / dry-run).
4. Type `/memory topics`.
   - Pass: it answers from the attached cockpit.
5. Start a long command in the background lane (anything slow), then type `/status` (or another control verb).
   - Pass: it answers at once, not after the slow one.
6. Detach the cockpit (close the window) while O+V works. Wait about a minute, then reattach.
   - Pass: the missed lines are replayed in order with no duplicates. If the ring let some go, a dim "⋯ N line(s) … were not kept" is shown.
   - Fail: a silent gap.

## B. Burst-wait gate
7. With an operation running, look at the truth header.
   - Pass: either nothing about memory (the burst was granted at once), or `memory 1 waiting for memory (<why>)` with a reason that matches the kernel log's `[OvSibling] work burst: … granted` or `… refused (…)`.
8. Speak to JARVIS while an operation waits for memory.
   - Pass: the header says `paused: the user is being served (…)`, and the operation does not start its heavy phase during the turn.
9. Type `/cancel <op>` on a waiting operation.
   - Pass: it ends at once as cancelled. It does not wait for the next phase.
10. Kernel log, at the end of the work:
   - `work burst returned: the work ended` about 30 s after the last operation (`release_after_s`), not instantly;
   - no grant/return flapping between back-to-back operations.
11. `~/.jarvis/.../burst_grant.json` (next to `work.json`):
   - mode 0600;
   - `for_request_epoch` equals `work.json`'s `request_epoch`;
   - `kernel_pid` is the kernel's pid.

## C. What it must NOT do
- No operation is ever deferred while `burst_grant.json` says `granted` for the current epoch.
- No change that was applied is left unverified: a VERIFY wait never ends an operation.
- Killing the kernel while O+V waits makes the wait end (O+V stands alone). It does not hang.

If A and B pass with nothing from C, flip `senses.mode` to `propose`.

## D. Who a turn was said to (Item 7, #71228)
Section D does not gate the `senses.mode` flip; report what you see either way.

12. **The reported case.** Get JARVIS to ask you something (a line ending in a question, or a step waiting on a yes/no). Within about 15 s, answer without its name: "uh no jars, that's okay".
   - Pass: JARVIS takes it as your answer.
   - Fail: nothing happens (dropped as "heard, not for JARVIS").
13. **Late or long is not an answer.** After a question, wait about 30 s, then say a long sentence to someone else, without the name.
   - Pass: JARVIS ignores it.
14. **Side chatter stays side chatter.** With no question open, say to someone else: "put the pasta sauce in the jars".
   - Pass: JARVIS ignores it ("in the jars" is a noun, not a name).
15. **Only your voice.** While a question is open, let someone else (or the TV) say "yes".
   - Pass: nothing happens, and your own "yes" right after still answers it.
16. **A half-heard name, no question open** (best effort, it depends on how clearly the recogniser heard you): start a command with a mumbled "jars, …".
   - Pass: if the recogniser was unsure of the word, it runs, and an irreversible step is confirmed back first. If it heard "jars" clearly, it is dropped as before, which is also correct.

## E. Item 7: what it must NOT do
- No rescued turn teaches anything: the voiceprint calibration does not move after D (no new `voice_gate` learning lines for those turns).
- A turn that names JARVIS behaves exactly as before.

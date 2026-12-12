# JARVIS live-test checklist — one sitting

Written 2026-11-25. It covers everything merged since the last live session that did real work
(2026-11-24 21:44, the Hands session). The 2026-11-25 13:15 boot came up fine in 102 s, but it was
swamped by the "the dock" bias loop (now pruned, and fixed by #71054). The one real request in it,
"move your TextEdit to the windows display", was never acted on. So treat everything below as
**never run live**.

Order matters. Each block builds on the one before it. If a block fails, note what happened and
carry on with the next block unless the failure is marked **STOP**.

Allow about 25–35 minutes. Have a scratch TextEdit document open on your own display, holding nothing you care about.

---

## 0. Before you start (JARVIS stopped)

Run every `python3 …` command below from inside the `jarvis/` folder. `memory_scrub` exists only once the redactor PR has merged.

- [ ] **Checkout is clean main.** `git -C jarvis status --short` shows nothing, and the branch is `main`.
  Right now the checkout holds the other session's uncommitted PR D-2 (`feat/asr-adaptive-frontend`).
  Booting from it tests unmerged code, and any edit fires hot reload. Wait until D-2 is pushed and
  the checkout is back on main. **STOP if not clean.**
- [ ] **Redactor gap merged?** If the secret-redactor PR (`fix/spoken-secret-values`) has merged, JARVIS
  rescrubs `memory.db` the next time it opens it, with **no backup**. To keep a backup and see a
  preview, run this first with JARVIS stopped:
  `python3 -m backend.core.memory_scrub` (preview: counts and ids only), then
  `python3 -m backend.core.memory_scrub --apply`. If it hasn't merged, skip block 4b.
- [ ] Memory pressure is reasonable (swap was 14.8/16 GB on 11-17). Quit heavy apps.
- [ ] Nothing else is driving the desktop. No test runs are going in other sessions (tests launch apps).

## 1. Boot (#71047, #71048, #71050, #71051, #71052)

Start with plain `python3 unified_supervisor.py` (not `--restart`, which detaches, so closing the terminal won't stop JARVIS).

- [ ] Boot reaches ready, with no freeze while boot narration is speaking (#71047: narration is offered, never awaited).
- [ ] yabai: one clean status line ("installed, not loaded" or similar). No 30 s or 18 s waits, and the
  service is **not** started by JARVIS (`desktop.yabai_auto_start: false`, #71051).
- [ ] GCP: while the account is blocked, one "not asked" line. No retry storm against cloud endpoints (#71050).
- [ ] No "behind None ms" and no hedge "has no name" warnings (#71053).
- [ ] Keychain: if a prompt appears for jarvis-audiod, click **Always Allow** once (#71009 team signature).
- [ ] Note the boot time. The last one was 102 s.

## 2. Hearing (#71049, #71053, #71054, #71055)

- [ ] Talk normally near the Mac for about 20 s **without** saying "Jarvis". The log must **not** fill with
  "heard, not for JARVIS: the dock…". **STOP and report if the dock loop comes back**, because every
  later test depends on hearing.
- [ ] "Jarvis, what time is it?" gets the right answer. The turn trace carries `recognition` (per-word
  confidence and alternatives, #71055), a `channel_note` reaches the brain (#71049), and spans have
  id/parent (#71053).
- [ ] Say a sentence that ends in an unfinished word or a number ("Jarvis, set a reminder for four
  fifteen") and check the number is kept as you said it (#71044, #71045).

## 3. Feedback ladder and fast lane (#71015–#71016, #71020–#71023)

- [ ] Ask something that needs a look-up ("Jarvis, what's the weather tomorrow?"). You hear at most
  **one** acknowledgement ("One second." on a hedge, or "On it." on the first tool call), never two.
  The progress pulse is audible if the wait is long. *(Never heard yet.)*
- [ ] Note the time to first word. Haiku 5.5 hedge measured 0.51 s median offline (#71022).
- [ ] A general-knowledge question ("Jarvis, who wrote Dune?") must **not** go to the spatial/screen
  path (#71023 intent gate).

## 4. Memory and secrets (#70985–#70988, #71012, redactor PR)

- [ ] "Jarvis, what's my favorite coffee?" gets **mocha** (it was 2.1 s on 11-23).
- [ ] "Jarvis, remember that my test locker code is four eight one five." The reply must not repeat the
  digits. Then check the turn trace and `memory.db` hold a redaction marker, not the digits (#71012).
- [ ] **4b (only if the redactor PR merged):** "Jarvis, remember my door code is Blue Harbor." It must be
  redacted (before the fix it wasn't). "Jarvis, the code is on the main branch" must **not** be
  redacted (a benign "the code is…" phrase).
- [ ] After the session, with JARVIS stopped, run `python3 -m backend.core.log_scrub --apply`. A second pass should report 0 changes.

## 5. Hands on TextEdit (#71017–#71021, #71039–#71041, #71037)

Use the scratch TextEdit document only.

- [ ] "Jarvis, in TextEdit type live test one." The text lands **in that window** (#71039 keys go to the
  window that was read), your cursor doesn't move, and the front app doesn't change.
- [ ] "Jarvis, keep live test one and add I love dogs." The text is **appended**, not replaced (app_step type modes, #71019).
- [ ] "Jarvis, in TextEdit use the Format menu to make the text bold." The menu result is verified
  on the right surface (#71040). If a sheet or dialog opens, JARVIS stops and says so rather than typing into it.
- [ ] Open a Save dialog yourself, then ask JARVIS to type. You get a refusal ("blocked by modal sheet"), and no keys go into the dialog (#71039).
- [ ] Ask for something that will fail repeatedly (e.g. "click the Publish button in TextEdit"). It
  stops after the policy's failure limit with a reason, not an endless retry (#71041 breaker).
- [ ] Watch whether the model picks `app_task` (fast lane, #71021) or `delegate`. Not yet measured; just note it.
- [ ] "Jarvis, run a command to type hello using AppleScript." Refused structurally (#71037), and nothing is typed.

## 6. Windows and the ghost display (#71043, #71036, #71038, #71046, #71056, #71031)

- [ ] "Jarvis, move TextEdit to your display." The window goes to the ghost display and JARVIS confirms it once (#71043).
- [ ] "Jarvis, give TextEdit back to me." The window returns to your display, and your screens keep their arrangement.
- [ ] "Jarvis, move TextEdit to the other display" with two user displays: either it moves, or it
  refuses and lists the display names when the name is ambiguous.
- [ ] While JARVIS works in a window, minimise it or switch Space yourself. JARVIS says the window is
  minimised or off-Space and stops, rather than acting blind (#71046 sentinel).
- [ ] After an action, it waits until the window has settled, with no fixed pause (#71056 window
  settle). Note whether steps feel faster than on 11-24.
- [ ] Ghost display leaves when JARVIS stops (#70926).

## 7. Shutdown

- [ ] `python3 unified_supervisor.py --shutdown`. It's clean within about 35 s (34 s on 11-24), and no jarvis-audiod or headless Chrome is left behind:
  `pgrep -fl 'jarvis-audiod|remote-debugging-port'` shows nothing.
- [ ] Run the scrub from block 4.

---

## What to send back afterwards

- The supervisor log name (`~/Library/Logs/JARVIS/supervisor-<date>-<time>.log`).
- For each block: pass, fail or skipped, plus one line on anything odd. The turn traces and hands.op spans from block 5 feed PR D (TraceGoalSensor) directly.

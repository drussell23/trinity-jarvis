# Item 7: who was that said to? Addressee in context (design, 2026-12-02, main 3ec32ebb98)

## The fault, at its root
"uh no jars that's okay", said in reply to JARVIS's own question, was dropped as "heard, not for JARVIS". The drop is at `backend/audio/mac_voice_loop.py:1513`:

`wake_required() and not self.engaged() and addressed_agent(text) is None`

It runs before every piece of D-4. Two things make it wrong:
1. **`engaged()` forgets a question.** It knows only "a command is running", "JARVIS is speaking" and "within 8 s of JARVIS's voice ending" (`_open_followup`, `JARVIS_VOICE_FOLLOWUP_WINDOW_S`). The loop already knows when the user is being asked something:
   - `_jarvis_asked()`: the last line ended in a question, or a task waits on the answer;
   - `ghost_task.awaiting()`: open consent or confirm-back questions, 45 s.

   It consults these only after the drop (`_only_acknowledges`).
2. **The wake match is exact text** (`agent_registry.route_by_wake_word`, `\bjarvis\b`). The decoder's own acoustic evidence of the wake phrase (`payload["bias"]` → `wake_evidence.readings`: partial wake, deficit per letter) is in hand at the drop and only logged.

## Design: one `AddresseeVerdict` before the drop (local, structure-only, no new model)
`backend/voice/addressee.py` (new) produces `DIRECTED` / `UNSURE` / `NOT`, with the evidence that decided it. In order:
1. **The dialogue says so → DIRECTED.**
   - JARVIS is waiting on an answer: `_jarvis_asked()` or `ghost_task.awaiting()`.
   - The window lasts until the question is answered or replaced, bounded by policy `addressee.question_window_s`. It does not end 8 s after the voice stops.
   - This alone fixes the reported turn, with no word matching at all.
2. **The wake was heard but mis-transcribed → UNSURE.** Either of these counts:
   - the decoder's wake reading says the wake phrase was partly heard;
   - a word in the first `addressee.lead_words` positions, or among its lattice alternatives (`recognition.parse`), is `spoken_names.alike` a configured wake name.

   Both apply **only** when that word's confidence is below the owner's learned unsure line (`second_hearing.unsure_below`, the low-tail quantile of the owner's own turns). So "put the sauce in the jars", heard clearly, stays untouched.
3. **Otherwise → NOT**, dropped exactly as today. Nothing about these turns' words is logged, as now.

**What each verdict does:**
- `DIRECTED` goes on as an addressed turn.
- `UNSURE` goes on only through the turn rule's existing `unaddressed` row (policy: `verified_owner: proceed`, every other standing drops). It acts only if the voiceprint says it's you.
- Every verdict is written structure-only (verdict, the deciding input, confidence band, standing; no words) to a small ledger. Its thresholds can then be calibrated from settled turns, never from hand-written lists.

**Also:**
- Wake names move from the code constant in `agent_registry` to policy, so there's one list that the matcher, the registry and the decoder bias all read.
- This verdict is what Item 6a will require (`DIRECTED`, plus `VERIFIED_OWNER`) before minting an `owner_voice` proof.

## Tests that change on purpose
- `test_voice_wake_word`: misspellings still don't count when heard clearly. They count as UNSURE only when unclear, and then only for the owner.
- `test_voice_sample_at_onset` / `test_every_turn_judged`: room speech is still never identified. **Only UNSURE turns are** (decision 1).

## Decisions that are yours
1. **Voiceprint for unsure turns.** Today speech without the wake word is never voiceprinted, by design. UNSURE turns would be: checked locally, nothing kept, and only when the decoder half-heard the wake word or a wake-like word was unclear. Do you agree? Without it, UNSURE can only be dropped, and the "jars" case is fixed only by the question window (step 1).
2. **Question window bound:** `addressee.question_window_s`. I propose 45 s, matching the confirm-back lifetime. It ends early when the question is answered or JARVIS says something else.
3. **Lead words:** how far into the turn a mis-heard wake can sit. I propose the first 2, matching the lattice's "wake junction".

## Found on the way
- Legacy hand-written mishearing lists ("javis", "jarvas", "jar vice"...) remain in `voice_unlock/jarvis_command_handler.py:742,806-815`, `api/jarvis_voice_api.py:2774`, `voice/jarvis_agent_voice.py:49` and `voice/jarvis_voice.py:255`. None feed the drop.
- `spoken_names` imports its phonetic encoder from that same legacy `jarvis_command_handler.py`. It should move into a neutral module when that file is next touched. Voice-unlock code is kept per your rule.

---
## As built on the operator's locks (2026-12-02, branch feat/addressee-in-context, c56-addressee)
- **Verdict:** `backend/voice/addressee.py` returns `AddresseeVerdict(directed, path, margin, prompt_age_s, why)`. Paths are `exact_wake`, `open_question` and `vocative_phonetic`. It holds no word of the turn.
- **Where it runs:** off the loop, once per turn without the name, before the drop (`mac_voice_loop._on_turn`).
- **The question window** is a continuous decay. The score is `0.5 ** (age / half_life_s)` times `min(1, reply_length / words)`, compared against `min_answer_score`.
  - `reply_length` is the backchannel's own `max_words()`.
  - The ceiling is `asr_confirm.lifetime_s`: one value, never copied.
  - The window closes when a turn is let through, or when a line that asks nothing is said. It stays open when a non-owner voice is dropped.
- **Slots:** after up to `max_leading_markers`, the next `leading_words`, plus the last `trailing_words`.
  - Markers are the policy's `discourse_markers`, plus every one-word acknowledging phrase the backchannel already reads (one list, not two).
  - Because YAML reads a bare `no` as false, the markers are quoted, and the policy check refuses a non-word.
- **The vocative guard:** a slot word right after a function word (NLTK stopwords corpus, plain text) that isn't a marker is the head of a noun phrase, so it is never the name. "in the jars" and "the jars are" stay as heard; "no jars" and "uh jars" are said to someone.
  - The NLTK perceptron tagger ships here only as an old pickle, which NLTK 3.10 refuses to load. No pickle workaround was added.
  - No spaCy model is installed, and installs aren't allowed.
- **Evidence:** two kinds, each measured past its own bar.
  - The unsure word, or an alternative within `max_alternative_delta`, sounds like the name: `spoken_names.alike` ≥ `min_wake_alike`. Measured: "jars" scores 0.80, "jar" 0.67, "chars" 0.55.
  - The decoder's partial wake reading reaches ≥ `min_partial_progress`.

  "Unsure" means below the owner's learned unsure line (`second_hearing.unsure_below`).
- **Owner only, nothing spent first:** a rescued turn awaits its speaker check before anything else runs.
  - It goes through the turn rule's existing `unaddressed` row, where only `verified_owner` proceeds.
  - Not the owner: dropped, with no words kept even in memory.
- **Teaches nothing:** `Utterance.rescued` makes `voice_gate._teach` and `_learn_on_bootstrap` refuse it. No bias-ledger sighting, no tap-shadow teaching, and no onset-verdict keeping.
- **#71091 seam:** a `vocative_phonetic` turn with margin under `confirm_below_margin` carries doubt (`hearing_confirm.doubt_of`). Its irreversible steps are then confirmed back.
- **Telemetry:** `VoiceLoop.addressee_counts` keeps counts by path, in memory only.

# D-4: Contextual Hearing. Spec for the operator

Approved 2026-11-26:
- **The audio probe:** yes, one ground-truth probe per candidate model.
- **High stakes:** confirm back whenever an ambiguous word would drive an irreversible action.

## The idea

People don't mishear less by hearing harder. They mishear less by understanding what makes sense right now. "Jarvis had a reminder for it" is nonsense, while "set a reminder for four fifteen" is a capability JARVIS has, with a plausible time.

D-4 keeps the audio on the Mac and sends the providers **doubt plus context, as text**. JARVIS's senses are the witnesses, and O+V learns from every outcome.

## Facts it rests on (checked 2026-11-26)

- **DoubleWord has no speech-recognition model:** none of the 19 models in the cached catalog is Whisper-style ASR.
- **The catalog doesn't declare input modalities**, and the modality ledger (`dw_modality_ledger.py`) knows only "chat-capable". Whether any model accepts audio can only be learned by a ground-truth probe; inferring it from model names is forbidden.
- **Only four DoubleWord models are priced** in `paid_model_prices`: DeepSeek-V4.1-Flash, GLM-5.3, Qwen3.6-35B-A3B and Qwen3.8-27B. `paid_call` refuses the rest as unpriced. The likeliest audio candidates (Gemma-4, Muse, Kimi) have no price in the catalog either.
- **Claude doesn't accept audio input.**

## The five layers

1. **Hear (local, free; already built in D-1, D-2 and D-3).** Parakeet with per-word evidence, the turn's acoustics, and D-3's gated Whisper second listen. A clear turn stops here: 0 ms, 0 tokens.

2. **Doubt.** An unsure turn becomes a **hypothesis lattice**: each word's alternatives (Parakeet top-k), the second hearing, and the confidences.

3. **The senses as witnesses** (local reads, no model):
   - **sight:** the frontmost app and window titles (Accessibility read);
   - **body:** running apps and open documents;
   - **memory:** the owner's own phrases (`recognition_ledger`, voice memory);
   - **abilities:** the live capability contracts (the verbs JARVIS can actually perform);
   - **time:** the clock and calendar.

   All of it is packed under a policy token budget and scrubbed through `voice_memory.scrub`.

4. **Reason, each provider where it's strongest**, through `voice_brain_lane.paid_call` under `live_interactive`, stopped with the turn:
   - **DoubleWord: the arbiter.** A constrained-JSON call on the realtime brain. It returns the reading, the spans it changed, the sense that decided each, and its confidence. About 600 tokens per *unsure* turn.
   - **Claude: the hedge and the judge.**
     - The existing `brain_hedge` (Haiku) takes over when DoubleWord is slow.
     - When an ambiguous span would drive an irreversible effect (a message recipient or text, a delete, a purchase; the effect declarations from af's #4 and #1's commit barrier), Claude composes a **confirm-back** ("Set a reminder for 4:15?"). The action waits for the answer.
   - **An audio-native tier, only if the probe proves one.** A DoubleWord model that accepts audio is recorded in the modality ledger and offered the turn's audio. Never assumed.

5. **Learn: O+V closes the loop.**
   - Every escalation becomes a labelled row. `implicit_correction` comes from the next turn: a rephrase means the reading was wrong.
   - An O+V sensor mines the ledger for **systematic** mishearings (the wake-word junction "jarvis set a" heard as "jarvis had a") and proposes signed goals:
     - bias-list entries for the existing `asr_context` compiler;
     - policy tuning (the low-tail quantile, the SNR floor);
     - regression tests built from real mishearings.

## Slices (each its own PR, with the usual tests, mutation and comparison)

- **D-4.1: the audio-modality probe.**
  - The modality ledger gains an audio verdict, from ground truth only.
  - A probe job through `paid_call` sends a 1-second synthetic tone, never a real voice.
  - It runs once per priced model. The unpriced candidates wait for the operator to supply their DoubleWord prices.
- **D-4.2: the hypothesis lattice and the senses' context pack** (local, no provider).
- **D-4.3: the DoubleWord arbiter, with the Claude hedge** (text). The reading reaches the brains in Tier 3 beside D-3's hearings.
- **D-4.4: Claude's confirm-back on irreversible spans**, through #1's commit barrier and #4's effects.
- **D-4.5: labels and `implicit_correction`; the O+V mishearing sensor and its goals.**

## Open (the operator's)

- **DoubleWord prices for the unpriced models** (Gemma-4, Muse-Glimmer, muse-spark, Kimi K3/K3.1, Nemotron), from DoubleWord's pricing page, so the probe can reach them.

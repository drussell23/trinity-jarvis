# Item 6: direction layer, design from what exists (2026-12-02, main 2b3fa9cc69)

This is a read-only audit (file:line evidence is in the session). Three load-bearing claims were re-checked by hand:
- the plan gate fails open;
- `voice_human` is self-asserted by `mcp_server.py:650` and `plugins/plugin_base.py:176`;
- goal discovery signs with the operator's roadmap key.

## What is true today
1. **"A person asked" is a source string anyone can write.** `spend_pools.asked_by_a_person` checks only the envelope's `source` against `[voice_human, operator_chat, cli_emergency, human_override]`. Four places build person-sourced envelopes without being a person:
   - the MCP server and plugins (`voice_human`);
   - `backlog.json` entries whose source is `chat_repl` (they become `operator_chat`);
   - `jarvis_voice_bridge` (hard-codes `stt_confidence=1.0`).
2. **The one signing key is the organism's own.** HMAC key `JARVIS_ROADMAP_READER_HMAC_SECRET`: goal discovery and `goal_dag` sign goals with it, so an operator signature proves nothing about a person. `operator_id` is an env var.
3. **The owner voiceprint never reaches O+V.** `voice_gate.Standing.VERIFIED_OWNER` / `voice_identity.Identification` gate only the kernel's `admit_command`. The spoken Coding Council door passes a separate `speaker_verified` boolean, and `jarvis_agent_voice.py:386` always passes False.
4. **A cockpit is not authenticated.** The socket is 0600 and that's all. The session id is client-declared (`attach_session.cockpit_identity`). There is no `getpeereid` / token.
5. **There is no semantic goal dedup.** Dedup is an exact `dedup_key` in a window, plus one live op per roadmap goal (`GoalReconciliationLedger`). `semantic_index` only boosts priority. `AdaptiveExemplarIndex` + `shared_embedder` could embed goals as they are.
6. **Protected zones are checked before PLAN and before commit/promote, not at intake.** Only `capability_gap` (`capability_contract.refusal`) and `sense_sensor` refuse at intake. The manifesto is prompt context only.
7. **No op waits on `/plan approve`.** The live plan gate (`plan_runner.py:379-545`) calls `request_plan` on the approval provider. The default `InlineApprovalProvider` has none, so the wrapper raises `NotImplementedError` and the op "continues to GENERATE without approval" (`plan_runner.py:574`). `PlanApprovalProviderAdapter` (the piece `/plan approve` would answer) is never constructed.

## Proposed slices (each its own PR, in this order)
- **6a. Principal on the envelope (the root).**
  - Add `IntentEnvelope.principal`: `owner_voice` / `owner_cockpit` / `organism` / `external`, with `principal_proof`.
  - Only two minting points can say "owner":
    - the kernel's voice path, holding `Standing.VERIFIED_OWNER` (it travels with the request from `admit_command`);
    - the attach bridge, after peer-credential authentication.
  - Each mints an HMAC over the envelope's canonical bytes with an **owner key the O+V process cannot read** (see decision 1).
  - `asked_by_a_person` becomes "principal is owner_* with a valid proof". The source list stays only as display.
  - MCP, plugins and backlog files become `external`, honestly.
  - The burst gate's top rank and the spend pools follow with no change of their own.
- **6b. Cockpit authentication.**
  - `getpeereid` on accept: the peer's uid must be the user.
  - The peer pid must not be the organism or one of its children (`owned_process`), so a candidate test or a tool can't attach as the owner.
  - The bridge stamps the authenticated session itself and ignores `frame["session"]` for identity.
- **6c. Intake checks for every source.** In `unified_intake_router`, before an op exists:
  - `protected_zones.zone_of` on `target_files`;
  - the manifesto's machine-checkable rules (the same declarations `refuse_before_planning` uses, so there is no second list).

  Refused with a reason that is said, following the `capability_contract.refusal` pattern.
- **6d. Semantic direction index.**
  - Embed each admitted goal's description + targets with `shared_embedder`.
  - A goal within the index's self-calibrated margin of a live or recently landed goal is merged into it (evidence appended), not run twice.
  - Margins come from `AdaptiveExemplarIndex` calibration on settled goals, never hand-written thresholds.
- **6e. `/plan approve` gates for real.**
  - Construct `PlanApprovalProviderAdapter` as the plan side of the approval provider, so `request_plan` exists.
  - The gate's infra failure stops failing open (decision 3).

## Decisions that are yours
1. **Where the owner key lives.** The two options:
   - macOS Keychain, readable only by the kernel's signed identity (the team-ID signing from #71009 already exists);
   - Secure Enclave via the voice-unlock token path.

   The O+V process must not be able to read it, or 6a proves nothing.
2. **Who counts as the owner at a cockpit.** Either:
   - any same-uid process that isn't the organism or one of its descendants; or
   - additionally, a one-time pairing code shown in the kernel's window.
3. **Plan gate failure.** When plan approval cannot be asked (no terminal, no cockpit), the choices are:
   - the op waits under the burst-gate-style bound, then is deferred; or
   - it is refused at once.

   Either way, never "continue without approval".
4. **Order against Item 7 (D-4 addressee).** 6a's voice minting needs the addressee verdict to know an utterance was meant for JARVIS. Doing 7 before 6a, or 6a voice-minting after 7, avoids minting owner proofs for speech that wasn't a command.

## Found on the way (not Item 6)
`OperationState.COMPLETED` does not exist (`ledger.py:43`), yet three sites record it. Each raises `AttributeError` when reached:
- `orchestrator.py` (`speculative_deferred`);
- `phase_runners/generate_runner.py:2054`;
- `phase_runners/generate_runner.py:2166`.

This is a small separate PR when you want it.

# Item 6a–6d: signed approval, re-planned against main (2026-12-11, main 248deee456)

Derek J. Russell · December 11th, 2026

This replaces the build plan of `reports/2026-12-02-item6-direction-layer-design.md`. That design's goals and the operator's 12-02 locks stand. Since then:
- 6e has merged: the plan gate fails closed (#71283).
- Item 7's addressee verdict has merged (#71228).
- #71288 (an approval binds to its plan's digest) is open.

A read-only re-audit of today's code found four facts that break the 12-02 plan as written (A–D below), each checked by hand. They change three of the 12-02 locks, so **five decisions are the operator's** (end of this document). Nothing here is built yet.

## What the code says today
- **Claim by claim against 12-02:**
  1. "A person asked" is still a source string. The real gate is now `owner_first.is_owner_direct` (`owner_first.py:95-111`), and it also trusts two **unsigned** evidence keys: `operator_origin` (`intent_envelope.py:188,199`) and `trace_lineage.origin_source` (`owner_first.py:127-135`). MCP and plugins still say `voice_human` (`mcp_server.py:649-657`, `plugin_base.py:175-181`). A `chat_repl` backlog entry still becomes `operator_chat` at confidence 1.0 (`backlog_sensor.py:298-340`).
  2. Goal "operator" signatures still use the organism's own HMAC secret (`operator_goal_sanction.py:82-89`). A newer Ed25519 operator key exists (`sovereign_keys.py`, off by default). Its public key is read from an env var or `.jarvis/layer4_operator.pub` (`:179-196`), and O+V can write both.
  3. The owner's voiceprint verdict still never reaches O+V. The spoken Coding Council path carries only `origin="voice"` into `backlog.json` (`coding_council/integration.py:158-205`, `chat_repl_backlog_executor.py:347-362`).
  4. The cockpit socket is 0600 and the session is client-declared (`cockpit_attach.py:719-724`, `:2273-2279`). No Python code reads peer credentials.
  5. Goal dedup is still an exact `dedup_key` in a window (`unified_intake_router.py:1758`, `:3377-3432`).
  6. Protected zones are still checked at PLAN, GENERATE and commit, not at intake. `pre_plan_violations` (`protected_zones.py:173-194`) is the reusable core.
  7. **Fixed** by #71283: `plan_runner` → `plan_gate.run`, and anything but APPROVED ends the op.
- **A. The Secure Enclave key signs for any caller.**
  - The one enclave key is `jarvis-audiod`'s voiceprint-ledger anchor (`JARVISAudio/LedgerAnchor.swift:113-133`). It is created with no access-control flags (`:117`).
  - It signs through a CLI subcommand (`jarvis-audiod anchor …`, `main.swift:221-264`) that never checks who called it. O+V runs as the same user and can call it.
  - `JARVIS_VOICEPRINT_ANCHOR_FILE` swaps in a software key from a file (`main.swift:246-247`).
  - "O+V cannot read the key" is therefore not enough. **The signer must refuse every caller but the minting authority.**
- **B. O+V can change the signer.**
  - `native_build` rebuilds `jarvis-audiod` from repo source and signs it with the team identity (`native_build.py:611-628`, `:874-884`). The Keychain trusts identifier plus team, so a rebuilt helper keeps its access (`code_signing.py:14-17`).
  - `protected_zones.yaml` covers `native/**` but not `JARVIS-Apple/**`, `code_signing.py` or `native_build.py`. Nor does it cover the verifier side: `intent_envelope.py`, `owner_first.py`, `voice_gate.py`, `cockpit_attach.py`, `plan_gate.py`, `plan_approval.py`.
- **C. The cockpit bridge runs inside O+V** (`battle_test/harness.py:6026`, `api/converged_headless.py:137`). The 12-02 design had it mint `owner_cockpit`, which would put the minting power in the process the key must be kept from.
- **D. The kernel's cockpit window cannot inherit a token.**
  - The window is opened with `open -a Terminal <script>` (`ov_cockpit.py:241-269`, `:312-317`). Its `ov` is started by Terminal.app, not by the kernel, so the locked "single-use token over an inherited FD" has no path.
  - The same `open -a Terminal` trick lets O+V start a process that is not its descendant, which defeats the `owned_process` ancestry check.
- **Smaller:**
  - `AddresseeVerdict` is a dataclass with `directed: bool` (`voice/addressee.py:58-75`), not an enum value.
  - The Python `keyring` fallback is readable by any process running the same interpreter, O+V included (`secret_manager.py:366-380`).
  - `submitted_at` is monotonic (`intent_envelope.py:277`), so it cannot be a cross-process `issued_at`.
  - WAL replay rebuilds envelopes (`unified_intake_router.py:2007`, `:3110`), so a nonce cache would refuse honest crash replays.
  - #71288's `approve()` takes only `op_id` and a free-form `reviewer`. Only rejections record the approver (`plan_gate.py:368-370`).

## The design, corrected
**One rule:** only a process O+V cannot drive or rewrite may say "the owner asked" or "the owner approved". O+V verifies and never signs.

1. **The owner authority is a small signed helper, reached through a `SignerPort`.**
   - **Key:** a new Secure Enclave key, separate from the voiceprint anchor (that key keeps its job).
   - **Caller check:** the helper refuses any caller that is not the kernel. It checks the peer's credentials on its socket: same uid, as `ControlServer.swift:297` already checks with `getpeereid`, plus two new checks, that the peer pid is the kernel's pid and that the peer's code identity is the signed kernel launcher.
   - **What it signs:** only a canonical envelope (`principal`, `nonce`, `issued_at` as wall clock, `expires_at`, `session_epoch`, `payload_sha256`), domain-separated, canonicalized with `determinism_substrate.canonical_serialize`.
   - **Verifying:** O+V asks the helper for the public key at boot and pins it in memory. It never reads a key file it could write.
   - **Software keys:** the file-key escape is refused for this key.
   - **No enclave:** the helper holds a software key in its own Keychain item, with an access list naming the helper alone and not the Python interpreter.
   - **Windows and Linux** get the same port, backed by TPM, or by Credential Manager or libsecret through their helper. The organism code never sees which one.
2. **Protected zones first.**
   - Add `JARVIS-Apple/**`, `code_signing.py`, `native_build.py` and every verifier and minting file to a new zone, so a change to any of them is a critical class: the operator always approves.
   - The release build of the helper is pinned. O+V's `native_build` may not rebuild the signer.
3. **Voice (owner_voice).** The kernel asks the helper to sign only when the turn has `Standing.VERIFIED_OWNER` and `addressee.directed is True`. The signed proof travels with the request into `backlog.json`.
4. **Cockpit (owner_cockpit).** Authentication moves out of the bridge, into the kernel and helper:
   - **Who is attaching:** an attaching `ov` proves the owner is present with **one Touch ID per attach**, through the helper's enclave key (decision 2). The alternative is a one-time pairing code shown in the kernel's window, rate-limited.
   - **What the bridge receives:** a short-lived signed session.
   - **Approvals:** each approval is signed by the helper over the plan's digest from #71288, plus the session, so "who approved" is a verified record, not a string.
5. **Envelope and gates (6a proper).**
   - `IntentEnvelope.principal` ∈ `owner_voice | owner_cockpit | organism | external`, with `principal_proof`.
   - `owner_first.is_owner_direct` becomes "an owner principal with a valid proof". `operator_origin` and `origin_source` are display only.
   - MCP, plugins and unsigned backlog entries become `external`.
   - A WAL replay keeps its original proof and is admitted by the replay lease. It is not re-checked against the nonce cache.
   - The organism's HMAC goal signatures are relabelled `organism`. They no longer count as the operator's.
6. **6c intake.**
   - The router calls `pre_plan_violations` at ingest for every source, with no second list. It fails closed when the check can't run.
   - Refusals are spoken only to owner principals. External ones are logged and shown in the cockpit.
7. **6d dedup.**
   - Exact `dedup_key` and the goal ledger stay the only merge rule until enough goals have settled (policy `min_calibration_goals`).
   - Then pairs of settled goals are labelled same or different from the ledger's merge outcomes, and `AdaptiveExemplarIndex` calibrates on those labels. It abstains until it has earned a margin.
   - A merge never changes or raises a goal's principal.

## Slices, in order (each its own PR with tests, mutants and a comparison)
| # | Slice | Depends on |
|---|---|---|
| 6a-0 | Protected zone for the signer, the build and the verifiers (`--governance-amend`) | — |
| 6a-1 | `SignerPort` + helper `owner` subcommand: enclave key, caller check, canonical envelope, public-key fetch; refuses the file key | 6a-0 |
| 6a-2 | `principal` on the envelope, verifier, nonce cache, wall-clock issued_at, WAL replay; `is_owner_direct` uses it; MCP/plugins/backlog become `external` | 6a-1 |
| 6a-3 | Voice minting in the kernel (VERIFIED_OWNER + directed) through the Coding Council path | 6a-2 |
| 6b | Cockpit: attach proof (Touch ID or pairing code), signed session, approvals signed over #71288's plan digest | 6a-2, #71288 |
| 6c | Intake protection check for every source | 6a-2 |
| 6d | Goal dedup, cold-start safe | 6a-2 |

6c and 6d are independent of 6a-3 and 6b, and can run in parallel once 6a-2 lands.

## Decisions that are the operator's
1. **A new enclave key for owner authority, separate from the voiceprint anchor** (recommended). The other option is to reuse the anchor key behind the new caller check.
2. **How the owner proves presence at a cockpit:**
   - **Touch ID once per attach (recommended).** It's the only factor O+V cannot produce, and it costs one touch per session, not per approval. This changes the 12-02 lock "no Touch ID prompt", which was about voice.
   - Or the pairing code from the 12-02 locks.
   - Or both.
3. **Who may call the signer:** only the kernel's process, by pid and code identity (recommended). The alternative also admits the cockpit window's `ov` for its Touch ID step.
4. **The new protected zone:** `JARVIS-Apple/**`, `code_signing.py`, `native_build.py`, and the verifier and minting files. Once added, any change there needs the operator.
5. **The inherited-FD bootstrap token is dropped**, because a window opened through Terminal cannot inherit one (D). It is replaced by decision 2.

## Not in Item 6
- `metered_claude.asked_by_a_person` and `spend_pools.asked_by_a_person` share a name and differ. After 6a-2, the source-list version is display only.
- `sovereign_keys`' passphrase Ed25519 key (Layer 4 roadmap authority) reads its public key from a file O+V can write. The L5 roadmap signature should move onto the same `SignerPort` when roadmaps are built.

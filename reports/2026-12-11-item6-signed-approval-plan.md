# Item 6a–6d: signed approval, re-planned against main (2026-12-11, main 248deee456)

The operator · December 11th, 2026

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

## Operator decisions and locks (2026-12-11)
**Decisions.**
1. **Two new Secure Enclave keys.** The voiceprint anchor is untouched.
   - A silent key for `owner_voice`.
   - A key whose access control requires `biometryCurrentSet` / `userPresence`, for `owner_cockpit` sessions. The enclave itself then enforces Touch ID, and voice turns never prompt.
2. **Cockpit presence proof:** Touch ID once per attach. A policy-gated pairing code is the fallback only where Touch ID hardware is unavailable: headless, SSH, or clamshell.
3. **Signer callers:** only the minting authority (see the boundary finding below).
4. **The new protected zone** covers:
   - `JARVIS-Apple/**`, `code_signing.py`, `native_build.py`;
   - the `SignerPort`, every minting and verifier file, `sovereign_keys.py`, and the authority gates.

   The release signer binary is pinned, and `native_build` may not rebuild it.
5. **The inherited-FD bootstrap token is dropped.** Decision 2 replaces it.

**Locks.**
1. **Caller identity by audit token, not pid.**
   - The helper reads `LOCAL_PEERTOKEN`, then checks Team ID, designated requirement or CDHash, hardened runtime and no `DYLD_INSERT_LIBRARIES`, through `SecCodeCopyGuestWithAttributes(kSecGuestAttributeAudit)`.
   - The helper's socket lives in a 0700 directory.
   - When O+V fetches the public key at boot, it checks the helper's identity against a fingerprint pinned in a protected file.
2. **Sender-constrained cockpit sessions.**
   - On attach, `ov attach` makes an ephemeral Ed25519 keypair in RAM. It is never written to disk and never sent to O+V.
   - One Touch ID makes the helper sign a short-lived session certificate over (`ov` public key, `session_epoch`, TTL).
   - Each approval is signed by `ov attach` over (`plan_sha256` from #71288, `op_id`, `session_epoch`, `approval_nonce`). A token copied through the bridge is useless.
   - `session_epoch` advances on display sleep and screen lock.
3. **A pairing code Sight cannot read.**
   - It is shown in a window with `sharingType = .none`, or Sight's main-display lease is paused during the challenge.
   - It is rate-limited by policy, with a lockout after 3 attempts.
4. **WAL replay is always re-verified.**
   - The signature is checked again on every replay.
   - A repeated nonce is accepted only when its (`nonce`, `payload_sha256`) matches an attested pre-crash intake record younger than `policy.auth.max_wal_replay_age_s`.
   - `issued_at` and `expires_at` are checked within `policy.auth.max_clock_skew_s`.
5. **Transitive closure.** Slice 6a-0 adds a test that walks the imports of every protected minting and verifier module. Each may import only protected modules, the standard library or third-party packages.
   - **Measured:** the existing gate files (`intent_envelope`, `owner_first`, `plan_gate`, `cockpit_attach`, `voice_gate`) each reach about 2,500 modules, counting function-level imports, because `backend/__init__.py` and `intake/__init__.py` pull in most of the backend.
   - **So the closure rule holds only for new leaf modules** (`backend/core/owner_authority/**`). The existing gates call into the leaf for every decision.
   - **A no-override ratchet covers what the closure cannot:** an open module that rebinds or patches a protected function at runtime.

## Boundary finding (read-only, 2026-12-11): the kernel is not yet a minting boundary
- **They are separate processes by default.**
  - The kernel is `unified_supervisor.py`.
  - O+V is a detached `scripts/ouroboros_battle_test.py --headless` started by `ov` (`cli/thin_client.py:488-495`).
  - The kernel's cockpit window runs only an attach client, `ov attach --reconnect` (`ov_cockpit.py:165`).
- **One environment variable merges them.** `JARVIS_GOVERNANCE_OWNER=supervisor` runs O+V's governed loop inside the kernel (`governance/lifecycle_ownership.py:66-105`, `unified_supervisor.py:78640`).
- **Lock 1 cannot tell them apart.** The kernel, O+V and `ov attach` all run the same `~/.jarvis/venv/bin/python`, which is ad-hoc, linker-signed `python.exe`: no Team ID and no hardened runtime. Its code identity is the same for all three.
- **O+V can put its own code in the kernel.** It lands changes into modules the kernel imports, and they run at the next restart. A protected zone around the minting files does not cover the hundreds of other files the kernel imports.

**What follows:**
- **`owner_cockpit` stays sound.** The enclave enforces Touch ID on the biometric key whoever asks, so the caller's identity is not what protects it.
  - The `ov attach` client, which holds the ephemeral key, is the same Python binary. Whether a same-uid process can read its memory (`task_for_pid` against an ad-hoc, non-hardened binary) must be measured before 6b. If it can, the ephemeral key moves into the helper, which then signs approvals for the session after the Touch ID.
- **`owner_voice` signed for the kernel's Python is only as strong as the kernel's code.** The open choice is below (decision 6).
- **Minting refuses to run while the supervisor owns governance.** It fails closed, and the owner switch moves from the env var into the protected policy.

**Decision 6 (decided 2026-12-11: option a): how `owner_voice` is made unforgeable.**
- **(a) Native speaker check (recommended).** The speaker check runs in `jarvis-audiod`: Memory Sovereign B2, speaker check in Core ML. The daemon then holds the voice key and mints `owner_voice` itself, from its own audio, with the addressee verdict passed in. Until B2 lands, voice can *request* owner actions, and the cockpit approves them with Touch ID.
- **(b) Interim kernel-minted voice.** Allowed now, but marked `owner_voice_unattested` and refused for every critical class.
- **(c) Kernel-minted voice as full owner proof.** This accepts the risk above.

## Second finding (read-only, 2026-12-11): the team signing identity is not a boundary either
- **The signing step.** `code_signing.ensure_signed` runs `codesign --sign <team identity> --identifier <name>` (`code_signing.py:215-240`). Nothing else stands between the organism and the team's signature.
- **Where the key is.** The team identity's private key is in the login Keychain and works for any process running as the user.
- **O+V can run as the user.** Its candidate tests and tools do, so it can build *any* helper, give it the signer's identifier, and sign it with the team identity. It does not need `native_build` to do so.
- **What the Keychain checks.** It trusts identifier + team (`code_signing.py:14-17`), so a rebuilt signer reads the signer's items.
- **Consequences:**
  - A refusal in `native_build` or `code_signing` is only a speed bump.
  - The silent `owner_voice` key, and anything `jarvis-audiod` holds today (the voiceprint anchor included), can be used by an organism-built binary.
  - The biometric `owner_cockpit` key is still sound: every use needs Touch ID, whoever holds its blob.
- **What holds instead:**
  1. **The signer has its own signing identity.** It is not the team identity used for development builds, and its private key requires the operator for every use (a Keychain item with "confirm each use", a separate locked keychain, or a hardware token).
  2. **O+V pins the signer.** It pins the signer's designated requirement and CDHash in a protected file and checks both through the audit token (Lock 1) before trusting a public key or a signature.
  3. **Keys answer only to the signer.** The signer's keys sit in Keychain items whose access names only that operator-held identity.

  Development builds keep the team identity and are never trusted for authority.

**Decision 7 (decided 2026-12-11: option a): where the signer's identity lives.**
- **(a) A Developer ID or self-signed code-signing certificate, in a keychain the operator unlocks only to sign a release (recommended).** No new hardware.
- **(b) A hardware token** (YubiKey PIV) holding the signing key.
- **(c) The login keychain with "confirm each use".** This is weaker, because a dialog the operator always clicks protects nothing.

6a-0 is re-scoped to match (operator, 2026-12-11: build it now). It is the protected zone plus three other pieces:
- the pinned-signer file (a designated requirement and CDHash, which the operator writes at release);
- the closure test for the new leaf modules;
- a no-override ratchet: no open module may rebind, `setattr`, wrap or patch an attribute of a protected authority module.

The `native_build` refusal stays, for clear errors, but it is not what the security rests on.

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

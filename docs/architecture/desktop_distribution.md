# Desktop distribution — architecture spec

**Status:** living document. It is the one spec every distribution PR (Phase 0 to Phase 4) builds against.
**Started:** 2026-11-19, from a read-only review of the repo plus the operator's four decisions.
**How it changes:**
- The *Locked decisions* section changes only by an operator decision, recorded with its date in the change log at the end.
- Everything else is updated by the PR that makes it true: measurements, scopes, and the status of each phase.

---

## 1. Goal and non-goals

**Goal.** Anyone can download JARVIS from a website and install it cleanly on macOS, then Windows, then Linux. Meanwhile development continues on the operator's Mac, and the current reliability and Part 5 milestones are not delayed.

**Non-goals for consumer builds:**
- Ouroboros + Venom (O+V), self-modification governance, and Reactor training are excluded from consumer builds (decision D2).
- The Mac App Store. Accessibility, synthetic input and screen capture outside a picker are incompatible with its sandbox. Distribution is Developer ID, outside the Store.

---

## 2. Locked decisions (operator, 2026-11-19)

| # | Decision | Consequence for the design |
|---|---|---|
| D1 | **The Mind for public users:** Bring-Your-Own-Key (BYOK), with keys only in the OS keychain through `backend/core/secret_manager.py` and never in `.env`, plus **local / self-hosted J-Prime** for power users. A hosted JARVIS Cloud Mind (accounts plus a metered proxy) comes later. | One `MindGatewayPort` (§4.3). The desktop app never knows which kind of Mind answers, so adding the hosted Mind later adds an implementation, not a redesign. `prime_endpoint.py` remains the one address resolver for J-Prime. |
| D2 | **O+V excluded** from consumer artifacts. O+V, governance and Reactor training exist only in a developer build profile (`dev` / `trinity-dev`). | Two dependency sets and two packaging allowlists (§4.2). O+V's repo-scoped `.jarvis/` state is *developer workspace* state, never user data (§4.1). |
| D3 | **macOS v1 is Apple Silicon (`arm64`) on macOS 14+ only.** | No universal2 builds. Neural Engine paths (Core ML) stay first-class. CI uses hosted arm64 macOS runners. |
| D4 | **Sparkle 2** (EdDSA-signed appcast) for macOS v1, behind a minimal `UpdaterPort`. | Windows and Linux bind Velopack or a native updater to the same port later (§4.3). |
| D5 | **Signed manifests, not bare SHA-256.** Ed25519-signed manifests are verified against a public key built into the app, for app updates and model downloads alike. Each file's hash lives inside the signed manifest. | One verifier, used by the updater and by the model store (§4.5). |
| D6 | **Runtime and shell.** The standalone Python runtime and hash-locked prebuilt wheels are embedded and signed inside each OS's native shell. On macOS the shell is the existing Swift HUD (no Tauri). Only AI models are hydrated on demand, through one verified store. | The installer carries the runtime, so a first launch works offline and behind a proxy (§4.2). |
| D7 | **"No static values" means no *host-specific* values in code:** no user names, home paths, Homebrew prefixes, Team IDs or machine names. Pinned versions and hashes inside a signed manifest are deliberate and required for reproducible builds. | The host-path guard (§6.5) forbids the first kind and never the second. |
| D8 | **Voice unlock stays out of consumer builds, and no login password is ever stored** (operator, 2026-11-19; the no-stored-password rule dates from 2026-08-07). The voice-unlock code is kept. The built-in mic is treated as one processed channel, and no Bluetooth companion apps are built to duplicate Unlock with Apple Watch. | The unlock path (`authplugin`, the unlock broker) joins O+V outside the consumer allowlist (Phase 0.2). Any OS-unlock work happens only on a developer Mac, behind the gates in §4.8, and never touches the real lock-screen rule outside a VM snapshot. |

---

## 3. Where the repo is today (measured 2026-11-18 / 19)

The blocker is not the choice of installer. **The product, the user's data and the developer's workspace are one folder.**

| Fact | Measured |
|---|---|
| Lines that reach `~/.jarvis` directly (non-test Python) | 819 |
| Lines that use a repo-relative `.jarvis` | 480, of which 383 are in O+V (`backend/core/ouroboros`) and 71 in `scripts/` |
| Environment variables that each claim to name the state folder | `JARVIS_HOME` (11 readers), `JARVIS_STATE_DIR` (15), `JARVIS_DATA_DIR` (7). `JARVIS_STATE_DIR` means four incompatible things (§6.1). |
| Files with `/Users/<name>/...` paths | 83. 75 of them are referenced from nowhere else in the repo. |
| `/opt/homebrew` literals | 112 lines in 23 files (32 in `backend/vision/yabai_space_detector.py`) |
| Team ID literal | `JARVIS-Apple/project.yml:81` and three places in `JARVIS-Apple.xcodeproj/project.pbxproj` |
| User state on the operator's Mac | `~/.jarvis` is 28 GB with 169 entries and 58 SQLite databases. It holds no migration framework; 12 sites do ad-hoc `ALTER TABLE`. |
| The Python environment | `~/.jarvis/venv` is 3.3 GB with 543 distributions (torch 328 MB), built from whichever interpreter runs `trinity bootstrap-env`. Pins have no hashes. |
| Native code | Compiled on the user's machine (`backend/core/native_build.py`: `swift build`, Xcode, CMake + pybind11, maturin). The one exception is `backend/vision/intelligence/vision_intelligence.so`, which is tracked in git. |
| Secrets | Plain text in `.env` |
| macOS-only calls | `osascript` 304 lines in 99 files, `open` 80 sites, `say` 37 sites, pyobjc imports in 64 files, inline `sys.platform` checks in 134 files. `backend/requirements.txt` pins pyobjc with no platform marker. |
| CI | 44 workflow files. None builds Swift, Rust or an app, and none signs. **No job has started since at least 2026-11-17**: GitHub reports that "recent account payments have failed or your spending limit needs to be increased" (§8). |
| Existing pieces to build on | `host_platform.log_dir()`, `scripts/voice/setup_audio_models.py` (pinned manifest, size + sha256, `.part` then rename, lock file), `secret_manager` (keyring backend), `trinity_release.py` (codesign, notarytool, stapler), `trinity_installer.py`, `daemon_handover.py`, `owned_process.BackgroundBuild`, the pre-flight "7 of 7" readiness verdict, `ActuatorBackend.platforms` / `available_here()`, `create_space_detector()`, `capability_federation` |

---

## 4. Target architecture

### 4.1 One resolver for every folder (`StateDirs`) — built in 0.1a

Every folder JARVIS writes to is named by one module, `backend/core/state_dirs.py`, a frozen and validated `StateDirs`. It is built on `host_platform.os_dirs()`, the one place each OS's conventions are written down; `host_platform.log_dir()` is its `logs`. The partial resolvers that existed now ask it: `split_brain_guard.canonical_lock_dir` and `supervisor_singleton._resolve_writable_lock_dir`.

**The six folders:**

| Folder | What belongs there | Its own variable |
|---|---|---|
| `config_dir` | settings and the layout record | `JARVIS_CONFIG_DIR` |
| `data_dir` | the user's own state: voice memory, voiceprint, learning | `JARVIS_DATA_DIR` |
| `cache_dir` | anything that can be made again | `JARVIS_CACHE_DIR` |
| `models_dir` | downloaded models | `JARVIS_MODELS_DIR` |
| `log_dir` | exactly `host_platform.log_dir()` | `JARVIS_LOG_DIR` |
| `runtime_dir` | locks, sockets, PID records; `runtime_dir/locks` is the lock folder | `JARVIS_RUNTIME_DIR` (`JARVIS_LOCK_DIR` still names the lock folder itself) |

**Layouts:**

| Layout | When | Shape |
|---|---|---|
| `explicit` | `JARVIS_HOME` names a single-folder root R. Never pinned. | config `R/config`, data `R`, cache `R/cache`, models `R/models`, runtime `R` |
| `adopted` | An existing `~/.jarvis` that holds real JARVIS state. Used **in place**: nothing moved or copied. Pinned. | the same shape as `explicit`, at `~/.jarvis`, which keeps every path the operator's Mac uses today |
| `standard` | A fresh machine. Pinned. | this OS's conventions (table below) |

| Folder | macOS | Windows | Linux |
|---|---|---|---|
| config | `~/Library/Application Support/JARVIS/config` | `%APPDATA%\JARVIS` | `$XDG_CONFIG_HOME/jarvis` |
| data | `~/Library/Application Support/JARVIS/data` | `%LOCALAPPDATA%\JARVIS\data` | `$XDG_DATA_HOME/jarvis` |
| models | `~/Library/Application Support/JARVIS/models` | `%LOCALAPPDATA%\JARVIS\models` | `$XDG_DATA_HOME/jarvis/models` |
| cache | `~/Library/Caches/JARVIS` | `%LOCALAPPDATA%\JARVIS\cache` | `$XDG_CACHE_HOME/jarvis` |
| logs | `~/Library/Logs/JARVIS` | `%LOCALAPPDATA%\JARVIS\logs` | `$XDG_STATE_HOME/jarvis/logs` |
| runtime | a per-user folder under `$TMPDIR` | `%LOCALAPPDATA%\JARVIS\run` | `$XDG_RUNTIME_DIR/jarvis`, else per-user temp |

A relative XDG value is invalid by the XDG specification and is ignored.

**One root per machine, across reboots.**
- **The first decision is pinned** in a layout record, `<os config>/layout.json` (or `JARVIS_LAYOUT_FILE`), and every later process follows it. Without the pin a fresh machine would split: it starts `standard`, code not yet moved writes `~/.jarvis/voice_memory`, and the next process adopts `~/.jarvis`.
- **Adoption needs evidence:** at least one adoption marker. A file marker counts as a non-empty regular file: the voice memory, the voiceprint ledger, the learning database (both places it has lived), the hermetic venv, the audio models' lock, the experience database and the test-execution ledger. A folder marker counts when it holds a non-empty regular file anywhere beneath it: O+V's `ouroboros/` and `commit_authority/`, the only state on a host that runs O+V alone (the WSL soak host). The search is bounded (`JARVIS_ADOPTION_SCAN_LIMIT`) and follows no symlinks. A folder that merely exists, or holds only empty folders and files, is not state; legacy code creates `~/.jarvis` on import.
- **A pinned root that vanished** is recreated where it was pinned, and that is said. State appearing in `~/.jarvis` on a machine pinned `standard` is reported once, never adopted.
- **A corrupt record** is set aside (`layout.json.corrupt-<time>`), never overwritten. An unreadable one is left alone, and the layout is decided for that process only.
- **First-boot processes racing** each create the record with `os.link` (create-if-absent); the losers read the winner's record.

**Safety.**
- Folders `StateDirs` creates are owner-only (0700), every component it makes. Existing folders are never re-moded.
- Each folder is resolved through its symlinks once. One that is a symlink loop, owned by another user, or not writable falls back to a per-user temporary folder for that process. Its role is listed in `fallbacks`, and the fall-back is said.
- Resolving creates no folder. Only `ensure(role, *parts)` does, and it refuses absolute, empty or `..` parts.

**Reported:** `StateDirs.describe()` appears in the kernel's IPC `status` as `state_dirs`.

**One meaning per variable:**
- `JARVIS_HOME`: the root of a single-folder layout.
- One variable per folder, as in the table above.
- `JARVIS_LAYOUT_FILE`: where the layout record lives.
- `JARVIS_OV_STATE_DIR`: O+V's own checkout state (developer profile; `ov_state_dir.py`, default `.jarvis` beside the checkout).
- `JARVIS_STATE_DIR` is **retired**. It meant six folders across 19 files: O+V's `.jarvis`, `~/.jarvis`, `~/.jarvis/state`, `~/.jarvis/hub_state`, `~/.jarvis/coordination` and `/tmp/jarvis`. Set, it is reported and never followed.
- O+V no longer writes any user variable into the environment. When the data folder had to fall back, only O+V's own folder variables (unset ones) follow it.

### 4.2 Packaging

```
Developer ID–signed app bundle (Swift HUD shell)
├── Contents/MacOS/…                    the HUD and jarvis-audiod (built and signed in CI)
├── Contents/Resources/runtime/         standalone CPython 3.11 (arm64), signed
├── Contents/Resources/site-packages/   consumer wheel set: hash-locked, every Mach-O signed
├── Contents/Resources/jarvis/          consumer code only (deny-by-default allowlist)
└── Contents/Resources/manifest.sig     Ed25519-signed manifest of every file above
```

- **The shell starts Python as its child**, through the existing `owned_process` / `tethered_run` lifecycle, so macOS attributes the Microphone, Accessibility and Screen Recording permissions to the signed bundle (§4.6).
- **Two dependency sets**, both hash-locked: `consumer` and `dev`. `dev` = consumer + O+V + governance + training + test tooling. Every macOS-only package carries `sys_platform == "darwin"`. Locks are generated (`uv lock` or `pip-compile --generate-hashes`), never hand-edited.
- **Deny-by-default allowlist.** A file is packaged only if a rule in the allowlist names it. Stray repo-root scripts, logs, résumés, certificate files, a tracked runtime file (`jarvis/trinity/shutdown_forensics.json`) and the like can never be packaged, because nothing names them.
- **Models are hydrated, not bundled.** They go through one model store (§4.5) into the `cache` role.
- **torch leaves the consumer runtime** once SpeechBrain ECAPA runs as ONNX on the onnxruntime already shipped, gated by an automated parity test: cosine similarity > 0.999 between the PyTorch and ONNX embeddings on the owner's samples and the synthetic impostor set.

### 4.3 Ports

The brain never imports pyobjc, pywin32 or AT-SPI. It talks to **ports**: small protocols over neutral data, each with per-OS **providers** chosen by evidence. The selection pattern is the one that already exists: `ActuatorBackend.platforms` / `available_here()`, `create_space_detector()`, and `capability_federation`.

**The seam is the out-of-process worker plus a wire protocol.** The repo already uses it three times: `jarvis-audiod/1` (a framed, HMAC-authenticated socket; `docs/architecture/MAC_AUDIO_DAEMON_PROTOCOL.md`), the CGEvent worker (JSON over stdin/stdout), and the Windows desktop agent (loopback HTTP with a token). Each OS supplies workers that speak the same protocols.

| Port | Neutral contract | macOS v1 provider | Later |
|---|---|---|---|
| `MindGatewayPort` (D1) | `answer(messages, tools, stream) -> stream of events`; reports its lane and cost class | BYOK (keychain) · local / self-hosted J-Prime via `prime_endpoint` | Hosted JARVIS Cloud Mind |
| `UpdaterPort` (D4) | `check() / download() / stage() / apply_on_next_launch() / rollback()`, verified by D5 | Sparkle 2 | Velopack or a native updater |
| `AudioPort` | `jarvis-audiod/1` | jarvis-audiod (Swift) | Rust core + per-OS device/AEC shims (§4.4) |
| `HandsPort` | `view / act / menu / place / type / key` (neutral names; today's `ax_*` names and the hard-coded `"cmd"` modifier are leaks) | `cgevent_worker` (AX) | UI Automation · AT-SPI |
| `DesktopWatchPort` | `DesktopState` / `DesktopEvent` (`bundle` becomes a neutral `app_id`) | `desktop_watcher` (NSWorkspace / AXObserver) | WinEvent hooks · AT-SPI events |
| `CapturePort` | frames plus metadata | ScreenCaptureKit (`fast_capture_stream`) | Windows.Graphics.Capture · xdg-desktop-portal / PipeWire |
| `WorkspacePort` | an out-of-sight surface to work on. **Optional**: may be absent | BetterDisplay virtual display (only if the user has it) | Virtual desktop (Windows) · Xvfb or nested compositor (Linux) |
| `LaunchPort` | open app / URL / path, close, place | `desktop_open` / `desktop_close` (already OS-branching) | the same modules' existing Windows and `xdg` branches |
| `SecretsPort` | `get / set / delete(name)` | `secret_manager` keyring backend (Keychain) | Credential Manager · libsecret, via the same backend |
| `PathsPort` | §4.1 `StateDirs` | — | — |
| `VoicePort` (TTS) | `speak(text) -> marks` | the Daniel voice is Mac-only (licence-bound) | SAPI / WinRT · Piper |

**DRY lever: one conformance suite per protocol,** run in CI against every OS's provider. A provider is done when its suite passes, not when its code is written.

### 4.4 Audio across OSes

- **macOS v1 keeps the Swift daemon.** It works and it is measured.
- **Later, the shared logic moves to portable C++20 in `native/`**, when Windows needs it. Operator decision 2026-12-06: new portable native code is C/C++, not Rust, under the guardrails in `native/README.md`, which the pre-push gate enforces. What moves:
  - the protocol server (framing, HMAC, sequence numbers)
  - `TurnTiming`, `ContextBias`, the echo-level statistics and the ledger, which are pure logic today in Swift
  - model inference through onnxruntime's C/C++ API with a per-OS execution provider (Core ML, DirectML, CPU). Silero, Parakeet and Smart Turn already have ONNX releases.
- **Rings, fades and levels stay in the existing Rust crates** (`jarvis_dsp_core`). The 8 crates are kept as they are; nothing is rewritten.
- **Thin per-OS shims** keep what cannot be shared: device I/O and echo cancellation (VPIO; communications-mode processing on Windows; PipeWire's echo-cancel module), plus TTS.
- **Measure early:** Parakeet's speed on CPU through ONNX versus Core ML on the Neural Engine.

### 4.5 Trust and verification

- **One verifier**, `verify(manifest, signature, embedded_public_key) -> trusted file hashes`, used by the updater (§4.3), the model store, and the app's own self-check at boot.
- **The model store** is `scripts/voice/setup_audio_models.py` generalized. It already has a pinned manifest, size + sha256 checks, `.part` then rename, and a lock file; it gains signature verification.
  - The 15 `from_pretrained` / `snapshot_download` / `hf_hub_download` calls that bypass it today go through it.
  - It honours `HF_HUB_OFFLINE` / `TRANSFORMERS_OFFLINE` only once every model it serves is present and verified.
- **Signing per OS:**
  - **macOS:** Developer ID Application (plus Installer for a `.pkg`), hardened runtime, every Mach-O signed (every `.so` in the wheels included), notarized with an App Store Connect API key. `trinity_release.py` already does codesign, notarytool and stapler; CI runs it.
    - **Native helpers are built from source in CI, never shipped as committed binaries.** The tree holds unsigned Mach-O files today (the AirPlay helper, `backend/display/native/AirPlayBridge` and `AirPlayRoutePickerHelper`, rebuilt from source in #70963). Phase 0.2/1 CI compiles each from its source with its own build script (`backend/display/native/build.sh`, fixed in #70963), signs it with the rest, and the committed copies are dropped from the bundle.
  - **Windows:** Azure Trusted Signing, with eligibility to be confirmed. SmartScreen reputation accrues per publisher.
  - **Linux:** a GPG-signed `.deb` repository plus an AppImage with the signed manifest.

### 4.6 First-run onboarding

A state machine driven by evidence, following the operator's readiness rule: no fixed sleeps, and each step is re-probed.

1. **Permissions.** Each is probed for real, not assumed. The probes run in the process macOS attributes them to: the bundled Python as a child of the signed shell (§4.2). **This is the #1 macOS risk; test it first in Phase 1.**
   - **Microphone:** requested in the app.
   - **Accessibility:** can only open System Settings, then detect the grant.
   - **Screen Recording:** may be asked again by newer macOS versions, so the onboarding notices when it is revoked.
2. **The Mind (D1):** bring your own key (stored through `SecretsPort`) or local / self-hosted J-Prime (an address through `prime_endpoint`). Each choice is validated by a real answer, the same probe as the pre-flight "Answering" check.
3. **Models:** hydrated through the store, resumable, with progress shown, and skippable for features not used yet.
4. **Done** means the pre-flight checklist passes ("7 of 7"), not that the wizard reached its last page.

### 4.7 Lifecycle, updates and recovery

- **Versioned installs.** Install into `versions/<v>/` and switch a `current` pointer. Never overwrite in place: macOS caches code signatures, and Windows locks running files.
- **Running daemons** move over through the existing `daemon_handover` steps (ask, accept, drain, terminate) and the `BackgroundBuild` rule of moving between conversations (`voice_session_active()`).
- **Database migrations** go through one runner (Phase 0.3) over the 58 databases:
  - `PRAGMA user_version` per database, forward-only.
  - A verified backup before migrating, and migrations run at boot before anything opens the database.
  - Expand-then-contract changes, so version N-1 can still read the data.
- **Rollback.** A new version that does not reach the readiness verdict within N boots relaunches the previous version, which restores the backups taken at migration.
- **Networks:**
  - Honour the OS proxy settings and `HTTPS_PROXY` / `NO_PROXY`, and use the OS trust store, which covers corporate CAs.
  - Downloads are resumable range requests with the `.part`-then-verify pattern, delta packages, and download in the background while JARVIS runs.
- **Offline.** The app boots with no network. Every feature that needs one says so; none waits for it.
- **Shutdown and death** are already handled: `shutdown_deadline` (#70927), `last_act` and `tethered_run` (#70923, #70926). An update must never leave a process or a display behind.

### 4.8 The locked screen: what JARVIS may do while the Mac is locked

**Measured 2026-11-19, 12:53** (macOS 26.6.2, EarPods mic, the real `jarvis-audiod` through JARVIS's own supervisor and link; probe recording `locked_capture_20261119_125334.jsonl` in the log folder):

| Phase | Length | Heartbeats | Longest daemon silence | Capture gaps | Sentences heard | Turn levels |
|---|---|---|---|---|---|---|
| unlocked, before | 13 s | 13 | 1.0 s | 0 | 0 of 1 onset (room noise) | −50.7 dBFS |
| **locked** | 14 s | 14 | 1.0 s | 0 | **2 of 2** | −33.8, −39.4 dBFS |
| unlocked, after | 24 s | 23 | 1.0 s | 0 | 3 of 4 onsets | median −41.8 dBFS |

- **The daemon keeps hearing while the screen is locked.** The heartbeat ran unbroken, nothing was lost, and locked speech was transcribed at the same levels as unlocked speech. On the capture side, a locked-screen assistant mode is viable.
- **Not measured yet:** display sleep (the run went from locked straight to unlocked), locks lasting minutes, the screensaver, the MacBook mic and AirPods. System sleep is expected to stop capture.
- **Found: the wake word is misheard on the EarPods**, locked and unlocked alike: "darmis", "jar is", "jars", "charming" for "JARVIS". It is a recognition problem, not a lock effect, but a mode triggered by the wake word depends on it.

**Locked-Screen Safe Assistant Mode** (proposed, not built):
- macOS stays locked throughout. JARVIS never touches the login surface.
- Gated by `VoiceIdentityPort` at the read level, and only on a device the readiness report (`enroll_voiceprint adversarial status`) shows READY for reads.
- Only read-only questions and queueing a task. A queued task runs only after a person unlocks the Mac.
- An answer spoken aloud is heard by anyone in the room. Until identity is READY, the mode answers nothing personal.
- **Before it is built:**
  - the display-sleep and long-lock measurements above;
  - the wake word recognised reliably on each mic.

**OS unlock by voice** (personal developer Mac only, D8):
- Not pursued.
- The lock-screen probes stay deferred: `probe_mechanism_lifecycle.sh` first, then any `system.login.screensaver` change only inside an Apple Silicon macOS VM snapshot, never on the operator's daily Mac.
- A passwordless route (CryptoTokenKit, a Secure Enclave–backed token) is evaluated only if:
  1. the measurements above hold; and
  2. the readiness report shows READY for actions on the device (false accepts at most 0.2% by the 95% upper bound, against people and physical replays; the owner refused at most 5%).
- **Remaining limit:** macOS evaluates the unlock right only after user input (a key, a click, Touch ID). So even then, the most a supported route gives is "say it, then press a key".

---

## 5. Phases

Each phase lists its exit criteria. A phase is done when its criteria are measured, not when its code is written.

| Phase | Scope | Exit criteria |
|---|---|---|
| **0: Separation and hygiene** (now, in small PRs beside reliability work) | 0.1 `StateDirs` and no host paths. 0.2 Packaging allowlist and consumer / dev dependency split, platform markers, ECAPA → ONNX plan with parity test. 0.3 Signed model store and SQLite migration runner. | The host-path guard is at zero. Hash-locked consumer and dev sets resolve on a clean machine. Every model load goes through the store. Every database is under the runner. |
| **1: macOS v1** (arm64, macOS 14+) | Signed and notarized bundle (§4.2), onboarding (§4.6), Sparkle behind `UpdaterPort`, versioned installs with rollback, `MindGatewayPort` with BYOK and local J-Prime. yabai and BetterDisplay optional. | A clean Mac (a new user account) goes from download to "7 of 7" with no terminal. An update and a forced rollback each succeed. A first launch offline works. |
| **2: Ports, Mac as the only provider** | The ports of §4.3, with their conformance suites, introduced while the Mac's existing behaviour checks the refactor. Inline `sys.platform` checks routed through ports; dead ones deleted per the dead-fallback policy. | The brain imports no OS framework. Every port's suite passes on macOS. |
| **3: Windows (native, not WSL)** | Remove the POSIX-only pieces (`fcntl` in 11 files, Unix sockets in 7, SIGHUP in 9). Rust audio core with WASAPI and echo cancellation; UI Automation hands; Windows.Graphics.Capture; a virtual-desktop workspace; signing. | Every port's suite passes on Windows x64 (ARM64 as runners allow). |
| **4: Linux** | X11 first, then Wayland through portals; AT-SPI; PipeWire; AppImage and `.deb`. | Every port's suite passes on x86_64 and arm64. |

---

## 6. Phase 0.1 scope: `StateDirs` and no host paths

Small, independent PRs. Each runs alongside the reliability queue, is checked against main the usual way, and changes no behaviour on the operator's Mac, where `~/.jarvis` is adopted as is.

### 6.1 PR 0.1a: the resolver, one meaning per variable, and the guard (built; see §4.1)

- **The resolver.** `backend/core/state_dirs.py` with the folders of §4.1: `get()` returns this process's `StateDirs`, `describe()` returns each folder and why, and `ensure(role, *parts)` makes one safely.
  - It absorbs `supervisor_singleton._resolve_writable_lock_dir` and `split_brain_guard.canonical_lock_dir`, which become callers.
- **One meaning per variable:**

  | Variable | Readers | Meaning decided |
  |---|---|---|
  | `JARVIS_HOME` | 11 | the `data` root (as today) |
  | `JARVIS_DATA_DIR` | 7 | an alias of the `data` root, accepted. If it disagrees with `JARVIS_HOME`, that is said once and `JARVIS_HOME` wins. |
  | `JARVIS_LOCK_DIR` | 6 | the `runtime` role's locks |
  | `JARVIS_STATE_DIR` | 19 files, six meanings | **retired**: O+V's checkout state is `JARVIS_OV_STATE_DIR`; every other reader asks `StateDirs` for the folder it used before (each keeps its current path on the operator's Mac) |

  - `JARVIS_STATE_DIR` today means four things: O+V's repo `.jarvis` (artifact janitor, circuit breaker, DW predictor, ledger wipe), `~/.jarvis` (the proxy modules), `~/.jarvis/state` (`startup_lock`, `trinity_integrator`) and `/tmp/jarvis` (`startup_config`). The non-O+V readers move to `StateDirs` roles.
  - `governed_loop_service` stops writing a process-wide `JARVIS_STATE_DIR` for its fallback and asks `StateDirs` instead.
- **Reported:** each root in the kernel's IPC `status`.
- **The guard** (§6.5) lands in this PR, with a baseline seeded at 1,241 sites in 579 files.

### 6.2 PR 0.1b and on: move the `~/.jarvis` sites

- **Package by package**, largest first: `backend/core` (50 files), then `backend/intelligence`, `backend/voice_unlock`, `backend/voice` and the rest. Each PR moves one package's sites to `StateDirs` roles, and the guard's baseline shrinks with it.
- **Boot-path modules first** within each package.
- **Paths do not change on the Mac** (`~/.jarvis` is adopted), so each PR is a pure refactor. The proof is the usual comparison against main plus a check that the same files are written to the same places.

### 6.3 PR 0.1c: personal paths, Homebrew and the Team ID

- **`/Users/<name>/...`** (83 files):
  - The 75 files referenced nowhere else go on a **deletion list for the operator's approval**.
  - **Exception:** voice-unlock files are never deleted (standing operator rule). Their paths are fixed instead.
  - The 8 referenced files are fixed.
- **`/opt/homebrew`** (23 files): binaries are found with `shutil.which` plus the existing per-tool environment overrides, never a literal prefix. Most lines are in `yabai_space_detector.py`.
- **Done (2026-11-20, PRs #70960–#70963 and this one):** `user_home` is 0. Generated live-fire journals left the tree (they go to the StateDirs log folder). The voice-unlock LaunchAgent is a template `install.sh` fills in; the root LaunchDaemon no longer sets `JARVIS_HOME`. `tests/security/test_no_password_replay.py` fences every file that stores, fetches or types the login password (parked voice unlock and one-off scripts) and every scanner exemption that covers one; the fence only shrinks.
- **The Team ID** becomes `DEVELOPMENT_TEAM = $(JARVIS_DEVELOPMENT_TEAM)`, set from a local, untracked xcconfig or a CI secret. Ad-hoc signing stays the default when it is unset, as today for the HUD (`JARVIS_HUD_CODE_SIGN_IDENTITY="-"`).

### 6.4 PR 0.1d: repo-relative state outside O+V

- `scripts/` (71 lines), `backend/core/resilience` (5), `backend/core/topology`, `backend/api/observability_gateway.py` and the other non-O+V writers of a repo-relative `.jarvis` move to `StateDirs` roles.
- O+V's 383 lines stay. That state is the `workspace` role, belongs to the developer profile, and is excluded from consumer builds (D2).

### 6.5 The host-path guard

- **A static test** (`tests/test_host_paths.py`, instrument `tests/host_paths.py`) scans tracked files for:
  - home-anchored `.jarvis` literals
  - `/Users/<name>` and `/home/<name>` paths
  - `/opt/homebrew` and `/usr/local` literals in code
  - Team ID literals
  - the repo-root personal-artifact patterns the packaging allowlist excludes
- **It is a ratchet.** A committed baseline (`tests/host_paths_baseline.json`) lists today's count per file and kind. The test fails if any file exceeds its baseline or a new file or kind appears. It also fails if a file's count drops below its baseline, so every fix lowers the baseline in the same PR (`python -m tests.host_paths --tighten`, which can only lower). Nothing raises it.
- **Python is read as code** (`ast`): `Path.home() / ".jarvis"`, `os.path.join(<home>, ".jarvis")`, `<home>.joinpath(".jarvis")` and `f"{Path.home()}/.jarvis"` are all counted, and docstrings and comments never are. Other files are read as text.
- **The one exemption** is `backend/core/state_dirs.py`, the module whose job is to name the legacy root.
- **Tests and docs are out of scope;** fixtures may name paths.
- **Where it runs:** in the local pytest run and the comparison runs. In CI once Actions runs again (§8).

### 6.6 Safety

- No data moves in Phase 0.1. `~/.jarvis` (28 GB on the operator's Mac) is adopted.
- No file is deleted without the operator's approval of the list.
- JARVIS is stopped before the checkout is edited, and tests run from a scratch worktree (standing rules).

---

## 7. Risks and open questions

| Risk | Why it matters | How it is retired |
|---|---|---|
| macOS permissions attach to the "responsible" process | If the bundled Python is not attributed to the signed shell, every user sees prompts for a nameless binary, or nothing works | A Phase 1 spike, before any other Phase 1 work |
| BetterDisplay is a third-party commercial app; the API under it (CGVirtualDisplay) is private | It cannot be bundled, and a private API can break with any macOS update | `WorkspacePort` is optional; ghost mode only when the user has a provider |
| Some yabai features need System Integrity Protection partly disabled | That cannot be asked of the public | Window placement through Accessibility when yabai is absent (the path `desktop_open.place_window` already falls back to) |
| The Daniel voice is licence-bound to the Mac | It cannot be the voice on other OSes | `VoicePort` per OS; the personality's voice is a per-OS choice |
| Parakeet on CPU through ONNX | Windows and Linux lose the Neural Engine | Measured before Phase 3 commits to it |
| Model licences (FluidAudio, Parakeet, Silero, Smart Turn) | Redistribution terms differ | Checked and recorded per model in the store's manifest before Phase 1 |
| Azure Trusted Signing eligibility; Velopack's macOS support | Both affect Phase 3 tooling | Confirmed when Phase 3 starts; D4 already keeps macOS independent of either |

---

## 8. Prerequisite: GitHub Actions

As of 2026-11-19 no workflow job starts. Every job fails with zero steps and the annotation: *"The job was not started because recent account payments have failed or your spending limit needs to be increased."* The repo is private, so all its minutes are billed.

**Before CI can run the release matrix, the operator must:**
1. Settle the failed payment and set a spending limit above zero (GitHub → Settings → Billing and plans). This is an account action; nothing in the repo can fix it.
2. Budget for macOS runner minutes, which are billed at a multiple of Linux minutes.
3. Move the signing credentials into GitHub **environments** with required reviewers, never plain repository secrets: the Developer ID certificate, the App Store Connect API key, the Sparkle EdDSA private key and the manifest Ed25519 private key.
4. Prune the 44 workflows: several run on every push and will spend minutes once billing works (for example, scheduled database sync to GCP whose billing is also disabled).

Until then the guard and the comparison runs run locally, as they do today.

---

## Change log

- **2026-11-19:** created from the read-only review. Decisions D1 to D4 by the operator, D5 to D7 agreed in review. Phase 0.1 scoped (§6).
- **2026-11-19, PR 0.1b (O+V):** O+V's own state counts as adoption evidence (§4.1), so a host that runs only O+V keeps its `~/.jarvis`.
- **2026-11-19, PR 0.1a:** §4.1 rewritten to what was built: six folders, three layouts, the layout pin, evidence-based adoption, `JARVIS_OV_STATE_DIR`, `JARVIS_STATE_DIR` retired. §6.1 and §6.5 updated (the guard, its baseline and its one exemption).
- **2026-11-19, locked screen:** D8 recorded (operator). §4.8 added from the first locked-capture measurement: the daemon hears while locked; display sleep not yet measured; the wake word is misheard on the EarPods.
- **2026-11-20, PR 0.1c done:** §6.3 records the close; §4.5 says native helpers are built and signed in CI rather than shipped as committed binaries.

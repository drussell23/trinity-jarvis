# JARVIS vs OpenAI Skydive

**Written**: 2026-12-14, the day OpenAI announced Skydive.
**Source for Skydive**: CNBC, "OpenAI rolls out Skydive, lets users control computer by talking to it" (Ashley Capoot, 2026-12-14),
<https://www.cnbc.com/2026/12/14/openai-rolls-out-skydive-lets-users-control-computer-by-talking-to-it.html>.
Every statement about Skydive below comes from that article. Where the article says nothing, this document says "not stated" rather than guessing.
**Author**: JARVIS Contributors.

---

## 1. What OpenAI shipped

Skydive is a new interface in the ChatGPT desktop app for Apple computers that lets a person control the computer by talking to it.

- It **sees what is on the screen** and **clicks, types and navigates** across apps.
- The person can give feedback and change course **in real time** while it works.
- OpenAI says it is **more than 10 times faster** than its earlier computer-use capability.
- Demos: drawing and typing on screen, playing the web game 2048, drafting an email, making a graphic on another website; two disability advocates edited a video with it.
- **Who gets it**: Business Premium users and Pro subscribers, outside the EEA, the UK and Switzerland. Price: not stated.
- **Where it runs, what happens to screen data, limitations**: not stated in the article.

In one line: a fast, polished, cloud-backed voice-and-screen agent, sold as a feature of a subscription.

---

## 2. Where JARVIS and Skydive overlap

The overlap is real, and it validates the direction JARVIS took from its first month (screen vision in August 2025, voice in September 2025; see `JARVIS_vs_INDUSTRY_TIMELINE.md`).

| Capability | Skydive | JARVIS |
|---|---|---|
| Talk to the computer | Yes | Yes: a native Swift audio daemon (`jarvis-audiod`) handles microphone, voice activity, speech-to-text, turn detection and playback |
| See the screen | Yes | Yes: native ScreenCaptureKit capture into a shared-memory ring (`backend/vision/`), with a 60 fps goal and a benchmark harness (`scripts/benchmarks/sight/`) |
| Act on apps (click, type, navigate) | Yes | Yes: the ghost hands (`backend/ghost_hands/`) |
| Correct it while it works | Yes | Yes: barge-in on voice; the operator can interrupt a turn |
| macOS first | Yes (Mac app) | Yes (macOS v1, Apple silicon) |

---

## 3. Where JARVIS is different

### 3.1 It improves itself: Ouroboros + Venom (O+V)

Skydive is an agent that **uses** the computer. JARVIS also contains an engineer that **improves JARVIS**.

- **O+V** is a governed self-development engine: signed goals, an 11-phase pipeline (classify, route, plan, generate, validate, gate, apply, verify), isolated git worktrees, tests that must pass, and a promotion gate before anything reaches `main`.
- It has landed autonomous commits (91 between 2026-09-06 and 2026-10-10, mostly new tests), every one traceable in git by its co-author trailer.
- Safety rails are code, not promises: risk tiers with a human for anything orange, a zero-push air gap (`remote_push_guard.py`), sealed test containment, and a promotion gate that refuses cosmetic or unproven changes.
- **The Trinity learning loop**: O+V's attempts become training rows, Reactor trains a LoRA adapter, and J-Prime serves it after a head-to-head comparison against the current model.

Nothing in the Skydive announcement describes a system that rewrites, tests and promotes its own code.

### 3.2 O+V is wired into the five senses

JARVIS has five declared senses, each writing a ledger that one shared sense engine reads (`intake/sensors/sense_sensor.py`, declared once in `brain_selection_policy.yaml` under `senses.declared`):

| Sense | What it watches | What O+V can do with it |
|---|---|---|
| **Hearing** | mishearings and their outcomes | find systematic mishearings; propose tests |
| **Body** | the turn trace and loop stalls | find slow or failed stages; propose fixes to the file that opened the stage |
| **Sight** | the screen observation ledger (structure only) | find recurring screen-gate refusals |
| **Promise** | settled replies | find replies that promised work the turn did not do |
| **Hands** | every hands operation | find failed, unverified, undone or slow actions; propose fixes |

O+V runs **beside a live JARVIS** as a sibling process with a memory grant at background priority, yields to the owner when the owner talks, and never edits a running kernel: a fix is **held** and applied at the next restart, with a witness that reverts it if the new kernel fails to settle (`ov_sibling.py`, `main_promoter.py`, `restart_landings.py`).

So the loop is: JARVIS senses its own failures while working, then O+V proposes, tests and lands the repair. Skydive, as announced, is one agent with no described way to learn from its own mistakes in the field.

### 3.3 Local-first, and it belongs to its owner

| | Skydive | JARVIS |
|---|---|---|
| Where the model runs | Not stated (ChatGPT app, OpenAI models) | J-Prime: a local llama.cpp server on the owner's own GPU (RTX 5090), $0 per request; cloud lanes (DoubleWord, Claude) only when switched on |
| Cost | A paid subscription tier | Hardware the owner already has; paid lanes off by one switch (`JARVIS_PAID_LANES_ENABLED`) |
| Who controls it | OpenAI | The owner: the code, the models, the policy files |

### 3.4 Privacy is enforced in code

The Skydive article says nothing about what happens to screen data. In JARVIS, privacy rules are code and policy that fail closed:

- **Capture scope**: screen capture uses an allow list of apps (`backend/vision/capture_scope.py`), and notification banners are excluded by default.
- **A frame quarantine**: frames captured while the filter is changing are held back.
- **Test-window-only cloud egress** for the sight benchmark: a cloud model never sees the full display by default.
- **An egress redactor** strips secrets before anything leaves the machine.
- **A public-export firewall** (`scripts/export_public_snapshot.py`) refuses any publish that carries a secret, a personal name, a database or a pickle.

### 3.5 It never takes the user's cursor

The Skydive demos show the agent drawing and typing on the user's screen. JARVIS's rule is the opposite: **never move, hide or borrow the user's cursor**. Its hands click inside a background window by addressing the event to the app's process and window (`backend/ghost_hands/pid_click.py`, measured on AppKit, Chrome and Electron), and can work on a separate virtual "ghost" display, so the person can keep working while JARVIS acts.

### 3.6 Voice is identity, not just input

JARVIS checks **who** is speaking (speaker verification, ECAPA-TDNN, since September 2025) and was built to unlock the Mac by voice. The new unlock route on macOS 26 (a Secure Enclave token gated by voice approval) is being rebuilt. Skydive, as announced, takes commands from whoever talks.

### 3.7 It runs across the whole Trinity

JARVIS (the body) works with J-Prime (the mind: model serving and an adapter registry) and Reactor (the soul: training). The system that acts is also the system that trains its next model.

---

## 4. Where Skydive is ahead (honestly)

- **Polish and speed**: a shipped product, "more than 10 times faster" than OpenAI's previous computer use, demoed end to end.
- **Model quality**: OpenAI's frontier models do the understanding. JARVIS's local model is a 30B model on one GPU; its best screen understanding today uses a cloud lane (DoubleWord).
- **Distribution**: it is in the ChatGPT Mac app for paying users today. JARVIS has one developer and runs on its owner's machines.
- **Live proof**: much of JARVIS's sense-to-O+V loop is merged but runs in `observe` mode; no live run has yet shown a sense finding turn into a landed fix (research paper §113). The sight engine's 60 fps target is under benchmark.

---

## 5. What stands out about JARVIS

1. **A self-improving organism, not just an agent**: O+V reads JARVIS's own senses and repairs JARVIS, under tests and gates.
2. **Five senses with ledgers**: every failure is recorded in a form an engineer (human or O+V) can act on.
3. **Owner-controlled and local-first**: $0 inference on the owner's GPU; cloud is opt-in.
4. **Privacy that fails closed**: allow-listed capture, quarantine, redaction, an export firewall.
5. **Hands that share the computer**: cursor-free clicks and a ghost display.
6. **Voice identity**: it knows who is speaking.
7. **A closed learning loop across three repositories**: act, record, train, serve, compare.

---

## 6. What this means for the roadmap

Skydive confirms the market: voice-and-screen control of a computer is now a frontier-lab product. JARVIS should not compete on raw polish or model size. It should press on what a subscription agent does not offer:

- **Prove the senses-to-O+V loop live**: one finding, one proposal, one landing, and proof of effect.
- **Finish the sight engine benchmark** (60 fps goal, 30 fps floor) and the privacy layer for browsers.
- **Bring voice unlock back** on macOS 26 through the Secure Enclave token.
- **Keep the local lane first**, with cloud lanes as opt-in tools.

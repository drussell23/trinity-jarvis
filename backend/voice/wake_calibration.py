"""
wake_calibration - record the operator saying (and not saying) the
assistant's name on one microphone, and measure the recogniser's bias on it.

WHY
---
The recogniser is biased toward the assistants' names (``asr_context`` →
``ContextBias.swift``) with ONE weight. A weight measured on the operator's
voice exists per input (``jarvis-audiod bench-bias --record`` →
``<runtime dir>/asr_bias.jsonl``), but none had ever been measured: every
microphone ran on the built-in default, and the name came out as "jarris",
"jar is" or "charges" on some of them.

WHAT
----
``record`` -- guided, in the operator's terminal, with JARVIS stopped (it
drives the daemon itself, as JARVIS does, with turn continuation off and turn
timing not kept: ``SESSION_SETTINGS``). Each prompt (``wake_calibration_
prompts.json``: the name at the start, after a greeting or filler, mid-
sentence; and sentences without it, near-homophones among them) is said once
and kept as the audio the recogniser itself hears -- the daemon's PROCESSED
16 kHz capture of that utterance, not a separate recording -- after checks:
the daemon heard words, and they are the line (``matches_prompt``: the
prompt's other words heard, nothing much beyond them), the turn ran on from
no other, the clip is long enough, loud enough and not clipped, and the input
is still the one the session started on. ``--retake`` starts an input over,
setting the earlier clips aside. Clips land in a folder
the operator names, one sub-folder per input profile (the daemon's
``asr_context.profile``: device, transport and hardware rate, so a headset on
its hands-free link is its own profile), with a manifest. A session that
stops part-way resumes where it stopped.

``bench`` -- runs ``jarvis-audiod bench-bias`` on a profile's clips with the
wake phrases the recogniser is biased with, and (``--record``) files the
recommended weight under that profile, where the daemon looks for it.

``status`` -- what is recorded, what is calibrated, and the live wake
evidence (``wake_evidence``).

    python -m backend.voice.wake_calibration record --dir ~/wake-calibration [--retake]
    python -m backend.voice.wake_calibration bench  --dir ~/wake-calibration --record
    python -m backend.voice.wake_calibration status --dir ~/wake-calibration

Every bound is a setting (``JARVIS_WAKE_CAL_*``, below); the prompts are a
data file; the assistant's name, the wake phrases, the folders and the binary
come from the authorities that own them.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import sys
import time
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from backend.core.state_dirs import get as _state_dirs  # noqa: F401  (the folders' one authority)
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    try:
        from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]  # noqa: F401
    except ModuleNotFoundError:  # run as a file: the checkout this file is in
        import sys as _sys
        from pathlib import Path as _Path

        _sys.path.insert(0, str(next(p for p in _Path(__file__).resolve().parents
                                     if (p / "backend" / "core" / "state_dirs.py").is_file())))
        from backend.core.state_dirs import get as _state_dirs  # type: ignore[no-redef]  # noqa: F401

MANIFEST = "manifest.json"
MANIFEST_SCHEMA = "wake_calibration.1"
from backend.voice.calibration_prompts import (NEGATIVE, POSITIVE, STRATUM_ADVERSARIAL,  # noqa: E402,F401 -- the lines' one vocabulary
                                               STRATUM_APP, STRATUM_ORDINARY, STRATUM_WAKE, Prompt)
SAMPLE_RATE = 16_000            # the processed tap's rate, as the daemon labels it (checked per clip)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def _float_env(name: str, default: float, lo: float, hi: float) -> float:
    from backend.voice.voiceprint_enrollment import _env_float
    return _env_float(name, default, lo, hi)


def attach_timeout_s() -> float:
    """How long the daemon may take to come up (``JARVIS_WAKE_CAL_ATTACH_TIMEOUT_S``)."""
    return _float_env("JARVIS_WAKE_CAL_ATTACH_TIMEOUT_S", 120.0, 1.0, 3600.0)


def prompt_timeout_s() -> float:
    """How long a prompt waits for speech (``JARVIS_WAKE_CAL_PROMPT_TIMEOUT_S``)."""
    return _float_env("JARVIS_WAKE_CAL_PROMPT_TIMEOUT_S", 20.0, 1.0, 600.0)


def attempts() -> int:
    """Tries per prompt before it is skipped (``JARVIS_WAKE_CAL_ATTEMPTS``)."""
    return int(_float_env("JARVIS_WAKE_CAL_ATTEMPTS", 3, 1, 20))


def min_speech_s() -> float:
    """Shortest clip kept (``JARVIS_WAKE_CAL_MIN_SPEECH_S``)."""
    return _float_env("JARVIS_WAKE_CAL_MIN_SPEECH_S", 0.4, 0.05, 30.0)


def min_level_dbfs() -> float:
    """Quietest active level kept, dBFS (``JARVIS_WAKE_CAL_MIN_DBFS``)."""
    return _float_env("JARVIS_WAKE_CAL_MIN_DBFS", -50.0, -120.0, 0.0)


def clip_level() -> float:
    """A sample at or above this magnitude is clipped (``JARVIS_WAKE_CAL_CLIP_LEVEL``)."""
    return _float_env("JARVIS_WAKE_CAL_CLIP_LEVEL", 0.999, 0.5, 1.0)


def max_clip_fraction() -> float:
    """Most clipped samples a kept clip may hold (``JARVIS_WAKE_CAL_MAX_CLIP_FRACTION``)."""
    return _float_env("JARVIS_WAKE_CAL_MAX_CLIP_FRACTION", 0.001, 0.0, 1.0)


def min_word_match() -> float:
    """Share of the prompt's words (the name aside) a clip's transcript must
    contain (``JARVIS_WAKE_CAL_MIN_WORD_MATCH``): a clip of something else --
    another voice, a television, the line before -- is not that prompt."""
    return _float_env("JARVIS_WAKE_CAL_MIN_WORD_MATCH", 0.5, 0.0, 1.0)


def max_extra_word_fraction() -> float:
    """Words a transcript may hold beyond the prompt's, as a share of the
    prompt's (``JARVIS_WAKE_CAL_MAX_EXTRA_WORD_FRACTION``; at least two, since
    a misheard name is often two words: "jar is")."""
    return _float_env("JARVIS_WAKE_CAL_MAX_EXTRA_WORD_FRACTION", 0.6, 0.0, 10.0)


def word_similarity() -> float:
    """How alike two words must be to count as the same word heard
    (``JARVIS_WAKE_CAL_WORD_SIMILARITY``, difflib ratio): "closes" for
    "closed" or "taking" for "take" is the word; "remy" for "read my" is not."""
    return _float_env("JARVIS_WAKE_CAL_WORD_SIMILARITY", 0.7, 0.0, 1.0)


#: What this session asks of the daemon it drives (sent in its configure
#: frame, never in the environment, so they end with the session): the lines
#: are separate, so none continues another (nothing replies between them, and
#: each one said promptly would run on from the last); and read-aloud turns
#: are not the speaker's conversation, so what they teach about turn timing
#: is not kept for live JARVIS.
SESSION_SETTINGS = {"JARVIS_AUDIOD_TURN_CONTINUATION": "false", "JARVIS_AUDIOD_TURN_TIMING_PERSIST": "false"}


def bench_timeout_s() -> float:
    """How long one profile's bench may run (``JARVIS_WAKE_CAL_BENCH_TIMEOUT_S``)."""
    return _float_env("JARVIS_WAKE_CAL_BENCH_TIMEOUT_S", 1800.0, 10.0, 86_400.0)


# ---------------------------------------------------------------------------
# The prompts (pure)
# ---------------------------------------------------------------------------


def assistant_name() -> str:
    """The name the prompts say: JARVIS's display name in the agent registry."""
    from backend.voice.agent_persona import AgentPersona
    from backend.voice.agent_registry import spec_for
    spec = spec_for(AgentPersona.JARVIS)
    if spec is None:
        raise RuntimeError("the agent registry names no JARVIS")
    return spec.display_name


def apps_open_now() -> List[str]:
    """The apps open on this Mac now, the one in front first
    (``ghost_hands.running_apps``: asked fresh, no window manager needed).
    [] when that cannot be asked. Blocking."""
    try:
        from backend.ghost_hands import running_apps
        front = running_apps.frontmost()
        first = [running_apps.display_name(front)] if front is not None else []
        return list(dict.fromkeys([*first, *(running_apps.display_name(a) for a in running_apps.regular())]))
    except Exception:  # noqa: BLE001 -- what is open is not known: the apps asked for lately, then the rest
        return []


def resume_said(kept_now: int, lines: int, clips: int) -> List[str]:
    """What a session says of what is already recorded: of THESE lines, how
    many are kept -- and the clips of earlier lines (the lines are composed
    anew each time) that stay and are measured too."""
    out = []
    if kept_now:
        out.append(f"Resuming: {kept_now} of these {lines} lines already kept.")
    earlier = clips - kept_now
    if earlier > 0:
        out.append(f"{earlier} clip(s) of earlier lines are kept and measured too; these {lines} are new.")
    return out


async def prompts_for_this_mac() -> List[Prompt]:
    """The lines to read, composed now for this Mac
    (``calibration_prompts.build``): from the assistant's wake phrases, the
    actions JARVIS declares, the apps installed here and the dictionary.
    Nobody wrote them. Raises when they cannot be composed."""
    from backend.voice import asr_bias_calibration as cal
    from backend.voice import calibration_prompts
    from backend.voice.asr_context import app_library_inventory
    from backend.voice.wake_evidence import wake_phrases
    installed, resolved = await app_library_inventory()
    running = await asyncio.to_thread(apps_open_now)
    # What any calibration here saw inserted is a colliding name, whatever the rule says of it.
    measured = sorted({str(p) for r in await asyncio.to_thread(cal.records) for p in (r.get("inserted") or ())})
    return await asyncio.to_thread(calibration_prompts.build, name=assistant_name(), wake=sorted(wake_phrases()),
                                   installed=installed, in_use=[*running, *resolved], measured=measured,
                                   familiar=calibration_prompts.system_speller())


# ---------------------------------------------------------------------------
# A clip's quality (pure)
# ---------------------------------------------------------------------------


def floats(binary: bytes) -> array:
    a = array("f")
    a.frombytes(binary[: len(binary) - len(binary) % 4])
    if sys.byteorder != "little":
        a.byteswap()
    return a


def level_dbfs(xs: Sequence[float]) -> float:
    if not xs:
        return float("-inf")
    rms = math.sqrt(sum(x * x for x in xs) / len(xs))
    return 20 * math.log10(rms) if rms > 0 else float("-inf")


def name_words() -> frozenset:
    """The words that ARE an assistant's name: each agent's display name and
    wake words (the registry), not the greeting a wake phrase adds ("hey")."""
    from backend.voice.agent_registry import all_agents
    from backend.voice.asr_context import normalize_phrase
    return frozenset(w for spec in all_agents() for n in (spec.display_name, *spec.wake_words)
                     for w in normalize_phrase(n).split())


def matches_prompt(expected: str, heard: str) -> Tuple[bool, float]:
    """Does *heard* say *expected*? (the verdict; the share of the prompt's
    words heard). The assistant's name is left out of both counts: hearing it
    wrong is what is being measured. A transcript with many more words than
    the prompt (the line before, another voice) does not match."""
    from difflib import SequenceMatcher

    from backend.voice.asr_context import normalize_phrase
    names = name_words()
    want = [w for w in normalize_phrase(expected).split() if w not in names]
    got = normalize_phrase(heard).split()
    if not want:
        return bool(got), 1.0 if got else 0.0
    sim = word_similarity()
    found = sum(1 for w in want if any(SequenceMatcher(None, w, g).ratio() >= sim for g in got))
    share = found / len(want)
    spoken = len(want) + sum(1 for w in normalize_phrase(expected).split() if w in names)
    extra = len(got) - spoken
    return share >= min_word_match() and extra <= max(2, round(max_extra_word_fraction() * spoken)), round(share, 3)


def judge(xs: Sequence[float], *, heard: str, rate: int, continues: Optional[str] = None,
          negative: bool = False) -> Tuple[Optional[str], Dict[str, Any]]:
    """(why the clip cannot be kept, or None; its measurements). Whether it
    says its line is asked separately (``matches_prompt``): a clip can be the
    right audio badly recognised, which only the speaker can tell."""
    seconds = len(xs) / rate if rate > 0 else 0.0
    level = level_dbfs(xs)
    limit = clip_level()
    clipped = (sum(1 for x in xs if abs(x) >= limit) / len(xs)) if xs else 0.0
    facts = {"seconds": round(seconds, 3), "dbfs": round(level, 1) if math.isfinite(level) else None,
             "clip_fraction": round(clipped, 6)}
    if not heard.strip():
        return "the recogniser heard no words in it", facts
    if continues:
        return "it ran on from the line before (pause a moment, then say it again)", facts
    if negative:
        from backend.voice.asr_context import normalize_phrase
        if set(normalize_phrase(heard).split()) & name_words():
            return f"an assistant's name is in it (heard “{heard}”), and this line has none", facts
    if seconds < min_speech_s():
        return f"too short ({seconds:.2f} s; at least {min_speech_s():.2f} s)", facts
    if not math.isfinite(level) or level < min_level_dbfs():
        return f"too quiet ({facts['dbfs']} dBFS; at least {min_level_dbfs():.0f})", facts
    if clipped > max_clip_fraction():
        return f"clipped ({clipped:.2%} of samples at full scale)", facts
    return None, facts


def write_wav(path: Path, xs: Sequence[float], rate: int) -> None:
    """16-bit mono PCM, written whole then moved into place."""
    pcm = array("h", (max(-32768, min(32767, int(round(x * 32767)))) for x in xs))
    if sys.byteorder != "little":
        pcm.byteswap()
    tmp = path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# The manifest (one per input profile)
# ---------------------------------------------------------------------------


def slug(profile: str) -> str:
    """A folder name for *profile*: readable, and distinct per profile."""
    import hashlib
    words = re.sub(r"[^A-Za-z0-9]+", "-", profile).strip("-")[:48] or "input"
    return f"{words}-{hashlib.sha256(profile.encode()).hexdigest()[:8]}"


def read_manifest(folder: Path) -> Optional[Dict[str, Any]]:
    try:
        m = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return m if isinstance(m, dict) and m.get("schema") == MANIFEST_SCHEMA else None


def write_manifest(folder: Path, m: Dict[str, Any]) -> None:
    tmp = folder / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(m, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, folder / MANIFEST)


def manifests(root: Path) -> List[Tuple[Path, Dict[str, Any]]]:
    out = []
    for d in sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else ():
        m = read_manifest(d)
        if m is not None:
            out.append((d, m))
    return out


# ---------------------------------------------------------------------------
# record
# ---------------------------------------------------------------------------


@dataclass
class Input:
    device: str
    uid: str
    transport: str
    rate: Optional[float]
    profile: str

    @classmethod
    def from_status(cls, payload: Dict[str, Any]) -> Optional["Input"]:
        g, a = payload.get("graph"), payload.get("asr_context")
        graph: Dict[str, Any] = g if isinstance(g, dict) else {}
        asr: Dict[str, Any] = a if isinstance(a, dict) else {}
        if not graph.get("input_device") or not asr.get("profile"):
            return None
        rate = graph.get("raw_rate")
        return cls(device=str(graph["input_device"]), uid=str(graph.get("input_device_uid") or ""),
                   transport=str(graph.get("input_transport") or ""),
                   rate=float(rate) if isinstance(rate, (int, float)) else None, profile=str(asr["profile"]))


class Session:
    """The daemon, as this command drives it: utterances in, status in."""

    def __init__(self) -> None:
        from backend.audio.mac_audio_daemon import AudioDaemonSupervisor
        from backend.audio.mac_audio_link import AudioDaemonLink, daemon_config
        self.sup = AudioDaemonSupervisor(link=AudioDaemonLink(config=lambda: {**daemon_config(), **SESSION_SETTINGS}))
        self.utterances: "asyncio.Queue[Dict[str, Any]]" = asyncio.Queue()
        self.input: Optional[Input] = None
        self.input_changed = asyncio.Event()
        self._ready = asyncio.Event()
        self._audio: Dict[str, Tuple[bytes, int]] = {}

    def _on(self, f: Any) -> None:
        p, kind = f.payload, f.type
        if kind == "status":
            now = Input.from_status(p)
            if now is not None and p.get("state") == "listening":
                if self.input is None:
                    self.input = now
                    self._ready.set()
                elif now.profile != self.input.profile:
                    self.input_changed.set()
        elif kind == "voice_sample_processed" and p.get("utterance_id"):
            self._audio[str(p["utterance_id"])] = (f.binary, int(p.get("sample_rate") or 0))
        elif kind == "turn_end" and p.get("utterance_id"):
            uid = str(p["utterance_id"])
            binary, rate = self._audio.pop(uid, (b"", 0))
            self.utterances.put_nowait({"text": str(p.get("text") or ""), "audio": binary, "rate": rate,
                                        "overlapped": bool(p.get("overlapped_playback")),
                                        "continues": p.get("continues") or None})
            while len(self._audio) > 32:                      # samples whose turn never came
                self._audio.pop(next(iter(self._audio)))

    async def start(self) -> Optional[str]:
        self.sup.link.on("*", self._on)
        d = await self.sup.start()
        if not d.run:
            return d.reason
        if not await self.sup.link.wait_connected(timeout=attach_timeout_s()):
            return "the audio daemon did not come up"
        await self.sup.link.request_status()
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=attach_timeout_s())
        except asyncio.TimeoutError:
            return "the audio daemon never reported a listening input"
        return None

    async def stop(self) -> None:
        await self.sup.stop()

    def drain(self) -> None:
        while not self.utterances.empty():
            self.utterances.get_nowait()


async def daemon_current() -> Optional[str]:
    """Make ``jarvis-audiod`` current from its sources (``native_build.ensure``,
    the path the supervisor builds by) before it is run: an older daemon sends
    neither the input's profile nor the decoder's report, so a recording or a
    bench run on it would measure nothing it can be filed under. The reason it
    cannot be made current, or None."""
    from backend.core import native_build
    art = native_build.audio_daemon()
    if native_build.stale_reason(art):
        print("Building the audio daemon from its sources (first run after an update)…", flush=True)
    r = await native_build.ensure(art)
    return None if r.ok else f"the audio daemon could not be built: {r.reason}" + (f" (log {r.log})" if r.log else "")


async def _ask(question: str) -> str:
    loop = asyncio.get_running_loop()
    try:
        return (await loop.run_in_executor(None, input, question)).strip().lower()
    except EOFError:
        return ""


def refusal() -> Optional[str]:
    """Why recording cannot start here, or None."""
    if not sys.stdin.isatty():
        return "wake calibration must be run by the operator in a terminal at the Mac"
    try:
        from backend.core.supervisor_singleton import is_supervisor_running
        running, state = is_supervisor_running()
    except Exception:  # noqa: BLE001 -- cannot tell: the daemon's own refusal still guards it
        running, state = False, None
    if running:
        return f"JARVIS is running (pid {(state or {}).get('pid', '?')}): stop it first -- this command drives the audio daemon"
    return None


def set_aside(folder: Path) -> Optional[Path]:
    """Move a profile's clips and manifest into a dated sub-folder of it
    (``retaken-<time>``), out of what ``bench`` reads. Nothing is deleted."""
    m = read_manifest(folder)
    if m is None:
        return None
    dest = folder / f"retaken-{time.strftime('%Y%m%d_%H%M%S')}"
    dest.mkdir(mode=0o700)
    for c in m.get("clips") or ():
        src = folder / c["file"]
        if src.exists():
            os.replace(src, dest / c["file"])
    os.replace(folder / MANIFEST, dest / MANIFEST)
    return dest


def describe_input(inp: "Input", root: Path) -> List[str]:
    """What the operator confirms before clip 1: the input the daemon is
    actually capturing (its name, Core Audio UID, transport and hardware rate,
    and the profile its clips are filed under), every input already recorded,
    and -- loudly -- whether THIS input already has clips, so a session meant
    for one microphone can never land, unnoticed, under another's."""
    rate = f"{inp.rate:.0f} Hz" if inp.rate else "unknown rate"
    out = ["", f"Input the daemon is capturing: {inp.device}",
           f"  device UID  {inp.uid or '(none reported: filed by name)'}",
           f"  transport   {inp.transport or 'unknown'}, {rate}",
           f"  profile     {inp.profile}"]
    done = manifests(root)
    if done:
        out.append("Already recorded in " + str(root) + ":")
        for _d, m in done:
            out.append(f"  {m.get('device')} ({m['profile']}): {len(m.get('clips') or ())} clip(s)")
    mine = next((m for _d, m in done if m["profile"] == inp.profile), None)
    if mine is not None:
        out.append(f"!! THIS input already has {len(mine.get('clips') or ())} clip(s). This session continues it; "
                   "stop here and choose another input in System Settings > Sound if you meant another "
                   "microphone, or run with --retake to start this one over.")
    return out


async def record(root: Path, *, retake: bool = False) -> int:
    why = refusal()
    if why:
        print(f"Not started: {why}.", file=sys.stderr)
        return 2
    try:
        prompts = await prompts_for_this_mac()
    except Exception as exc:  # noqa: BLE001
        print(f"Not started: the lines to read could not be composed ({exc}).", file=sys.stderr)
        return 1
    why = await daemon_current()
    if why:
        print(f"Not started: {why}.", file=sys.stderr)
        return 1
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    s = Session()
    print("Starting the audio daemon…", flush=True)
    why = await s.start()
    try:
        if why:
            print(f"Not started: {why}.", file=sys.stderr)
            return 1
        inp = s.input
        assert inp is not None
        folder = root / slug(inp.profile)
        for line in describe_input(inp, root):
            print(line)
        if await _ask("Record on this microphone? [y/N] ") not in ("y", "yes"):
            print("Nothing recorded. Choose the input in System Settings → Sound, then run this again.")
            return 1
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if retake:
            moved = set_aside(folder)
            if moved is not None:
                print(f"The earlier recording for this input is set aside in {moved}; starting over.")
        m = read_manifest(folder) or {"schema": MANIFEST_SCHEMA, "profile": inp.profile, "device": inp.device,
                                      "uid": inp.uid, "transport": inp.transport, "rate": inp.rate, "clips": []}
        done = {c["prompt_id"] for c in m["clips"]}
        todo = [p for p in prompts if p.id not in done]
        for line in resume_said(len(prompts) - len(todo), len(prompts), len(done)):
            print(line)
        print("Say each line once, in your normal voice, when it appears. Ctrl-C stops; what is kept stays.\n")
        for n, p in enumerate(todo, start=len(prompts) - len(todo) + 1):
            for attempt in range(1, attempts() + 1):
                if s.input_changed.is_set():
                    print(f"\nThe input changed during the session. What was kept for {inp.device} stays; "
                          "run this again to record on the new input.")
                    return 1
                s.drain()
                print(f"[{n}/{len(prompts)}] Say: “{p.text}”" + (f"  (try {attempt})" if attempt > 1 else ""), flush=True)
                try:
                    u = await asyncio.wait_for(s.utterances.get(), timeout=prompt_timeout_s())
                except asyncio.TimeoutError:
                    print("   nothing heard")
                    continue
                xs = floats(u["audio"])
                if u["rate"] and u["rate"] != SAMPLE_RATE:
                    print(f"   not kept: the daemon sent {u['rate']} Hz audio; expected {SAMPLE_RATE}")
                    continue
                why_not, facts = judge(xs, heard=u["text"], rate=SAMPLE_RATE, continues=u["continues"],
                                       negative=p.role == NEGATIVE)
                if u["overlapped"] and why_not is None:
                    why_not = "the Mac was playing sound over it"
                if why_not:
                    print(f"   not kept: {why_not}")
                    continue
                said, share = matches_prompt(p.text, u["text"])
                facts["word_match"] = share
                if not said:
                    # The right audio badly recognised, or something else: only
                    # the speaker knows. Kept only on their word.
                    if await _ask(f"   heard “{u['text']}”, which does not sound like the line. "
                                  "Keep it anyway? [y/N] ") not in ("y", "yes"):
                        print("   not kept")
                        continue
                    facts["kept_by_operator"] = True
                name = f"{p.id}.wav"
                write_wav(folder / name, xs, SAMPLE_RATE)
                m["clips"] = [c for c in m["clips"] if c["prompt_id"] != p.id] + [{
                    "prompt_id": p.id, "role": p.role, "expected": p.text, "file": name,
                    "stratum": p.stratum, "apps": list(p.apps),
                    "heard": u["text"], "at": time.time(), **facts}]
                write_manifest(folder, m)
                print(f"   kept ({facts['dbfs']} dBFS, {facts['seconds']} s) — heard “{u['text']}”")
                break
            else:
                print("   skipped")
        kept = m["clips"]
        print(f"\n{len(kept)} clip(s) kept for this input in {folder}")
        print(f"Next: python -m backend.voice.wake_calibration bench --dir {root} --record")
        return 0
    except KeyboardInterrupt:
        return 1
    finally:
        await s.stop()


# ---------------------------------------------------------------------------
# bench
# ---------------------------------------------------------------------------


def bench_argv(binary: Path, folder: Path, m: Dict[str, Any], phrases: Sequence[str], *, record_it: bool,
               targets: Sequence[str] = (), weights: Sequence[float] = ()) -> List[str]:
    """Bias with *phrases* (what the live recogniser is biased with), judge a
    positive on *targets* (the assistant's name, the apps a clip names), at
    each of *weights* (the daemon's own ladder without them)."""
    argv = [str(binary), "bench-bias"]
    for ph in phrases:
        argv += ["--phrase", ph]
    for t in targets:
        argv += ["--target", t]
    if weights:
        argv += ["--weights", ",".join(f"{w:g}" for w in weights)]
    argv += ["--device", str(m.get("device") or ""), "--profile", str(m["profile"])]
    if record_it:
        argv.append("--record")
    for c in sorted(m.get("clips") or (), key=lambda c: c["prompt_id"]):
        argv.append(f"{folder / c['file']}={c['expected']}")
    return argv


def wake_phrase_list() -> List[str]:
    """The phrases the recogniser is biased with for the assistants, as sent."""
    from backend.voice.asr_context import agent_phrases, normalize_phrase
    seen, out = set(), []
    for p in agent_phrases():
        n = normalize_phrase(p)
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def free_memory_mb() -> float:
    """Memory this Mac can give a new process now, in MB (psutil's
    ``available``)."""
    import psutil
    return psutil.virtual_memory().available / 2 ** 20


def clip_apps(m: Dict[str, Any]) -> List[str]:
    """The apps a profile's clips name, as the recogniser spells them."""
    out: List[str] = []
    for c in m.get("clips") or ():
        for app in c.get("apps") or ():
            if app not in out:
                out.append(str(app))
    return out


async def bench_lists(m: Dict[str, Any], slots: int) -> Dict[str, Dict[str, Any]]:
    """What each state's list is measured as (``asr_bias_tiers``):

    * idle -- the wake phrases;
    * active -- the list the registry itself would build
      (``AsrContextRegistry._tiered``: the same code) for this Mac's
      installed apps, with the apps the clips command taken as in front, and
      *slots* made-up names where the user's remembered names would be. The
      memory is never opened.

    ``{state: {"phrases", "targets", "memory_slots"}}``."""
    from backend.voice import asr_bias_calibration as cal
    from backend.voice import asr_bias_tiers as tiers
    from backend.voice import asr_context as ac

    name = ac.normalize_phrase(assistant_name())
    apps = clip_apps(m)

    async def unsent(_phrases: List[str], _digest: str) -> bool:
        return False
    registry = ac.AsrContextRegistry(unsent)
    installed, resolved = await ac.app_library_inventory()
    words = await asyncio.to_thread(tiers.lexicon)
    made_up = tiers.synthetic_names(slots, words)
    inputs = ac._Inputs((), tuple(installed), tuple(resolved), None, tuple(made_up), state=tiers.STATE_ACTIVE,
                        front=tuple(apps), profile=str(m["profile"]))
    measured = cal.measured_insertions(await asyncio.to_thread(cal.records), str(m["profile"]))
    active = await asyncio.to_thread(registry._tiered, inputs, measured)
    return {tiers.STATE_IDLE: {"phrases": wake_phrase_list(), "targets": [name], "memory_slots": 0},
            tiers.STATE_ACTIVE: {"phrases": active, "targets": [name, *apps], "memory_slots": len(made_up)}}


async def run_bench(argv: Sequence[str]) -> Tuple[Optional[Dict[str, Any]], str]:
    """One ``bench-bias`` run: ``(its result, '')`` or ``(None, why not)``.
    The model is loaded once for the whole sweep (BiasBench.swift)."""
    from backend.audio.mac_audio_daemon import daemon_env
    proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                env=daemon_env())
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=bench_timeout_s())
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return None, f"the bench did not finish in {bench_timeout_s():.0f} s"
    said = err.decode(errors="replace")
    if proc.returncode != 0:
        if "Failed to allocate" in said or (proc.returncode or 0) < 0:
            return None, ("the recogniser's model could not get the memory it needs (the bench was ended by macOS). "
                          "Close some apps, or wait for other work to finish, and run it again")
        return None, f"the bench failed ({proc.returncode}): {said.strip()[-400:]}"
    try:
        return json.loads(out.decode()), ""
    except ValueError:
        return None, "the bench printed no result"


def strata_of(m: Dict[str, Any]) -> Dict[str, str]:
    """File name -> the stratum its clip was recorded for."""
    return {str(c["file"]): str(c.get("stratum") or (STRATUM_WAKE if c["role"] == POSITIVE else STRATUM_ORDINARY))
            for c in m.get("clips") or ()}


async def bench(root: Path, *, record_it: bool, only: Optional[str] = None) -> int:
    from backend.audio.mac_audio_daemon import daemon_binary
    from backend.voice import asr_bias_calibration as cal
    from backend.voice import asr_bias_tiers as tiers
    why = await daemon_current()
    if why:
        print(f"Not run: {why}.", file=sys.stderr)
        return 1
    binary = daemon_binary()
    if binary is None:
        print("jarvis-audiod is not built (python -m backend.core.native_build jarvis-audiod).", file=sys.stderr)
        return 1
    try:
        found = cal.bench_policy()
    except Exception as exc:  # noqa: BLE001
        print(f"Not run: asr_bias.bench_selection does not hold in the policy ({exc}).", file=sys.stderr)
        return 1
    profiles = [(d, m) for d, m in manifests(root) if only is None or m["profile"] == only]
    if not profiles:
        print(f"No recordings in {root}. Run: python -m backend.voice.wake_calibration record --dir {root}")
        return 1
    status = 0
    for folder, m in profiles:
        roles = {c["role"] for c in m.get("clips") or ()}
        print(f"\n{m['device']}  ({m['profile']}): {len(m.get('clips') or ())} clip(s)")
        if not {POSITIVE, NEGATIVE} <= roles:
            print("  needs at least one clip with the name and one without; record more first")
            status = 1
            continue
        lists = await bench_lists(m, found["synthetic_memory_slots"])
        strata = strata_of(m)
        filed: Dict[str, Dict[str, Any]] = {}
        inserted: List[str] = []
        for state, entry in lists.items():
            free = free_memory_mb()
            if free < found["min_free_memory_mb"]:
                print(f"  {state}: not run -- {free:.0f} MB of memory is free and the recogniser's model needs "
                      f"{found['min_free_memory_mb']:.0f} MB to load safely. Close some apps and run it again")
                status = 1
                break
            result, why_not = await run_bench(bench_argv(binary, folder, m, entry["phrases"], record_it=False,
                                                         targets=entry["targets"], weights=found["sweep"]))
            if result is None:
                print(f"  {state}: {why_not}")
                status = 1
                break
            (folder / f"bench_{state}_{time.strftime('%Y%m%d_%H%M%S')}.json").write_text(json.dumps(result, indent=2) + "\n")
            picked = cal.select(result.get("sweep") or (), found)
            for line in render_bench(state, entry, result, picked, strata):
                print(f"  {line}")
            for phrase in cal.inserted_phrases(result.get("sweep") or ()):
                if phrase not in inserted:
                    inserted.append(phrase)
            if picked["weight"] is None:
                status = 1
                break
            filed[state] = {"phrases": entry["phrases"], "weight_per_token": picked["weight"],
                            "memory_slots": entry["memory_slots"], "recalled": picked["recalled"],
                            "positives": picked["positives"], "negatives": picked["negatives"],
                            "cliff": picked["cliff"]}
        if len(filed) != len(lists):
            print("  nothing filed for this input: every state's list must have a measured weight")
            continue
        if inserted:
            print("  put into sentences that did not contain them (left out of the list from now on, unless "
                  "their app is in front): " + ", ".join(inserted))
        if record_it:
            record = cal.stamp(profile=str(m["profile"]), device=str(m.get("device") or ""), lists=filed,
                               model=cal.model_id(), inserted=inserted, daemon_state=tiers.STATE_ACTIVE)
            print(f"  filed in {await asyncio.to_thread(cal.append, record)}: "
                  + ", ".join(f"{state} = {w:g}" for state, w in record["tier_weights"].items()))
        else:
            print("  not filed (run it with --record): "
                  + ", ".join(f"{state} = {e['weight_per_token']:g}" for state, e in filed.items()))
    return status


def render_bench(state: str, entry: Dict[str, Any], r: Dict[str, Any], picked: Dict[str, Any],
                 strata: Dict[str, str]) -> List[str]:
    """One state's measurement, as lines: every weight's recall and where it
    inserted (by stratum), and the weight picked or why none."""
    lines = [f"{state}: {len(entry['phrases'])} phrases"
             + (f" ({entry['memory_slots']} of them made-up names, where remembered names would be)"
                if entry.get("memory_slots") else "")
             + f"; unbiased, the targets were heard in {r.get('unbiased_recalled')} clip(s)"]
    for row in r.get("sweep") or ():
        where: Dict[str, int] = {}
        for f in row.get("files") or ():
            if f.get("false_insertion"):
                stratum = strata.get(Path(str(f.get("file") or "")).name, STRATUM_ORDINARY)
                where[stratum] = where.get(stratum, 0) + 1
        lines.append(f"  weight {row['weight_per_token']:g}: heard {row['recalled']} of {row['positives']}, "
                     f"inserted into {row['false_insertions']} of {row['negatives']}"
                     + (" (" + ", ".join(f"{n} {s}" for s, n in sorted(where.items())) + ")" if where else ""))
    lines.append(f"  picked: {picked['weight']:g} -- {picked['reason']}" if picked.get("weight") is not None else
                 f"  no weight picked: {picked['reason']}")
    return lines


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def calibrations() -> Dict[str, Dict[str, Any]]:
    """The latest ``asr_bias.jsonl`` record per profile (or per device name for
    records without one), from the daemon's runtime folder."""
    from backend.audio.mac_audio_link import runtime_dir
    out: Dict[str, Dict[str, Any]] = {}
    try:
        text = (runtime_dir() / "asr_bias.jsonl").read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("weight_per_token"), (int, float)):
            out[str(r.get("profile") or f"name:{r.get('input_device')}")] = r
    return out


def said_weight(record: Dict[str, Any]) -> str:
    """A calibration's weight(s), as a line says them: per state when it was
    measured per state."""
    tiers_ = record.get("tier_weights")
    if isinstance(tiers_, dict) and tiers_:
        return ", ".join(f"{state} {w:g}" for state, w in tiers_.items())
    return f"{record['weight_per_token']:g}"


def status(root: Optional[Path]) -> int:
    cal = calibrations()
    if root is not None:
        rec = manifests(root)
        print(f"recordings in {root}:" if rec else f"no recordings in {root}")
        for _folder, m in rec:
            clips = m.get("clips") or ()
            n_pos = sum(1 for c in clips if c["role"] == POSITIVE)
            c = cal.get(m["profile"])
            print(f"  {m['device']} ({m['profile']}): {n_pos} with the name, {len(clips) - n_pos} without; "
                  + (f"calibrated {said_weight(c)} at {c.get('at')}" if c else "not calibrated"))
    print("calibrations: " + (", ".join(f"{k} = {said_weight(v)}" for k, v in sorted(cal.items())) or "none"))
    from backend.voice import wake_evidence as we
    for line in we.render(we.summary(we.load())):
        print(line)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Calibrate the recogniser's bias toward the assistant's name, per microphone.")
    sub = ap.add_subparsers(dest="op", required=True)
    r = sub.add_parser("record", help="say the prompts on the current input (JARVIS stopped)")
    r.add_argument("--dir", type=Path, required=True, help="where the clips are kept (one folder per input)")
    r.add_argument("--retake", action="store_true",
                   help="start this input over (the earlier clips are moved aside, not deleted)")
    b = sub.add_parser("bench", help="measure the weight on the recorded clips")
    b.add_argument("--dir", type=Path, required=True)
    b.add_argument("--record", action="store_true", help="file the recommendation where the daemon reads it")
    b.add_argument("--profile", help="only this input profile")
    st = sub.add_parser("status", help="recordings, calibrations and the live wake evidence")
    st.add_argument("--dir", type=Path)
    args = ap.parse_args(argv)
    if args.op == "record":
        try:
            return asyncio.run(record(args.dir.expanduser(), retake=args.retake))
        except KeyboardInterrupt:
            print("\nStopped; what was kept stays.")
            return 1
    if args.op == "bench":
        return asyncio.run(bench(args.dir.expanduser(), record_it=args.record, only=args.profile))
    return status(args.dir.expanduser() if args.dir else None)


__all__ = ["STRATUM_ADVERSARIAL", "STRATUM_APP", "STRATUM_ORDINARY", "STRATUM_WAKE", "bench_lists",
           "apps_open_now", "clip_apps", "free_memory_mb", "prompts_for_this_mac", "render_bench", "run_bench", "said_weight", "strata_of",
           "Input", "Prompt", "describe_input", "SESSION_SETTINGS", "matches_prompt", "name_words", "set_aside", "assistant_name", "bench_argv", "calibrations", "judge", "level_dbfs",
           "main", "manifests", "read_manifest", "slug", "wake_phrase_list", "write_manifest",
           "write_wav"]

if __name__ == "__main__":
    sys.exit(main())

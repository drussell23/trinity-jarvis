"""
voice_link_relay - a spoken turn answered on the Engine, heard on the Mac.

When JARVIS's backend runs on the Windows/WSL2 Engine (the RTX 5090) and the
Mac is its Body, the Mac's audio daemon still hears and speaks: the
microphone is there, and Daniel may only run on the Mac (macOS SLA §2F). The
Body/Engine link (``ov link``) carries the voice between them as TEXT:

    Mac daemon ─events─▶ BodyVoiceRelay ═link═▶ EngineVoiceRelay ─▶ VoiceLoop ─▶ processor
    Mac daemon ◀─speak── BodyVoiceRelay ◀═link═ EngineVoiceRelay ◀─ lines said for the command

What crosses, and what never does:

* turn text, barge-in reports (words heard), speech lifecycle events -- yes;
* the user's voice for the voiceprint -- only when its echo contamination is
  below this microphone's cut-off (``echo_calibration``). Above it the sample
  holds Daniel's voice, which may not leave the Mac: it is withheld, and the
  Engine's gate sees the contamination and answers UNCERTAIN as it would
  locally;
* Daniel's audio -- never. The Engine sends text; the Mac renders it.

Voice frames are not durable (``LinkSessionLoop.send_voice``): a line queued
across a disconnection, or one older than ``JARVIS_AUDIOD_SPEECH_MAX_AGE_MS``
when it reaches the Body (a Mac that slept while the Engine answered), is
dropped, never spoken late. The Engine answers in text when no Body is
connected.

Each ``ov link`` process serves one session, so a reply goes back over the
link its turn came in on -- two Bodies on one Engine each hear their own.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import time
from typing import Any, Dict, Optional

logger = logging.getLogger("JARVIS.VoiceLinkRelay")

#: Daemon events that never cross: the turn as the echo-cancelled tap heard it
#: is the user's raw voice, and no part of this relay vets it (the voiceprint
#: sample and a held onset are vetted below). Its one use, teaching the tap
#: shadow, is the Mac's own.
BODY_ONLY = frozenset({"voice_sample_processed"})

#: Daemon events that cross Body → Engine: every event a voice loop acts on
#: (``mac_voice_loop.EVENTS``) less those that may not leave the Mac -- so the
#: Engine's loop hears the daemon as the local one does (a partial
#: transcript too: what tells "uh-huh" from a command).
from backend.audio.mac_voice_loop import EVENTS as _VOICE_LOOP_EVENTS  # noqa: E402

FORWARDED = frozenset(_VOICE_LOOP_EVENTS - BODY_ONLY)


def relay_enabled() -> bool:
    return (os.environ.get("JARVIS_LINK_VOICE_RELAY", "auto") or "auto").strip().lower() not in (
        "0", "off", "false", "no")


def speech_max_age_s() -> float:
    try:
        return max(0.1, float(os.environ.get("JARVIS_AUDIOD_SPEECH_MAX_AGE_MS", "") or 15000.0) / 1000.0)
    except ValueError:
        return 15.0


def _voice_frame(frame: Any) -> Optional[Dict[str, Any]]:
    v = frame.get("voice") if isinstance(frame, dict) else None
    return v if isinstance(v, dict) and isinstance(v.get("type"), str) else None


class BodyVoiceRelay:
    """The Mac side: the daemon's events up the link, the Engine's lines to Daniel."""

    def __init__(self, session: Any, daemon_link: Any, *, cutoff: Any = None) -> None:
        self.session = session
        self.daemon = daemon_link
        self._cutoff_fn = cutoff
        self.device = ""
        self.withheld = 0
        self.dropped_stale = 0
        self._echo_sent: Optional[Dict[str, str]] = None

    def cutoff(self) -> Any:
        if self._cutoff_fn is not None:
            return self._cutoff_fn()
        from backend.audio.echo_calibration import cutoff
        return cutoff(self.device)

    def echo_settings(self) -> Dict[str, str]:
        """What the daemon takes from this Mac's calibration (the cut-off and
        the echo-only residual seed), as the local voice loop sends it."""
        from backend.audio.echo_calibration import daemon_settings
        return daemon_settings(self.cutoff())

    def attach(self) -> None:
        self.daemon.on("*", self._from_daemon)
        base = getattr(self.daemon, "_config", None)
        if callable(base):
            self.daemon._config = lambda: {**base(), **self.echo_settings()}

    async def _sync_echo_settings(self) -> None:
        """Re-send the configuration when the input device's calibration differs."""
        v = self.echo_settings()
        send = getattr(self.daemon, "_send", None)
        if v != self._echo_sent and callable(send) and callable(getattr(self.daemon, "_config", None)):
            self._echo_sent = v
            await send({"type": "configure", "config": self.daemon._config()})

    async def _from_daemon(self, f: Any) -> None:
        if f.type not in FORWARDED:
            return
        payload = dict(f.payload)
        if f.type == "status":
            self.device = str((payload.get("graph") or {}).get("input_device") or self.device)
            await self._sync_echo_settings()
            payload = {"type": "status", "graph": payload.get("graph") or {}, "state": payload.get("state"),
                       "aec": payload.get("aec") or {}, "taps": payload.get("taps") or {}}
        out: Dict[str, Any] = {"type": f.type, "payload": payload}
        if f.binary and f.type in ("voice_sample", "barge_in_candidate"):
            from backend.audio.mac_voice_loop import biometric_audio, pcm_f32le_to_wav16
            if f.type == "voice_sample":
                c = self.cutoff()
                wav, frac, basis = biometric_audio(payload, f.binary, float(c.value))
                payload["cutoff"] = {"value": c.value, "basis": c.basis}
                if basis == "clean_tail":
                    payload["clean_tail"] = True        # only the part after Daniel stopped
                if frac is not None and frac >= c.value:
                    # Daniel is in this audio and no clean part is long enough:
                    # it may not leave the Mac.
                    payload["audio_withheld"] = "echo_contaminated"
                    self.withheld += 1
                elif wav is not None:
                    out["wav_b64"] = base64.b64encode(wav).decode("ascii")
            else:
                # The processed tap: echo already cancelled -- the user's onset.
                out["wav_b64"] = base64.b64encode(pcm_f32le_to_wav16(f.binary, normalise=True)).decode("ascii")
        if not self.session.send_voice({"voice": out}):
            logger.debug("[VoiceRelay] link down: %s not forwarded", f.type)

    def on_link_frame(self, frame: Any) -> None:
        """``LinkSessionLoop`` on_frame hook (sync): schedule the command."""
        v = _voice_frame(frame)
        if v is None:
            return
        asyncio.ensure_future(self._command(v))

    async def _command(self, v: Dict[str, Any]) -> None:
        kind = v["type"]
        if kind == "speak":
            issued = float(v.get("issued_epoch") or 0.0)
            if issued and time.time() - issued > speech_max_age_s():
                self.dropped_stale += 1
                logger.info("[VoiceRelay] dropped a line that waited %.1fs on the link", time.time() - issued)
                return
            await self.daemon.speak(str(v.get("request_id") or ""), str(v.get("text") or ""))
        elif kind == "stop":
            await self.daemon.stop(v.get("request_id"), str(v.get("reason") or "engine_stop"))
        elif kind == "barge_in_verdict" and str(v.get("decision")) in ("stop", "resume"):
            from backend.audio.mac_audio_link import BARGE_SPEAKER_UNKNOWN, BARGE_SPEAKERS
            speaker = str(v.get("speaker") or "")
            await self.daemon.barge_in_verdict(str(v.get("barge_id") or ""), str(v["decision"]),
                                               speaker if speaker in BARGE_SPEAKERS else BARGE_SPEAKER_UNKNOWN)


class _RemoteCutoff:
    def __init__(self) -> None:
        self.value, self.basis = 0.1, "default"

    def as_status(self) -> Dict[str, Any]:
        return {"contamination_cutoff": self.value, "basis": self.basis, "source": "body"}


class EngineVoiceRelay:
    """The Engine side: spoken turns in from the Body, lines back as text."""

    def __init__(self, session: Any, *, processor: Any = None) -> None:
        from backend.audio.mac_voice_loop import VoiceLoop
        self.session = session
        self._cutoff = _RemoteCutoff()
        self.loop = VoiceLoop(speak=self._speak, processor=processor, cutoff=lambda: self._cutoff)
        self.loop.barge_verdict = self._barge_verdict
        #: Could a voice frame cross when the link last changed state?
        self._carried = bool(getattr(session, "carries_voice", lambda: True)())

    async def _barge_verdict(self, barge_id: str, decision: str, speaker: str = "unknown") -> bool:
        """A held onset's verdict goes back to the Mac's daemon as text."""
        return bool(self.session.send_voice({"voice": {"type": "barge_in_verdict", "barge_id": barge_id,
                                                       "decision": decision, "speaker": speaker}}))

    async def _speak(self, key: str, text: str) -> bool:
        return bool(self.session.send_voice({"voice": {"type": "speak", "request_id": key, "text": text,
                                                       "issued_epoch": time.time()}}))

    def on_link_frame(self, frame: Any) -> None:
        v = _voice_frame(frame)
        if v is None:
            return
        asyncio.ensure_future(self.handle(v))

    def on_link_state(self, session: Any, state: Any, reason: str = "") -> None:
        """``LinkSessionLoop`` on_state hook (sync). The Body's daemon is
        this loop's voice, and it speaks through the link: once no voice
        frame can cross, nothing will say how the lines it was playing ended
        (their ``speech_finished`` is not durable either). The loop is told
        what a local one is told when its daemon goes -- ``link_down`` -- so
        it stops counting JARVIS as speaking, and each reply still being
        said is settled as cut where it is known to have been heard. The
        daemon's own ``link_down`` (forwarded while the link is up) means
        the same and is handled the same."""
        carries = bool(session.carries_voice())
        went_down, self._carried = self._carried and not carries, carries
        if went_down:
            asyncio.ensure_future(self.loop.handle(
                "link_down", {"error": f"body link {getattr(state, 'value', state)}" + (f": {reason}" if reason else "")}))

    async def handle(self, v: Dict[str, Any]) -> None:
        kind = str(v.get("type") or "")
        payload = dict(v.get("payload") or {})
        if kind == "voice_sample":
            cut = payload.get("cutoff") or {}
            if isinstance(cut.get("value"), (int, float)):
                self._cutoff.value, self._cutoff.basis = float(cut["value"]), str(cut.get("basis") or "")
        if v.get("wav_b64"):
            try:
                payload["wav"] = base64.b64decode(str(v["wav_b64"]))
            except Exception:  # noqa: BLE001
                pass
        await self.loop.handle(kind, payload)


def attach_body(session: Any) -> Optional[BodyVoiceRelay]:
    """In ``ov link --connect`` on a Mac: relay the local daemon, if it serves."""
    if not relay_enabled():
        return None
    from backend.audio import mac_audio_link as mal
    if not mal.socket_path().exists():
        return None
    link = mal.AudioDaemonLink()
    relay = BodyVoiceRelay(session, link)
    relay.attach()
    asyncio.ensure_future(link.start())
    return relay


def attach_engine(session: Any) -> Optional[EngineVoiceRelay]:
    """In ``ov link --serve``: answer the Body's spoken turns here."""
    if not relay_enabled():
        return None
    return EngineVoiceRelay(session)


__all__ = ["BODY_ONLY", "BodyVoiceRelay", "EngineVoiceRelay", "FORWARDED", "attach_body", "attach_engine",
           "relay_enabled"]

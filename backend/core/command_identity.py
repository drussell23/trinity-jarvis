"""
command_identity - the identity a user's command carries from its transport
to the pipeline that runs it.

A typed command is sent with a ``command_id`` and may arrive more than once:
over the WebSocket, and again over REST when the client's delivery or answer
is late. The pipeline makes the command idempotent by that id
(``UnifiedCommandProcessor.process_command``), but between the transport and
the pipeline sit context handlers, voice APIs and wrappers that each took the
command text alone -- so the id never reached the dedupe and every resend ran
the command again (two searches, two windows, two voices, 2026-10-14).

The transport sets :data:`command_request_id` where the command enters; the
pipeline reads it. A ContextVar follows the command through every await and
into the tasks it starts, without each layer in between having to pass it.

The conversation a command follows on from travels the same way
(:data:`command_conversation`): a follow-up ("which one is on teams?") was
decided, fetched and answered by layers that each saw only its words, so it
was classified alone, read the wrong day and was answered from the screen.
Every layer that decides something reads the exchange from here.

And where the command's answer is heard (:data:`command_voice`): JARVIS spoke
every line on the speakers of the machine it runs on, so a user on another
device -- a browser across the network, a Remote Desktop client -- heard it
late or not at all, and nothing could stop a line once it started. A client
that plays JARVIS's voice itself declares it; its transport sets the voice
here, and the one speech primitive (``safe_say``) delivers every line said
for that command -- the reply, an acknowledgement, a description -- to it.

And what the command was SPOKEN as (:data:`command_utterance`): the client
that sent it and the audio of the sentence, which the web app sends with
every spoken command. Who is speaking is a fact about that audio, and the
layers that need it -- learning the user's voice, checking it before an
action -- are far from the transport that received it. Whether it was
spoken at all is a separate fact (:attr:`Utterance.spoken`): a spoken command
whose audio capture failed still arrives as speech, and must not be taken for
a typed one by the check that guards actions by voice.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from backend.core.module_identity import unify as _unify_module_identity

_unify_module_identity(__name__)

logger = logging.getLogger(__name__)

#: The id of the command being processed in this context, or None.
command_request_id: ContextVar[Optional[str]] = ContextVar("jarvis_command_request_id", default=None)

#: The user's own words for the command in this context -- what was heard
#: (or typed) -- or None outside a command. What an action that reaches
#: another person is checked against (``backend.core.intent_audit``): a
#: recipient or a message the user never said was the model's, not theirs.
command_words: ContextVar[Optional[str]] = ContextVar("jarvis_command_words", default=None)

#: The exchange the command in this context follows on from (``role`` /
#: ``content`` turns, oldest first); empty when it starts a conversation.
command_conversation: ContextVar[Tuple[Mapping[str, Any], ...]] = ContextVar(
    "jarvis_command_conversation", default=())

#: Delivers one spoken line -- ``(text, source)`` -- to the client the command
#: came from, True once that client has it to play. None: the host speaks.
VoiceSink = Callable[[str, str], Awaitable[bool]]

#: Where the lines said for the command in this context are heard, or None.
command_voice: ContextVar[Optional[VoiceSink]] = ContextVar("jarvis_command_voice", default=None)
#: Does that voice report how each line ended (``voice_scope(reports_end=True)``)?
command_voice_reports: ContextVar[bool] = ContextVar("jarvis_command_voice_reports", default=False)

#: What a client declares (``subscribe``) when it plays JARVIS's voice itself.
VOICE_PLAYBACK_CAPABILITY = "voice_playback"

#: The reply text already said for the command in this context, sentence by
#: sentence as it was written (backend.core.speech_segments), or None outside
#: a command. The command's end reads it so a voiced reply is not said twice.
command_voiced: ContextVar[Optional[List[str]]] = ContextVar("jarvis_command_voiced", default=None)


#: What a client's message declares as its origin (``metadata.source``) when
#: the command was SPOKEN: the web app's voice path, and its resend of a voice
#: command it heard no answer for. A typed command declares "text_input".
SPOKEN_SOURCES = ("voice", "voice_fallback")

#: Message types that are spoken by definition.
SPOKEN_MESSAGE_TYPES = ("voice_command",)


@dataclass(frozen=True)
class CaptureDevice:
    """The microphone an utterance was captured on, as the audio daemon
    reports it. ``uid`` is the Core Audio device UID: stable across reboots
    and renames, where ``name`` is whatever the device calls itself (a
    Bluetooth headset names itself). ``transport`` is how it is attached
    (``built_in``, ``bluetooth``, ``continuity``, ``usb``, ...): its acoustic
    domain. Voiceprint evidence is keyed by :attr:`key`."""

    name: str = ""
    uid: str = ""
    transport: str = ""
    #: The raw tap's hardware rate (Hz; 0 when not said): a route's format
    #: changes what an embedding hears, so it is part of the microphone's profile.
    rate: int = 0

    @property
    def profile(self) -> str:
        """The microphone as a voiceprint is keyed by: its transport and a hash
        of its stable key and rate (a Bluetooth UID holds the device's hardware
        address, and this lands in logs). "" when the device has no key."""
        if not self.key:
            return ""
        digest = hashlib.sha256(f"{self.key}|{self.rate}".encode("utf-8")).hexdigest()[:PROFILE_HASH_CHARS]
        return f"{self.transport or 'unknown'}:{digest}"

    @property
    def key(self) -> str:
        """The UID; a device the daemon could not read a UID for is keyed by
        its name, marked as such so the two can never collide."""
        return self.uid or (f"name:{self.name}" if self.name else "")

    @classmethod
    def from_graph(cls, graph: Any) -> Optional["CaptureDevice"]:
        """From the daemon's status ``graph``; None when it names no input."""
        if not isinstance(graph, dict) or not graph.get("input_device"):
            return None
        rate = graph.get("raw_rate")
        return cls(name=str(graph.get("input_device") or ""), uid=str(graph.get("input_device_uid") or ""),
                   transport=str(graph.get("input_transport") or ""),
                   rate=int(round(rate)) if isinstance(rate, (int, float)) and not isinstance(rate, bool) else 0)

    def as_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "uid": self.uid, "transport": self.transport, "key": self.key,
                "rate": self.rate, "profile": self.profile}


#: Hex characters of a microphone profile's hash: an identifier's width, not a tunable.
PROFILE_HASH_CHARS = 12
#: Between a capture client and its microphone in a voiceprint channel.
CHANNEL_DEVICE_SEPARATOR = "@"


def voiceprint_channel(utterance: Any) -> str:
    """THE voiceprint channel of *utterance*: its capture client and the
    microphone it came through (``client@profile``) -- every template,
    calibration, impostor set and learned sample is keyed by it, so a
    microphone never enrolled is compared with nothing rather than with
    another microphone's print. The bare client when the microphone is not
    said (a typed command, an older client). "" without a client."""
    client = str(getattr(utterance, "client", "") or "") if utterance is not None else ""
    device = getattr(utterance, "device", None) if utterance is not None else None
    profile = str(getattr(device, "profile", "") or "") if device is not None else ""
    return f"{client}{CHANNEL_DEVICE_SEPARATOR}{profile}" if client and profile else client


def channel_client(channel: str) -> str:
    """The capture client of a voiceprint *channel* (itself when it names no microphone)."""
    return str(channel or "").split(CHANNEL_DEVICE_SEPARATOR, 1)[0]


def channel_selects(selected: str, channel: str) -> bool:
    """Whether *selected* names the voiceprint *channel*: exactly, or as a bare
    capture client meaning every microphone of it (what an operator's command
    names: ``enroll_voiceprint rollback --channel jarvis-audiod``)."""
    selected, channel = str(selected or ""), str(channel or "")
    if not selected:
        return False
    if selected == channel:
        return True
    return CHANNEL_DEVICE_SEPARATOR not in selected and channel_client(channel) == selected


@dataclass(frozen=True)
class Utterance:
    """Where a command came from, and the audio it was spoken as (if any)."""

    client: str
    audio: Optional[bytes] = None
    mime_type: str = ""
    #: The command was spoken (it carries audio, or its client says so),
    #: whether or not any audio of it arrived.
    spoken: bool = False
    #: How much of the audio is JARVIS's own voice coming back (the Mac audio
    #: daemon's coherent-power measure against Daniel's reference, 0..1), and
    #: the cut-off this microphone was calibrated to (``echo_calibration``).
    #: None: not measured (another client). At or above the cut-off the voice
    #: check is UNCERTAIN -- it is never a pass at a lower bar.
    contamination: Optional[float] = None
    contamination_cutoff: Optional[float] = None
    contamination_basis: str = ""
    #: The microphone the audio came through; None when the client does not say.
    device: Optional[CaptureDevice] = None
    #: The raw tap's samples (float32 LE) and rate, before level
    #: normalisation -- what liveness is measured on, as its evidence was
    #: (``pad_features.measure_turn``). None when the client sent only audio.
    #: Memory only, like ``audio``.
    raw: Optional[Tuple[bytes, int]] = field(default=None, repr=False)
    #: Where in ``audio`` the speaker was speaking, by the capture's own
    #: speech decisions: half-open (start, end) sample ranges of the WAV, in
    #: order (``jarvis-audiod`` ``voice_sample.voiced_spans``). () when it
    #: heard no voice in it; None when the client does not say.
    voiced_spans: Optional[Tuple[Tuple[int, int], ...]] = None
    #: The SAMPLE's speech against the room as the capture measured it when
    #: it was cut (``voice_sample.acoustics``; ``recognition.acoustic_metrics``
    #: numbers: snr_db, speech_rms_db, ambient_db, ...). Not the turn's
    #: (``acoustics``), which arrives with its end. {} when not said.
    sample_acoustics: Dict[str, Any] = field(default_factory=dict)
    #: The capture tap the audio came through when it is NOT the channel's
    #: enrollment tap: "processed" for a barge-in's onset (the echo-cancelled
    #: tap). The verifier then compares with that tap's shadow of the template
    #: (``backend.voice_unlock.tap_shadow``). "": the enrollment tap.
    tap: str = ""
    #: The command this utterance stopped while saying nothing but that the
    #: user was listening ("uh-huh" over JARVIS's voice: ``backend.voice.
    #: backchannel``). "": an utterance like any other. The turn it becomes
    #: goes on with what was cut instead of answering the acknowledgement.
    acknowledges: str = ""
    #: How sure the recogniser was of the words, word by word, and what else
    #: it nearly heard (``backend.voice.recognition.Recognition``, from the
    #: daemon's own decode). None: the client did not measure it.
    recognition: Any = None
    #: Taken WITHOUT its name being heard, on the addressee verdict's path
    #: (``voice.addressee``: ``open_question`` / ``vocative_phonetic``); "" for
    #: every other utterance. Only the owner may make such a turn, and it
    #: never teaches the voiceprint anything (``voice_gate``).
    rescued: str = ""
    #: That verdict's margin over its bar (0..1); a wake-like word with little
    #: margin carries doubt to what the turn does (``hearing_confirm.doubt_of``).
    rescue_margin: float = 0.0
    #: Was it said TO an assistant? False only for a turn the voice loop took
    #: without the wake word because a conversation was under way (its
    #: follow-up window waives the name, never the check of who spoke:
    #: ``voice_gate``). None: the client does not say -- speaking to it is
    #: itself the address (a page's push-to-talk).
    addressed: Optional[bool] = None
    #: A second listen to an unsure turn (``second_hearing.Hearing``), or None.
    second_hearing: Any = None
    #: That turn read in context and checked (``contextual_arbiter.Reading``), or None.
    contextual_reading: Any = None
    #: Why an unsure turn was hard to hear, as measured (``turn_clarity.Clarity``), or None.
    clarity: Any = None
    #: The voice loop's id of the turn ("" outside it), and its acoustics
    #: (``recognition.acoustic_metrics``: numbers only), for what is kept of
    #: how its hearing turned out (``hearing_outcomes``).
    turn_id: str = ""
    acoustics: Any = None

    @property
    def contaminated(self) -> bool:
        return (self.contamination is not None and self.contamination_cutoff is not None
                and self.contamination >= self.contamination_cutoff)

    def channel_note(self) -> str:
        """How this command reached JARVIS, for the brains that answer it --
        from the record itself, never assumed: said aloud and HEARD (through
        the microphone the daemon names, or the microphone of whatever sent
        the audio), or typed. 2026-11-25 13:19, "jarvis can you hear me" -- spoken,
        heard through the MacBook Pro Microphone -- was answered "I don't have
        a way to check your microphone ... I can only see your screen": nothing
        told the brain how the words had come to it, so it said what it could
        not know, and the opposite of what had just happened."""
        if not self.spoken:
            return ("How this request reached you: the user typed it; it was not spoken aloud, "
                    "so you did not hear it.")
        device = self.device
        # The microphone by the name the daemon reports; a client that sends
        # audio without naming its device (a web page) is said as such --
        # its connection id means nothing to the user.
        through = (f"through the microphone \"{device.name}\"" + (f" ({device.transport})" if device.transport else "")
                   if device is not None and device.name else
                   "through the microphone of the device they spoke into")
        line = (f"How this request reached you: the user said it aloud and you heard it {through}, "
                "and your speech recogniser turned it into the words you were given -- you can hear the user. "
                "A question about whether you hear them, or how, is answered from this.")
        if self.contaminated:
            line += " Some of that audio was your own voice coming back from the speakers."
        for doubt in (self.second_hearing, self.contextual_reading, self.clarity):
            if doubt is None:
                continue
            try:
                said = doubt.note()
            except Exception:  # noqa: BLE001 -- a turn never fails on its context
                said = ""
            if said:
                line += " " + said
        return line


#: The utterance the command in this context arrived as, or None.
command_utterance: ContextVar[Optional[Utterance]] = ContextVar("jarvis_command_utterance", default=None)


def channel_note() -> str:
    """:meth:`Utterance.channel_note` of the command in this context; "" when
    its channel is not on record (no claim is made about what is not known).
    NEVER raises."""
    try:
        utterance = command_utterance.get()
        return utterance.channel_note() if utterance is not None else ""
    except Exception:  # noqa: BLE001 -- a turn never fails on its context
        return ""


def decode_audio_payload(payload: Any) -> Optional[bytes]:
    """Audio bytes from a transport's payload: raw bytes, or base64 text
    (a ``data:`` URL prefix and missing padding tolerated). None if absent
    or undecodable."""
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload) or None
    if not isinstance(payload, str) or not payload.strip():
        return None
    text = payload.strip()
    if "," in text:
        text = text.split(",", 1)[1]
    text += "=" * (-len(text) % 4)
    try:
        return base64.b64decode(text, validate=False) or None
    except Exception:  # noqa: BLE001 -- not base64: no audio
        return None


def utterance_of(client: str, message: Mapping[str, Any]) -> Utterance:
    """The utterance a transport message carries (``audio_data`` / ``mime_type``)."""
    audio = decode_audio_payload(message.get("audio_data"))
    metadata = message.get("metadata")
    declared = str(metadata.get("source") or "") if isinstance(metadata, Mapping) else ""
    return Utterance(
        client=client,
        audio=audio,
        mime_type=str(message.get("mime_type") or ""),
        spoken=(audio is not None or declared in SPOKEN_SOURCES
                or str(message.get("type") or "") in SPOKEN_MESSAGE_TYPES),
    )


def conversation_window_s() -> float:
    """The conversation's own window (``JARVIS_CONVERSATION_IDLE_S``, 600):
    how long a silence may last and the exchange still be one conversation --
    so how long a question JARVIS asked stays open, and a paused task in mind.
    One reading for every part of JARVIS that waits on the user."""
    raw = (os.getenv("JARVIS_CONVERSATION_IDLE_S", "") or "").strip()
    if not raw:
        return 600.0
    try:
        return min(max(float(raw), 1.0), 86400.0)
    except ValueError:
        logger.warning("[CommandIdentity] invalid JARVIS_CONVERSATION_IDLE_S=%r; using 600", raw)
        return 600.0


def request_id_window() -> Tuple[float, int]:
    """How long a command's id keeps its meaning, and for how many ids at once
    (``JARVIS_DEDUP_WINDOW_SECONDS``, ``JARVIS_DEDUP_CACHE_MAX``): a resend
    within the window is the same command (the processor's dedupe), and a
    cancellation names a command within the same window. A typo is the
    default, logged."""
    def _read(name: str, default: Any, cast: Any, least: Any) -> Any:
        raw = (os.getenv(name, "") or "").strip()
        if not raw:
            return default
        try:
            value = cast(raw)
            if value >= least:
                return value
        except (TypeError, ValueError):
            pass
        logger.warning("[CommandIdentity] invalid %s=%r; using %r", name, raw, default)
        return default

    return (_read("JARVIS_DEDUP_WINDOW_SECONDS", 60.0, float, 0.0),
            _read("JARVIS_DEDUP_CACHE_MAX", 500, int, 1))


@contextmanager
def utterance_scope(utterance: Optional[Utterance]) -> Iterator[None]:
    """Run the enclosed processing as the command spoken as *utterance*."""
    token = command_utterance.set(utterance)
    try:
        yield
    finally:
        command_utterance.reset(token)


def request_id_of(message: Mapping[str, Any]) -> Optional[str]:
    """The id a client gave a command (``command_id``; ``request_id`` and the
    camel-case ``requestId`` are the other spellings in use), or None."""
    for key in ("command_id", "request_id", "requestId"):
        value = message.get(key)
        if value:
            return str(value)
    return None


@contextmanager
def command_scope(request_id: Optional[str]) -> Iterator[None]:
    """Run the enclosed processing as the command *request_id*."""
    token = command_request_id.set(request_id)
    try:
        yield
    finally:
        command_request_id.reset(token)


@contextmanager
def words_scope(words: Optional[str]) -> Iterator[None]:
    """Run the enclosed processing as the command the user said in *words*."""
    token = command_words.set(" ".join(str(words).split()) if words else None)
    try:
        yield
    finally:
        command_words.reset(token)


@contextmanager
def voice_scope(sink: Optional[VoiceSink], *, reports_end: bool = False) -> Iterator[None]:
    """Run the enclosed processing with its lines heard through *sink*
    (None: on the host's speakers).

    *reports_end*: this voice says how each line it was given ended -- said
    to its end, cut, or never played (``command_cancel.note_said`` /
    ``note_heard``). The command's kept reply then waits for that word
    (:func:`voice_reports_end`); a voice that never reports (a page that
    plays the reply it was sent) leaves the reply as written."""
    token = command_voice.set(sink)
    told = command_voice_reports.set(bool(reports_end) and sink is not None)
    try:
        yield
    finally:
        command_voice_reports.reset(told)
        command_voice.reset(token)


def voice_reports_end() -> bool:
    """Will the voice of the command in this context report how its reply
    ended? (No command, or a voice that does not: False.)"""
    return command_voice_reports.get()


@contextmanager
def voiced_scope() -> Iterator[List[str]]:
    """Record, for the enclosed command, the reply text voiced while it was written."""
    record: List[str] = []
    token = command_voiced.set(record)
    try:
        yield record
    finally:
        command_voiced.reset(token)


def note_voiced(text: str) -> None:
    """Record *text* as said for the command in this context (no command: nothing)."""
    record = command_voiced.get()
    if record is not None and text:
        record.append(text)


def in_command() -> bool:
    """Is a user's command being answered in this context? Its reply is then
    what is said (plus one acknowledgement when slow): a narrator that speaks
    for its own step -- "Let me check your calendar.", "Done." -- is a second
    voice over the answer, heard with nothing on screen (2026-10-15)."""
    return command_voiced.get() is not None


def voiced_covers(reply: str) -> bool:
    """Was *reply* already said, sentence by sentence, for this command?
    Compared by its words: spacing and the splitter's cuts do not matter."""
    record = command_voiced.get()
    if not record or not reply:
        return False
    return " ".join(" ".join(record).split()) == " ".join(reply.split())


@contextmanager
def conversation_scope(turns: Sequence[Mapping[str, Any]]) -> Iterator[None]:
    """Run the enclosed processing as a command following on from *turns*."""
    token = command_conversation.set(tuple(turns))
    try:
        yield
    finally:
        command_conversation.reset(token)


def conversation_text(turns: Optional[Sequence[Mapping[str, Any]]] = None) -> str:
    """The exchange as a prompt states it -- each turn as said, oldest first,
    one per line -- or "" when there is none. *turns* defaults to the
    conversation of the command being processed."""
    said = command_conversation.get() if turns is None else turns
    lines = []
    for turn in said:
        content = str(turn.get("content", "")).strip()
        if content:
            who = "User" if turn.get("role") == "user" else "JARVIS"
            lines.append(f"- {who}: {content}")
    return "\n".join(lines)


def conversation_preamble() -> str:
    """The conversation, introduced for a prompt that decides something about
    the command, or "" when the command starts a conversation."""
    said = conversation_text()
    if not said:
        return ""
    return ("The conversation so far, oldest first -- the request may follow on from it: "
            "a word pointing back, or a detail left out because it was already said "
            "(the day, the event, the message), means what the conversation said; a "
            "request complete on its own takes nothing from it:\n" + said + "\n\n")


def voiced_text() -> str:
    """The reply text said so far for the command in this context ("" when
    none, or outside a command) -- what the user actually heard of it."""
    return " ".join(" ".join(command_voiced.get() or ()).split())


__all__ = ["SPOKEN_MESSAGE_TYPES", "SPOKEN_SOURCES", "CaptureDevice", "Utterance", "VOICE_PLAYBACK_CAPABILITY",
           "CHANNEL_DEVICE_SEPARATOR", "PROFILE_HASH_CHARS", "channel_client", "channel_selects", "voiceprint_channel",
           "VoiceSink", "command_conversation", "command_request_id", "command_scope",
           "command_utterance", "command_voice", "command_voiced", "conversation_preamble",
           "conversation_scope", "conversation_text", "decode_audio_payload", "in_command",
           "note_voiced", "request_id_of", "request_id_window", "utterance_of",
           "utterance_scope", "voice_reports_end", "voice_scope", "voiced_covers", "voiced_scope", "voiced_text"]

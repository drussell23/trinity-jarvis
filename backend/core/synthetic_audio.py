"""
synthetic_audio - the only audio that may leave this machine: a sealed probe JARVIS makes itself (D-4.1).

The owner's voice is biometric. Before this, an ``input_audio`` part carrying
base64 microphone audio under ``data`` would have passed the paid seam's
scrub unread -- ``data`` is an opaque key (an image's bytes) -- and nothing
refused it. Now the seam (``voice_brain_lane.outbound``) refuses every audio
part that is not a :class:`SyntheticAudioProbe`, and every probe whose seal
does not hold.

A probe is unforgeable by construction, not by a flag:

* it takes NUMBERS only (how many beeps, how long, what pitch, what rate) and
  renders its own samples from them -- there is no way to hand it bytes, so
  no microphone buffer can become one;
* its duration is bounded (the caller's policy ``max_seconds``);
* its WAV is rendered again from its numbers and compared, byte for byte
  (by digest), every time it is checked and when it is put on the wire; a
  probe whose bytes were swapped, or whose numbers were changed after it
  was made, is refused;
* it cannot be changed after construction, copied, or pickled.

Raw microphone audio stays blocked at the seam until a separate, explicit
biometric opt-in is built. Every public function NEVER raises except where
it says so (a broken seal is an error, by design).
"""
from __future__ import annotations

import base64
import hashlib
import io
import math
import struct
import wave
from typing import Any, Dict, List


class SealBroken(RuntimeError):
    """A synthetic probe's bytes are not the ones its own numbers render."""


def _render(beeps: int, beep_ms: float, gap_ms: float, freq_hz: float, rate: int, level: float) -> bytes:
    """`beeps` sine bursts, `gap_ms` of silence around each, as 16-bit mono WAV."""
    beep_n, gap_n = int(round(beep_ms / 1000 * rate)), int(round(gap_ms / 1000 * rate))
    peak = int(level * 32767)
    frames: List[int] = [0] * gap_n
    for _ in range(beeps):
        frames += [int(peak * math.sin(2 * math.pi * freq_hz * i / rate)) for i in range(beep_n)]
        frames += [0] * gap_n
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{len(frames)}h", *frames))
    return buf.getvalue()


def seconds_of(beeps: int, beep_ms: float, gap_ms: float) -> float:
    """How long a probe of these numbers lasts."""
    return (beeps * beep_ms + (beeps + 1) * gap_ms) / 1000


class SyntheticAudioProbe:
    """A sealed, in-process-made tone probe: `beeps` bursts of `freq_hz`.
    Raises ``ValueError`` for numbers that do not make a bounded probe."""

    __slots__ = ("_beeps", "_beep_ms", "_gap_ms", "_freq_hz", "_rate", "_level", "_wav", "_digest")

    def __init__(self, *, beeps: int, beep_ms: float, gap_ms: float, freq_hz: float, rate: int, level: float,
                 max_seconds: float) -> None:
        if isinstance(beeps, bool) or not isinstance(beeps, int) or beeps < 1:
            raise ValueError("beeps is a whole number, at least 1")
        for name, v in (("beep_ms", beep_ms), ("gap_ms", gap_ms), ("freq_hz", freq_hz), ("level", level),
                        ("max_seconds", max_seconds)):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
                raise ValueError(f"{name} is a positive number")
        if isinstance(rate, bool) or not isinstance(rate, int) or rate < 8000:
            raise ValueError("rate is a whole sample rate, at least 8000")
        if level > 1 or freq_hz >= rate / 2:
            raise ValueError("level is at most 1 and freq_hz under the Nyquist limit")
        if seconds_of(beeps, beep_ms, gap_ms) > max_seconds:
            raise ValueError(f"a probe lasts at most {max_seconds} s")
        wav = _render(beeps, float(beep_ms), float(gap_ms), float(freq_hz), rate, float(level))
        for name, v in (("_beeps", beeps), ("_beep_ms", float(beep_ms)), ("_gap_ms", float(gap_ms)),
                        ("_freq_hz", float(freq_hz)), ("_rate", rate), ("_level", float(level)), ("_wav", wav),
                        ("_digest", hashlib.sha256(wav).hexdigest())):
            object.__setattr__(self, name, v)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        raise TypeError("a synthetic probe cannot be subclassed (its seal would be the subclass's to fake)")

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("a synthetic probe cannot be changed")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("a synthetic probe cannot be changed")

    def __reduce__(self) -> Any:
        raise TypeError("a synthetic probe cannot be copied or pickled")

    def __copy__(self) -> "SyntheticAudioProbe":
        raise TypeError("a synthetic probe cannot be copied")

    def __deepcopy__(self, memo: Any) -> "SyntheticAudioProbe":
        raise TypeError("a synthetic probe cannot be copied")

    def __repr__(self) -> str:
        return f"SyntheticAudioProbe(beeps={self._beeps}, {self.seconds:.2f} s)"

    @property
    def beeps(self) -> int:
        return self._beeps

    @property
    def seconds(self) -> float:
        return seconds_of(self._beeps, self._beep_ms, self._gap_ms)

    def holds(self) -> bool:
        """Is the seal whole: the bytes are the ones its numbers render? NEVER raises."""
        try:                                           # (a probe never built has no numbers: it does not hold)
            again = _render(self._beeps, self._beep_ms, self._gap_ms, self._freq_hz, self._rate, self._level)
            return again == self._wav and hashlib.sha256(again).hexdigest() == self._digest
        except Exception:  # noqa: BLE001 -- an unreadable probe does not hold
            return False

    def wire(self) -> Dict[str, str]:
        """The OpenAI-compatible ``input_audio`` value. Raises :class:`SealBroken`."""
        if not self.holds():
            raise SealBroken("a synthetic probe's bytes are not its own")
        return {"data": base64.b64encode(self._wav).decode("ascii"), "format": "wav"}

    def ceiling_text(self) -> str:
        """What its bytes weigh on the wire, for the seam's price ceiling."""
        return self.wire()["data"] if self.holds() else ""


#: Part types that carry audio, OpenAI-compatible and Anthropic-shaped.
_AUDIO_TYPES = frozenset({"input_audio", "audio"})
_AUDIO_KEYS = ("input_audio", "audio", "source")


def audio_parts(node: Any, found: List[Any]) -> List[Any]:
    """Every piece of audio in *node* as it would leave: the value of each
    audio part (whatever it holds), and every audio data URI string."""
    if isinstance(node, str):
        if node.lstrip()[:11].lower() == "data:audio/":
            found.append(node)
    elif type(node) is SyntheticAudioProbe:
        found.append(node)
    elif isinstance(node, list):
        for item in node:
            audio_parts(item, found)
    elif isinstance(node, dict):
        kind = node.get("type")
        if isinstance(kind, str) and kind in _AUDIO_TYPES:
            held = [node[k] for k in _AUDIO_KEYS if k in node]
            found.extend(held if held else [node])
            for k, v in node.items():
                if k not in _AUDIO_KEYS:
                    audio_parts(v, found)
        else:
            for k, v in node.items():
                if k in ("input_audio", "audio") and type(v) is not SyntheticAudioProbe:
                    found.append(v)              # an audio value outside a typed part is still audio
                else:
                    audio_parts(v, found)
    return found


def refusal(payload: Any) -> str:
    """Why *payload* may not leave because of its audio ("" when it may):
    only sealed synthetic probes, whole. NEVER raises."""
    try:
        for part in audio_parts(payload, []):
            if type(part) is not SyntheticAudioProbe:       # the exact type: no subclass, no look-alike
                return ("audio may leave only as JARVIS's own sealed synthetic probe; "
                        "microphone audio never leaves this machine")
            if not part.holds():
                return "a synthetic probe's seal is broken"
        return ""
    except Exception:  # noqa: BLE001 -- unreadable: refused
        return "the payload's audio could not be read"


def to_wire(node: Any) -> Any:
    """*node* with each sealed probe put in its wire form, after the seam has
    let it through (``voice_brain_lane.outbound``). Raises :class:`SealBroken`."""
    if type(node) is SyntheticAudioProbe:
        return node.wire()
    if isinstance(node, list):
        return [to_wire(item) for item in node]
    if isinstance(node, dict):
        return {k: to_wire(v) for k, v in node.items()}
    return node


__all__ = ["SealBroken", "SyntheticAudioProbe", "audio_parts", "refusal", "seconds_of", "to_wire"]

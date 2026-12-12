"""No test makes this machine speak or play sound.

2026-12-03: ``tests/battle_test/test_voice_follows_attachment.py`` called the
real ``safe_say`` with the operator at the desk, and the Mac said "the vision
floor raises" in a system voice -- twice in one afternoon of test runs. About
thirty modules start ``say`` or ``afplay`` themselves, so no fake at one seam
covers them. What they share is the process they start, and that is where
this stands: one ``sys.audit`` hook that refuses to start a program that
speaks or plays, BEFORE it starts, with :class:`RealSpeechError`. The test
that tried fails by name, even when the code under test swallowed the
refusal (the speech paths all do).

Sound a library makes inside this process (a PortAudio stream) starts no
program and is not seen here.
"""
from __future__ import annotations

import os
import shlex
import sys
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence

#: Programs that speak or play on the host's speakers, each with what it does.
SPEAKERS: Dict[str, str] = {
    "say": "speaks in a macOS system voice (or records one to a file)",
    "afplay": "plays a sound file on this Mac",
    "espeak": "speaks", "espeak-ng": "speaks", "spd-say": "speaks",
    "aplay": "plays a sound file", "paplay": "plays a sound file",
    "ffplay": "plays a sound file", "mpg123": "plays a sound file",
}
#: The shells whose ``-c`` script is read for one of them.
SHELLS = ("sh", "bash", "zsh", "dash")
#: The one thing ``say`` is asked that makes no sound: which voices are installed.
VOICE_LISTING = ["-v", "?"]


class RealSpeechError(PermissionError):
    """A test tried to start a program that speaks or plays on this machine."""


@dataclass(frozen=True)
class Spoken:
    program: str
    command: str
    test: str

    def said(self) -> str:
        return f"{self.program} ({self.command}) by {self.test or 'outside any test'}"


def _words(argv: Any) -> List[str]:
    if isinstance(argv, (str, bytes, os.PathLike)):
        return [os.fsdecode(argv)]
    try:
        return [os.fsdecode(a) for a in argv]
    except Exception:  # noqa: BLE001 -- what cannot be read as a command is not one
        return []


def speaker_in(argv: Any, speakers: Iterable[str] = SPEAKERS) -> str:
    """The speaking program *argv* would start, or "": the program itself, or
    one named in the script a shell is handed (``sh -c "say hi"``)."""
    words = _words(argv)
    if not words:
        return ""
    names = set(speakers)
    program = os.path.basename(words[0])
    if program in names:
        return "" if program == "say" and words[1:] == VOICE_LISTING else program
    if program in SHELLS and "-c" in words[1:-1]:
        try:
            script = shlex.split(words[words.index("-c") + 1])
        except ValueError:
            script = words[words.index("-c") + 1].split()
        return next((os.path.basename(w) for w in script if os.path.basename(w) in names), "")
    return ""


#: Audit event -> which of its arguments is the command.
_STARTS = {"subprocess.Popen": 1, "os.posix_spawn": 1, "os.exec": 1, "os.system": 0}


class Quiet:
    """The hook (module docstring). One per session; it cannot be removed, so
    it is switched with :attr:`armed`."""

    def __init__(self, speakers: Iterable[str] = SPEAKERS) -> None:
        self.speakers = tuple(speakers)
        self.armed = True
        self.current = ""
        self.tried: List[Spoken] = []
        self._installed = False

    def audit(self, event: str, args: Sequence[Any]) -> None:
        which = _STARTS.get(event)
        if which is None or not self.armed or len(args) <= which:
            return
        command = args[which]
        if event == "os.system":
            command = ["sh", "-c", os.fsdecode(command)]
        program = speaker_in(command, self.speakers)
        if not program:
            return
        self.tried.append(Spoken(program, " ".join(_words(command))[:160], self.current))
        raise RealSpeechError(
            f"a test may not make this machine speak or play sound: {program} was about to start "
            f"({' '.join(_words(command))[:160]}). Give the code a recorder in place of its voice.")

    def install(self) -> "Quiet":
        if not self._installed:
            sys.addaudithook(self.audit)
            self._installed = True
        return self

    def begin(self, test: str) -> int:
        self.current = test
        return len(self.tried)

    def end(self, mark: int) -> None:
        """Raises :class:`RealSpeechError` naming what the test tried to start."""
        self.current = ""
        mine = self.tried[mark:]
        if mine:
            raise RealSpeechError("this test tried to make the machine speak or play sound: "
                                  + "; ".join(dict.fromkeys(s.said() for s in mine)))

    def unowned(self) -> List[str]:
        """What was tried outside any test: a non-empty answer fails the session."""
        return list(dict.fromkeys(s.said() for s in self.tried if not s.test))


__all__ = ["Quiet", "RealSpeechError", "SHELLS", "SPEAKERS", "Spoken", "VOICE_LISTING", "speaker_in"]

"""
console_capture - start a voiceprint capture session from JARVIS's own terminal, with one key.

WHY
---
Voice learning (ACE, ``adaptive_enrollment``) can only learn from a command
whose liveness is confirmed, and liveness needs evidence through the
microphone: the owner's own live captures (``adversarial_capture``; their
synthetic replays bootstrap learning). That evidence used to need a second
terminal and ``enroll_voiceprint adversarial capture --kind genuine`` while
JARVIS ran; a boot whose learning waits for it now says so, and a key
starts it here.

WHY A KEY, AND NEVER A VOICE COMMAND
------------------------------------
The session decides what counts as "the owner, live". If speech could start
it, a recording of the owner could open a session and be recorded as live
evidence -- teaching the liveness check that a replay is a person. The key is
pressed at the keyboard of the terminal JARVIS runs in: the operator's
presence at the Mac, the same attestation as running the command in a
terminal there (the grant carries this terminal, ``controlling_tty``). The
samples are kept only by the operator's answer on that keyboard; nothing is
kept by default, by voice, or by a timeout.

HOW
---
One state machine, one session at a time (the grant file is the one live
operator session, whoever opened it):

* idle -- the calibration key opens a GENUINE session
  (``adversarial_capture.CaptureSession``, the CLI's own lifecycle). Each turn
  is then a sample, not a command; JARVIS says nothing meanwhile;
* capturing -- a worker renews the grant and narrates each sample taken or
  refused (``session_poll_s``); the same key stops it;
* confirming -- the keep and discard keys (held over the terminal's keys
  while asked) decide; keeping appends the evidence and re-derives the
  calibration, and the terminal says what the voiceprint can do now.

A replay session (recordings played into the microphone, naming what plays
them) stays the CLI's: it needs labels a key cannot give.

Configuration:
  JARVIS_CONSOLE_CAPTURE_KEY   the key (default "c"; empty: no key)
  JARVIS_CONSOLE_KEEP_KEY      keep the samples (default "y")
  JARVIS_CONSOLE_DISCARD_KEY   discard them (default "n")

Python 3.9+, ``from __future__ import annotations``. Every public function
NEVER raises.
"""
from __future__ import annotations

import enum
import logging
import os
import threading
from typing import Any, List, Optional

logger = logging.getLogger("JARVIS.ConsoleCapture")

#: The key layer this controller holds while a session runs or asks.
OWNER = "voice_calibration"


def _key(name: str, default: str) -> str:
    return (os.environ.get(name, default) or "").strip()[:1].lower()


def capture_key() -> str:
    return _key("JARVIS_CONSOLE_CAPTURE_KEY", "c")


def keep_key() -> str:
    return _key("JARVIS_CONSOLE_KEEP_KEY", "y")


def discard_key() -> str:
    return _key("JARVIS_CONSOLE_DISCARD_KEY", "n")


class State(str, enum.Enum):
    IDLE = "idle"
    STARTING = "starting"
    CAPTURING = "capturing"
    CONFIRMING = "confirming"
    FINISHING = "finishing"


def _poll() -> float:
    from backend.voice_unlock.adversarial_capture import session_poll_s
    return session_poll_s()


def _say(text: str, tone: str = "note") -> None:
    from backend.core.console_view import narrate
    narrate(text, tone)


class ConsoleCapture:
    """The calibration key's state machine (see the module doc)."""

    def __init__(self, *, channel: Optional[str] = None, tty: Optional[str] = None) -> None:
        self._lock = threading.Lock()
        self._state = State.IDLE
        self._session: Any = None
        self._stop = threading.Event()
        #: Set by abort(): a session still opening is discarded the moment it opens.
        self._aborted = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._channel = channel
        self._tty = tty
        self._opened_from = ""

    @property
    def state(self) -> State:
        return self._state

    # -- the key ---------------------------------------------------------------------------------
    def on_key(self) -> None:
        """The calibration key: open a session when idle, stop it when capturing."""
        from backend.core.console_view import key_origin
        with self._lock:
            state = self._state
            if state is State.IDLE:
                self._state = State.STARTING
                self._aborted.clear()
                # The terminal whose keyboard opened it: this process's own,
                # or one attached to it (its tty, as the press said).
                self._opened_from = key_origin()
        if state is State.IDLE:
            from backend.core.console_view import keys_changed
            keys_changed()
            self._spawn(self._open)
        elif state is State.CAPTURING:
            self._stop.set()
        elif state is State.CONFIRMING:
            _say(f"Press {keep_key()} to keep the samples or {discard_key()} to discard them.")

    def name(self) -> str:
        """What the footer calls the key now."""
        return "stop calibration" if self._state is State.CAPTURING else "calibrate voice"

    # -- the session -----------------------------------------------------------------------------
    def _spawn(self, target: Any) -> None:
        self._worker = threading.Thread(target=target, name="voice_calibration", daemon=True)
        self._worker.start()

    def _open(self) -> None:
        from backend.voice_unlock import adversarial_capture as ac
        from backend.voice_unlock.raw_tap_enrollment import controlling_tty

        try:
            channel = self._channel
            if channel is None:
                from backend.audio.mac_voice_loop import CLIENT
                channel = CLIENT
            tty = self._tty if self._tty is not None else (self._opened_from or controlling_tty())
            session = ac.CaptureSession.open(kind="genuine", channel=channel, tty=tty)
        except ac.CaptureRefused as exc:
            self._to(State.IDLE)
            _say(f"voice calibration not started: {exc}", "failed")
            return
        except Exception as exc:  # noqa: BLE001
            self._to(State.IDLE)
            logger.warning("[ConsoleCapture] session not opened: %s", exc, exc_info=True)
            _say(f"voice calibration not started: {type(exc).__name__}: {exc}", "failed")
            return
        if self._aborted.is_set():
            session.discard()
            self._to(State.IDLE)
            return
        self._session = session
        self._stop.clear()
        self._to(State.CAPTURING)
        _say(f"voice calibration: recording {ac.describe_labels(session.labels)} for {session.speaker}'s "
             f"voiceprint on {session.channel}. Talk to JARVIS as you normally would -- each turn is a sample, "
             f"not a command, and JARVIS stays quiet. Press {capture_key()} when you are done.", "command")
        self._capture()

    def _capture(self) -> None:
        session = self._session
        try:
            while not self._stop.is_set():
                for rec in session.progress():
                    if rec.get("text"):
                        _say(str(rec["text"]), "failed" if rec.get("event") == "failed" else "detail")
                    if rec.get("event") == "failed":
                        self._stop.set()
                if not session.renew():
                    session.discard()
                    self._end("voice calibration ended: its grant was withdrawn; nothing was kept.", "failed")
                    return
                self._stop.wait(_poll())
            if self._aborted.is_set():
                return                                 # abort() discards and says so
            for rec in session.progress():             # what arrived as it stopped
                if rec.get("text"):
                    _say(str(rec["text"]), "detail")
            session.close()
            rows = session.rows()
        except Exception as exc:  # noqa: BLE001 -- a fault keeps nothing
            logger.warning("[ConsoleCapture] session failed: %s", exc, exc_info=True)
            self._discard_quietly()
            self._end(f"voice calibration failed ({type(exc).__name__}: {exc}); nothing was kept.", "failed")
            return
        if not rows:
            session.discard()
            self._end("voice calibration: no sample was taken; nothing to keep.")
            return
        if self._claim(State.CAPTURING, State.CONFIRMING):     # abort() may have claimed it first
            self._ask(f"voice calibration: {len(rows)} sample(s) taken. Keep them as evidence that this is you, "
                      f"live?")

    def _ask(self, question: str) -> None:
        """Hold the keep and discard keys, and ask."""
        from backend.core.console_view import hold_keys
        hold_keys(OWNER, {keep_key(): (self.keep, "keep samples"), discard_key(): (self.discard, "discard samples")},
                  operator=True)
        _say(f"{question} Press {keep_key()} to keep, {discard_key()} to discard.", "command")

    def keep(self) -> None:
        """The operator's keep key (only while asked)."""
        if self._claim(State.CONFIRMING):
            self._spawn(self._keep)

    def discard(self) -> None:
        """The operator's discard key (only while asked)."""
        if self._claim(State.CONFIRMING):
            self._discard_quietly()
            self._end("voice calibration: discarded; nothing was kept.")

    def _keep(self) -> None:
        session = self._session
        try:
            n = len(session.rows())
            rec = session.keep()
        except Exception as exc:  # noqa: BLE001 -- the samples are still there: asked again
            logger.warning("[ConsoleCapture] not kept: %s", exc, exc_info=True)
            if self._claim(State.FINISHING, State.CONFIRMING):
                _say(f"voice calibration: not kept ({type(exc).__name__}: {exc}).", "failed")
                self._ask("The samples are still here.")
            return
        lines = [f"kept {n} sample(s) as ledger record {rec.get('seq')}"]
        lines += readiness_lines(session.speaker, session.channel)
        self._end("voice calibration done: " + "\n".join(lines), "done")

    def abort(self) -> None:
        """End whatever runs, keeping nothing (the process is stopping)."""
        self._aborted.set()
        self._stop.set()
        with self._lock:
            state = self._state
            if state in (State.CAPTURING, State.CONFIRMING):
                self._state = State.FINISHING
        if state in (State.CAPTURING, State.CONFIRMING):
            worker = self._worker
            if worker is not None and worker is not threading.current_thread():
                worker.join(timeout=max(1.0, 4 * _poll()))
            self._discard_quietly()
            self._end("voice calibration ended with JARVIS; nothing was kept.")

    # -- state -----------------------------------------------------------------------------------
    def _to(self, state: State) -> None:
        with self._lock:
            self._state = state
        self._changed()

    def _claim(self, expected: State, to: State = State.FINISHING) -> bool:
        """Move from *expected* to *to*, if nothing else moved it first."""
        with self._lock:
            if self._state is not expected:
                return False
            self._state = to
        self._changed()
        return True

    @staticmethod
    def _changed() -> None:
        """The key's name follows the state: attached terminals are told."""
        from backend.core.console_view import keys_changed
        keys_changed()

    def _discard_quietly(self) -> None:
        try:
            if self._session is not None:
                self._session.discard()
        except Exception:  # noqa: BLE001
            logger.debug("[ConsoleCapture] discard failed", exc_info=True)

    def _end(self, text: str, tone: str = "note") -> None:
        from backend.core.console_view import release_keys
        release_keys(OWNER)
        self._session = None
        self._to(State.IDLE)
        _say(text, tone)


def readiness_lines(speaker: str, channel: str) -> List[str]:
    """What the evidence recorded now lets the voiceprint do, as said after a
    session: the evidence per kind, then whether liveness can be judged for
    learning and for commands through this microphone (the calibration's own
    liveness record)."""
    from backend.voice_unlock.adversarial_capture import evidence_lines

    lines = list(evidence_lines(speaker, channel))
    try:
        from backend.voice_unlock.voiceprint_calibration import liveness_in_context
        live = liveness_in_context(speaker, channel) or {}
        physical = [k for k, m in (live.get("models") or {}).items() if (m or {}).get("derivable")]
        boot = [k for k, m in ((live.get("bootstrap") or {}).get("models") or {}).items() if (m or {}).get("derivable")]
        if physical:
            lines.append("liveness: confirmed for commands and learning through " + ", ".join(physical))
        elif boot:
            lines.append("liveness: confirmed for learning (synthetic replays) through " + ", ".join(boot)
                         + " -- voice learning can start; a replay session (CLI --kind replay) makes commands "
                           "confirmable too")
        else:
            why = [str((m or {}).get("why") or "") for m in ((live.get("bootstrap") or {}).get("models") or {}).values()]
            lines.append("liveness: not yet derivable" + (f" ({'; '.join(w for w in why if w)})" if any(why) else
                                                          " -- more samples are needed"))
    except Exception as exc:  # noqa: BLE001
        lines.append(f"liveness: not readable ({type(exc).__name__})")
    return lines


_CONTROLLER: Optional[ConsoleCapture] = None
_CONTROLLER_LOCK = threading.Lock()


def get_console_capture() -> ConsoleCapture:
    global _CONTROLLER
    with _CONTROLLER_LOCK:
        if _CONTROLLER is None:
            _CONTROLLER = ConsoleCapture()
        return _CONTROLLER


def _on_key() -> None:
    get_console_capture().on_key()


def _name() -> str:
    return get_console_capture().name()


def install() -> bool:
    """Answer the calibration key in this process's terminal: where the Mac's
    voice loop runs (its turns are what a session records). Idempotent.
    NEVER raises."""
    try:
        from backend.core.console_view import register_key
        register_key(capture_key, _on_key, _name, operator=True)
        return True
    except Exception:  # noqa: BLE001
        logger.debug("[ConsoleCapture] key not registered", exc_info=True)
        return False


def hint() -> str:
    """How to start a session from here, when this terminal answers the key; "" otherwise."""
    try:
        from backend.core.console_view import key_bindings, operator_keys_listening
        key = capture_key()
        if key and operator_keys_listening() and key_bindings().get(key) is _on_key:
            return f"press {key} in JARVIS's terminal"
    except Exception:  # noqa: BLE001
        pass
    return ""


def reset_for_tests() -> None:
    global _CONTROLLER
    with _CONTROLLER_LOCK:
        if _CONTROLLER is not None:
            _CONTROLLER.abort()
        _CONTROLLER = None


__all__ = ["ConsoleCapture", "OWNER", "State", "capture_key", "discard_key", "get_console_capture", "hint",
           "install", "keep_key", "readiness_lines", "reset_for_tests"]

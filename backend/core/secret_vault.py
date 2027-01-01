"""Secrets said aloud go no further than the field they are typed into.

When the user says a card number, a PIN, a social security number or a
verification code in a live turn, the cloud brain does not get it. Each one
is swapped, at the paid-call seam, for a placeholder this turn alone can
redeem -- ``[[secret:spoken_code:K7Q2...]]``, 128 random bits -- and kept
only in this turn's memory (``turn_scope``), wiped when the turn ends. It is
never written anywhere: not to the memory store, not to a log, not to a
trace. (No stored password, ever: the 7 August rule.)

The brain can still ask for it to be typed: it writes the placeholder into a
``type`` operation, and the hands put the real value in at the very last
step, the local field (:func:`for_local_entry`). Nowhere else turns a
placeholder back into the secret:

* **speech** says "your verification code", never the digits
  (:func:`speakable`, in ``safe_say``);
* **memory** keeps the same words (:func:`readable`, in ``voice_memory.scrub``);
* **anything that can send it away** -- an outbound message, an app that
  opens web, mail or message links (asked of macOS, not listed here) -- is
  refused the secret; so is a password field, which the hands never type into.

A placeholder that is not this turn's (written on a web page, remembered
from an earlier turn, made up) redeems nothing: the hands refuse it.

Everything sent out is read for secrets with this turn's held values as
known, so a secret that comes back in a later look at the window (the field
now holds it) is swapped for the same placeholder again.
"""
from __future__ import annotations

import base64
import contextvars
import logging
import re
import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

logger = logging.getLogger("JARVIS.SecretVault")

#: ``[[secret:<kind>:<26 base32 characters>]]`` -- a kind the speaker can be told, and 128 random bits.
TOKEN = re.compile(r"\[\[secret:([a-z_]+):([A-Z2-7]{26})\]\]")

#: What a placeholder is called when JARVIS says it or keeps it.
_PHRASES = {
    "spoken_code": "your code",
    "spoken_cvv": "your card's security code",
    "spoken_ssn": "your social security number",
    "spoken_bank_number": "your account number",
    "spoken_card_number": "your card number",
    "payment_card": "your card number",
    "spoken_password": "your password",
    "spoken_repeat": "that number",
}
_UNKNOWN_PHRASE = "the number you said"

#: The link schemes an app that can send text away answers for (macOS says which apps those are).
SEND_AWAY_SCHEMES = ("http", "https", "mailto", "sms", "imessage", "facetime", "tel")


class Unsanitized(RuntimeError):
    """A text could not be read for secrets, so nothing of it may leave."""


def same_secret(value: str) -> str:
    """What makes two sayings one secret: a number's digits ("4 3 9 1 8 2",
    "439182"), else the words in lower case -- the form the spoken-secret
    reader looks for repeats in."""
    digits = re.sub(r"\D", "", value or "")
    return digits if digits else " ".join((value or "").lower().split())


class SecretVault:
    """One turn's spoken secrets, by placeholder. RAM only."""

    def __init__(self) -> None:
        self._by_token: Dict[str, Tuple[str, str]] = {}
        self._by_key: Dict[str, str] = {}
        self._lock = threading.Lock()
        self.open = True

    def hold(self, kind: str, value: str) -> str:
        """This turn's placeholder for *value*: the one it already has for
        the same secret however it was said, else a new one."""
        key = same_secret(value)
        with self._lock:
            if not self.open:
                raise Unsanitized("the turn's vault is closed")
            token = self._by_key.get(key)
            if token is None:
                random = base64.b32encode(secrets.token_bytes(16)).decode("ascii").rstrip("=")
                token = f"[[secret:{kind}:{random}]]"
                self._by_token[token] = (kind, value)      # typed as it was first said
                self._by_key[key] = token
            return token

    def value(self, token: str) -> Optional[str]:
        with self._lock:
            held = self._by_token.get(token) if self.open else None
        return held[1] if held else None

    def values(self) -> FrozenSet[str]:
        """The held secrets in the form repeats are looked for in (:func:`same_secret`)."""
        with self._lock:
            return frozenset(self._by_key) if self.open else frozenset()

    def taint(self, pin: str, pid: Optional[int], window_id: Optional[int]) -> None:
        """A field now shows a secret this turn holds (the worker keeps it as
        *pin*). Where the field is outlives the turn -- the digits stay on the
        screen after it ends -- so it is kept by ``tainted_fields``, which
        holds no value; the value stays here, and is wiped with the turn."""
        from backend.core import tainted_fields
        tainted_fields.taint(pin, pid, window_id)

    def taints(self) -> Tuple[Tuple[str, Optional[int], Optional[int]], ...]:
        """The fields tainted now, by this turn or an earlier one."""
        from backend.core import tainted_fields
        return tuple((f.pin or "", f.pid, f.window_id) for f in tainted_fields.active())

    def kind_of(self, token: str) -> Optional[str]:
        with self._lock:
            held = self._by_token.get(token) if self.open else None
        return held[0] if held else None

    def wipe(self) -> None:
        """Forget every secret (Python cannot zero a string; nothing keeps a reference after this)."""
        with self._lock:
            self.open = False
            self._by_token.clear()
            self._by_key.clear()


_current: "contextvars.ContextVar[Optional[SecretVault]]" = contextvars.ContextVar("secret_vault", default=None)


@contextmanager
def turn_scope() -> Iterator[SecretVault]:
    """The vault for one turn: everything the turn starts sees it; wiped when it ends."""
    vault = SecretVault()
    reset = _current.set(vault)
    try:
        yield vault
    finally:
        vault.wipe()
        _current.reset(reset)


def current() -> Optional[SecretVault]:
    return _current.get()


# ---------------------------------------------------------------------------
# Going out
# ---------------------------------------------------------------------------

def known_values(*texts: str) -> FrozenSet[str]:
    """The secrets *texts* name, plus what this turn already holds: looked for wherever they are said again."""
    from backend.core.redaction import spoken_secrets

    found = set()
    for text in texts:
        found |= spoken_secrets.values(text)
    vault = current()
    return frozenset(found | (vault.values() if vault is not None else frozenset()))


def tokenized(text: str, known: FrozenSet[str] = frozenset()) -> str:
    """*text* as it may leave the machine: keys and tokens removed (the
    code tier), every spoken secret swapped for this turn's placeholder --
    or, with no turn to hold it (work nobody is waiting on), removed.
    Raises :class:`Unsanitized` when the text cannot be read."""
    if not isinstance(text, str) or not text:
        return text
    from backend.core.redaction import spoken_secrets
    from backend.core.redaction.egress_redactor import REDACTED, redact_text

    try:
        clean, report = redact_text(text)                   # the code tier: never typed for anyone
        if report.dropped:
            raise Unsanitized(report.reason or "the code tier dropped the text")
        found = spoken_secrets.spans(clean, known)
    except Unsanitized:
        raise
    except Exception as exc:  # noqa: BLE001 -- fail closed: unread text does not leave
        raise Unsanitized(f"{type(exc).__name__}: {exc}") from exc
    if not found:
        return clean
    vault = current()
    out, last = [], 0
    for span in found:
        out.append(clean[last:span.start])
        value = clean[span.start:span.end]
        out.append(vault.hold(span.kind, value) if vault is not None else REDACTED)
        last = span.end
    out.append(clean[last:])
    return "".join(out)


# ---------------------------------------------------------------------------
# Said, kept, shown
# ---------------------------------------------------------------------------

def speakable(text: str) -> str:
    """*text* with every placeholder said as what it is ("your verification
    code"), never as its value -- whether or not this turn holds it."""
    if not isinstance(text, str) or "[[secret:" not in text:
        return text
    return TOKEN.sub(lambda m: _PHRASES.get(m.group(1), _UNKNOWN_PHRASE), text)


#: What memory and the screen show is what speech says.
readable = speakable


def has_tokens(text: str) -> bool:
    return isinstance(text, str) and bool(TOKEN.search(text))


# ---------------------------------------------------------------------------
# The one place a placeholder becomes the secret: a local field
# ---------------------------------------------------------------------------

_handlers_lock = threading.Lock()
_handlers: Optional[Tuple[float, FrozenSet[str]]] = None


def _send_away_handlers() -> FrozenSet[str]:
    """Bundle ids of the apps registered to open web, mail and message links
    (LaunchServices), refreshed now and then: an installed browser counts."""
    global _handlers
    with _handlers_lock:
        if _handlers is not None and time.monotonic() - _handlers[0] < 300.0:
            return _handlers[1]
    found = set()
    from LaunchServices import LSCopyAllHandlersForURLScheme
    for scheme in SEND_AWAY_SCHEMES:
        for bundle in LSCopyAllHandlersForURLScheme(scheme) or ():
            found.add(str(bundle).lower())
    with _handlers_lock:
        _handlers = (time.monotonic(), frozenset(found))
    return _handlers[1]


def _bundle_of(app: str, pid: Optional[int]) -> Optional[str]:
    """The bundle id of the app typed into: by its pid, else by its name or
    bundle id among the apps running NOW (``running_apps``: AppKit's own list
    froze at its first answer in a process with no main run loop, so an app
    opened since was "not running")."""
    from backend.ghost_hands import running_apps

    if pid:
        found = running_apps.bundle_of(int(pid))
        if found:
            return found
    wanted = (app or "").strip().lower()
    for running in running_apps.running():
        names = {str(running.localizedName() or "").lower(), str(running.bundleIdentifier() or "").lower()}
        if wanted and wanted in names:
            return str(running.bundleIdentifier() or "").lower() or None
    return None


#: Fields no secret is typed into, whatever is approved: a password field, a
#: search field. (An address bar is never inside a page: see ``Entry``.)
_NEVER_SUBROLES = frozenset({"AXSecureTextField", "AXSearchField"})
_NEVER_ROLES = frozenset({"AXSearchField"})


@dataclass(frozen=True)
class Entry:
    """What may be done with a ``type`` whose text holds placeholders.

    * ``text`` -- the real text: type it now (into a local field, or a
      send-away app's field the user just confirmed);
    * ``ask`` -- the question to put to the user first ("Type your code into
      the Verification code field on bank.example in Safari?"): never the
      secret, never a placeholder;
    * ``refusal`` -- why it is never typed there, whatever is approved."""

    text: Optional[str] = None
    ask: str = ""
    refusal: str = ""
    destination: Tuple[Any, ...] = ()


def destination(app: str, pid: Optional[int], view: Dict[str, Any], field: Optional[Dict[str, Any]]) -> Tuple[Any, ...]:
    """What a confirmation is bound to: the app's process, its window, the
    page's origin (or the window's title where no page says one), and the
    field -- its kind, its label, its place in the page. A ``type`` is done
    only into the destination the user approved."""
    origin = _origin(str(view.get("url") or ""))
    field = field or {}
    return (pid or view.get("pid"), view.get("window_id"), origin or str(view.get("window") or ""),
            str(field.get("role") or field.get("kind") or ""), str(field.get("label") or ""),
            bool(field.get("in_page")))


def _origin(url: str) -> str:
    try:
        parts = urlparse(url)
    except ValueError:
        return ""
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""


def _redeem(text: str) -> Tuple[Optional[str], List[str]]:
    vault = current()
    kinds: List[str] = []
    missing: List[str] = []

    def one(match: "re.Match[str]") -> str:
        value = vault.value(match.group(0)) if vault is not None else None
        if value is None:
            missing.append(match.group(1))
            return ""
        kinds.append(match.group(1))
        return value
    real = TOKEN.sub(one, text)
    return (None if missing else real), kinds


def for_local_entry(text: str, *, app: str, pid: Optional[int] = None, outbound: bool = False,
                    field: Optional[Dict[str, Any]] = None, view: Optional[Dict[str, Any]] = None,
                    confirmed: Tuple[Any, ...] = ()) -> Entry:
    """Whether *text* (with this turn's placeholders) may be typed into
    *field* of *app*, and the real text when it may now. Blocking (asks
    macOS): call it off the event loop.

    Never typed, approved or not: into a password or search field, into an
    outbound message, into an app that cannot be identified, into a field of
    a send-away app that is not part of the page it shows (its address bar,
    its own search box), or a placeholder that is not this turn's. Typed
    into a field on this Mac that cannot send it away. Typed into a page's
    field in a send-away app only once the user has confirmed exactly that
    destination (*confirmed*, from :func:`destination`)."""
    if not has_tokens(text):
        return Entry(text=text)
    field = field or {}
    view = view or {}
    if field.get("secure") or str(field.get("subrole") or "") in _NEVER_SUBROLES \
            or str(field.get("role") or "") in _NEVER_ROLES:
        return Entry(refusal="that is a password or search field: a secret you said is never typed into one")
    if outbound:
        return Entry(refusal="a secret you said is never typed into a message: type it into the message yourself")
    real, kinds = _redeem(text)
    if real is None:
        return Entry(refusal="that is not a secret you said in this request (or it has been forgotten): "
                             "say it again to have it typed")
    try:
        bundle = _bundle_of(app, pid)
        handlers = _send_away_handlers()
    except Exception as exc:  # noqa: BLE001 -- unknown: refused
        return Entry(refusal=f"could not tell whether {app or 'that app'} sends text away ({type(exc).__name__})")
    if bundle is None:
        return Entry(refusal=f"could not tell which app {app or 'that'} is, so a secret is not typed into it")
    if bundle not in handlers:
        return Entry(text=real)
    if not field.get("in_page"):
        return Entry(refusal=(f"{app or bundle} can send text away, and that field is part of the app, not of the page "
                              "it shows (an address bar, its search box): a secret is never typed there"))
    here = destination(app, pid, view, field)
    if confirmed and confirmed == here:
        return Entry(text=real, destination=here)
    what = " and ".join(dict.fromkeys(_PHRASES.get(k, _UNKNOWN_PHRASE) for k in kinds))
    name = str(field.get("label") or field.get("kind") or "text")
    site = urlparse(here[2]).netloc if "://" in str(here[2]) else str(here[2])
    where = f" on {site}" if site else ""
    return Entry(ask=f"Type {what} into the {name} field{where} in {app}?", destination=here)


# ---------------------------------------------------------------------------
# What leaves in pixels
# ---------------------------------------------------------------------------

def frame_digest(image: Any) -> str:
    """The digest a picture is cleared under: of its bytes (base64 text and
    a ``data:`` URI are decoded first, an array's raw bytes are taken)."""
    import hashlib
    if isinstance(image, str):
        text = image.split(",", 1)[1] if image.startswith("data:") and "," in image else image
        try:
            data = base64.b64decode(text, validate=False)
        except (ValueError, TypeError):
            data = text.encode("utf-8", "replace")
    elif isinstance(image, (bytes, bytearray, memoryview)):
        data = bytes(image)
    else:
        tobytes = getattr(image, "tobytes", None)
        data = tobytes() if callable(tobytes) else repr(image).encode("utf-8", "replace")
        shape = getattr(image, "shape", None)
        data = repr(shape).encode() + data if shape is not None else data
    return hashlib.sha256(data).hexdigest()


def clear_frame(image: Any) -> None:
    """*image* may leave: masked for every tainted field when it was taken
    (``capture_mask``), or taken while none was (``tainted_fields``)."""
    from backend.core import tainted_fields
    tainted_fields.clear_frame(frame_digest(image))


def frame_is_cleared(image: Any) -> bool:
    """Whether *image* was cleared (:func:`clear_frame`)."""
    from backend.core import tainted_fields
    return tainted_fields.frame_cleared(frame_digest(image))


def carry_clearance(source: Any, derived: Any) -> None:
    """*derived* is *source* re-encoded or resized (the Mind's JPEG of a
    loop's PNG): cleared if *source* was."""
    from backend.core import tainted_fields
    if tainted_fields.frame_cleared(frame_digest(source)):
        tainted_fields.clear_frame(frame_digest(derived))


def frames_leave_unmasked(images: Optional[Iterable[Any]] = None) -> Optional[str]:
    """Why a screenshot may not leave the Mac now, or None when it may.

    A field this turn typed a secret into shows the digits: a picture taken
    while it does carries them in pixels, past every redaction of text. A
    picture may leave only when it was cleared: taken with every such field
    masked out of it (``backend.vision.capture_mask``: the field's live frame
    read just before and just after the capture, the union masked, in the
    picture's own pixels), or taken before any secret was typed. *images*
    (the pictures about to leave): each must be cleared. None given: any
    tainted turn withholds -- failing closed, never an unmasked frame.

    A field tainted by an EARLIER turn counts: the digits are still on the
    screen after that turn's vault is wiped (``tainted_fields``)."""
    from backend.core import tainted_fields
    if not tainted_fields.active():
        return None
    held = list(images) if images is not None else None
    if held and all(tainted_fields.frame_cleared(frame_digest(image)) for image in held):
        return None
    return ("a field this request typed a secret into may be on screen, and this screenshot could not be "
            "masked for it, so no screenshot is sent unmasked")


def _reset_for_tests() -> None:
    global _handlers
    with _handlers_lock:
        _handlers = None


__all__ = ["Entry", "SEND_AWAY_SCHEMES", "SecretVault", "TOKEN", "Unsanitized", "carry_clearance", "clear_frame",
           "current", "destination", "for_local_entry", "frame_digest", "frame_is_cleared", "frames_leave_unmasked", "has_tokens",
           "known_values", "readable", "same_secret", "speakable", "tokenized", "turn_scope"]

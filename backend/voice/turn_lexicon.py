"""
turn_lexicon - the words a speaker can still be in the middle of saying, kept current in the audio daemon.

WHY
---
The daemon ends a turn on sound: a voice-activity silence, Smart Turn's
reading of the audio, and the speaker's own learned pauses
(``JARVISAudio/TurnTiming.swift``). Sound alone split sentences in the live
session of 2026-11-17: a breath after "and" or "even though" ended the turn,
the fragment was answered, and the rest of the sentence came as a
continuation. What the words so far leave open -- a clause that needs its
main clause, a turn that ends on "and", "moving from", "the", "um" -- is
evidence too, and the daemon reads it from its own streaming transcript at
the moment it decides (``JARVISAudio/TurnClause.swift``).

WHAT
----
This module is the one place that vocabulary is assembled -- the language
data, never code: ``backend/config/turn_lexicon.json`` (or the file named by
``JARVIS_TURN_LEXICON_PATH``), with the assistants' names added to the words
a turn may begin with (``agent_registry``: "jarvis, even though..." still
begins with "even though"). Like the recogniser's context
(``backend.voice.asr_context``), it is sent to the daemon only when the
digest the daemon reports holding (``status.turn_lexicon.digest``) differs:
a daemon restart or a new connection gets it again, nothing polls.

Python 3.9+, ``from __future__ import annotations``. NEVER raises.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

logger = logging.getLogger("JARVIS.TurnLexicon")

SCHEMA = "turn_lexicon.1"
STRENGTHS = ("hold", "extend")
_DEFAULT = Path(__file__).resolve().parents[1] / "config" / "turn_lexicon.json"

Send = Callable[[Dict[str, Any], str], Awaitable[bool]]


def lexicon_path() -> Path:
    raw = (os.environ.get("JARVIS_TURN_LEXICON_PATH") or "").strip()
    return Path(raw).expanduser() if raw else _DEFAULT


def _phrase(text: Any) -> str:
    """A phrase as the daemon's transcript spells it: lower-case words."""
    words = re.findall(r"[a-z0-9']+", unicodedata.normalize("NFKC", str(text or "")).lower())
    return " ".join(words)


def _phrases(values: Any) -> List[str]:
    out: List[str] = []
    for value in values if isinstance(values, (list, tuple)) else ():
        p = _phrase(value)
        if p and p not in out:
            out.append(p)
    return out


def _agent_names() -> List[str]:
    try:
        from backend.voice.agent_registry import all_agents

        names: List[str] = []
        for spec in all_agents():
            names += [spec.display_name, *spec.wake_words]
        return _phrases(names)
    except Exception:  # noqa: BLE001 -- no registry: the file's leading words alone
        return []


def build(raw: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """The lexicon as the daemon takes it (``ClauseLexicon``), normalised and
    validated, or None when the file is missing or not one. Pure but for
    reading the file and the agent registry."""
    if raw is None:
        try:
            raw = json.loads(lexicon_path().read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("[TurnLexicon] %s not read: %s -- turns end on sound alone", lexicon_path(), exc)
            return None
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        logger.warning("[TurnLexicon] %s is not %s -- turns end on sound alone", lexicon_path(), SCHEMA)
        return None
    opener_strength = str(raw.get("opener_strength") or "extend")
    if opener_strength not in STRENGTHS:
        opener_strength = "extend"
    openers = []
    for entry in raw.get("openers") or ():
        if not isinstance(entry, dict) or not _phrase(entry.get("opens")):
            continue
        openers.append({"opens": _phrase(entry["opens"]), "resolved_by": _phrases(entry.get("resolved_by")),
                        "strength": opener_strength})
    heads = []
    for name, entry in (raw.get("dangling_heads") or {}).items():
        if not isinstance(entry, dict):
            continue
        strength = str(entry.get("strength") or "")
        words = _phrases(entry.get("words"))
        if strength in STRENGTHS and words:
            heads.append({"class": str(name), "strength": strength, "words": words})
    leading = _phrases([*(raw.get("leading") or ()), *_agent_names()])
    return {"schema": SCHEMA, "language": str(raw.get("language") or ""), "openers": openers,
            "dangling_heads": heads, "leading": leading}


def digest_of(lexicon: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(lexicon, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


class TurnLexiconSync:
    """Keeps the daemon holding the current lexicon (see the module notes)."""

    def __init__(self, send: Send, *, load: Callable[[], Optional[Dict[str, Any]]] = build) -> None:
        self._send = send
        self._load = load
        self.lexicon: Optional[Dict[str, Any]] = None
        self.digest: Optional[str] = None
        self.sends = 0

    def _current(self) -> Optional[Dict[str, Any]]:
        if self.lexicon is None:
            self.lexicon = self._load()
            self.digest = digest_of(self.lexicon) if self.lexicon is not None else None
        return self.lexicon

    async def handle(self, kind: str, payload: Dict[str, Any]) -> None:
        """One daemon frame: a status that holds another lexicon (or none)
        gets this one. NEVER raises."""
        try:
            if kind != "status":
                return
            held = payload.get("turn_lexicon")
            if not isinstance(held, dict):
                return                                     # an older daemon: it judges on sound alone
            lexicon = self._current()
            if lexicon is None or held.get("digest") == self.digest:
                return
            if await self._send(lexicon, str(self.digest)):
                self.sends += 1
                logger.info("[TurnLexicon] sent to the daemon (%s: %d openers, %d head classes)", self.digest,
                            len(lexicon["openers"]), len(lexicon["dangling_heads"]))
        except Exception:  # noqa: BLE001 -- a malformed frame never breaks the link
            logger.debug("[TurnLexicon] bad %s frame", kind, exc_info=True)


def install(link: Any) -> TurnLexiconSync:
    """Keep *link*'s daemon fed with the lexicon, on its status."""
    async def send(lexicon: Dict[str, Any], digest: str) -> bool:
        return bool(await link.set_turn_lexicon(lexicon, digest))

    sync = TurnLexiconSync(send)

    async def on_frame(f: Any) -> None:
        await sync.handle(f.type, f.payload)

    link.on("status", on_frame)
    return sync


__all__ = ["SCHEMA", "STRENGTHS", "TurnLexiconSync", "build", "digest_of", "install", "lexicon_path"]

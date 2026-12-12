"""
memory_extraction - facts found in what was said, when nobody is talking.

WHY
---
JARVIS kept every turn and knew almost nothing: a fact was written only when
the deep brain called ``remember_fact`` -- once in the first 81 turns, the
one time the user said "remember that". Where the user lives, what they are
working on and what they prefer were said, kept as turns, and never became
anything a later turn could stand on.

WHAT
----
One background task reads SETTLED conversations and asks a brain what in
them is worth keeping. Nothing here is on a turn's path:

* it runs only while no voice session is under way
  (``deferred_bootstrap.voice_idle``: the voice loop's own account), and a
  conversation is read only once it has been quiet for
  ``JARVIS_MEMORY_EXTRACT_QUIET_S`` -- a reply may still be cut back until
  then. It is told when a turn is kept and when the voice surface changes
  state (``voice_activity.on_change``); between those it waits on a timer it
  computed, never on a fixed sleep. A voice session that begins while a
  brain is answering ends the call: the turns stay pending.
* the brain is whichever can serve at the least cost
  (``voice_brain_lane.background_text``: the local brain when it is serving,
  else the fast brain's lane under its own decision and breaker). No model
  is named here.
* a conversation with nothing personal in it costs nothing: each turn is
  first read locally (:func:`memory_signal`) and one that only asks or
  commands is ``skipped_phatic`` without any call.
* calls are bounded: one per stretch of a conversation, at most
  ``JARVIS_MEMORY_EXTRACT_MAX_TURNS`` turns and
  ``JARVIS_MEMORY_EXTRACT_MAX_TOKENS_IN`` tokens each, at most
  ``JARVIS_MEMORY_EXTRACT_CALLS_PER_HOUR`` an hour.

WHAT LEAVES THE DEVICE
----------------------
Text the store already scrubbed. A turn a secret was taken out of is sent as
``[omitted_sensitive_turn]`` and nothing else; and the assembled payload
passes ``voice_memory.scrub`` once more, whole, before it is sent.

WHAT IS BELIEVED OF THE ANSWER
------------------------------
Nothing, until code has checked it (:func:`validate`): a known namespace, a
turn of THIS batch that was sent to be read, a confidence at or above
``JARVIS_MEMORY_EXTRACT_MIN_CONFIDENCE``, a date that is still ahead. A fact
is ``explicit`` only when the words it quotes, and its value, are in what
the user said in that turn -- the model's own label is not taken for it.
What is then kept, superseded or refused is the store's decision
(``voice_memory.commit_extraction``), made in one transaction against the
turns as they are at that moment.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections import Counter
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.core.settled_reader import (
    Brain, ProcessReader, SettledReader, VoiceBegan, env_number, env_switch,
)

logger = logging.getLogger(__name__)

OMITTED_TURN = "[omitted_sensitive_turn]"
#: The namespaces a found fact may be filed under.
NAMESPACES = ("profile", "preference", "project", "relationship", "schedule")
#: Facts filed here end by themselves: a trip, an appointment, a deadline.
TEMPORARY = "schedule"
_KEY = re.compile(r"^(?:%s)(?:\.[a-z][a-z0-9_]{0,31}){1,3}$" % "|".join(NAMESPACES))
CALLER = "memory-extract"


# ---------------------------------------------------------------------------
# Settings (env, read fresh; a bad value is the default)
# ---------------------------------------------------------------------------

_num = env_number


def enabled() -> bool:
    return env_switch("JARVIS_MEMORY_EXTRACT_ENABLED")


def quiet_s() -> float:
    """How long a conversation must have been settled before it is read."""
    return _num("JARVIS_MEMORY_EXTRACT_QUIET_S", 60.0, 0.0, 86400.0)


def idle_s() -> float:
    """The silence that ends a conversation (the command processor's own)."""
    return _num("JARVIS_CONVERSATION_IDLE_S", 600.0, 1.0, 86400.0)


def max_turns() -> int:
    return int(_num("JARVIS_MEMORY_EXTRACT_MAX_TURNS", 12, 1, 200))


def max_chars_in() -> int:
    """The input bound, said in tokens (about four characters each)."""
    return int(_num("JARVIS_MEMORY_EXTRACT_MAX_TOKENS_IN", 1500, 100, 100000)) * 4


def turn_chars() -> int:
    return int(_num("JARVIS_MEMORY_EXTRACT_TURN_CHARS", 600, 40, 20000))


def context_turns() -> int:
    return int(_num("JARVIS_MEMORY_EXTRACT_CONTEXT_TURNS", 2, 0, 50))


def max_tokens_out() -> int:
    return int(_num("JARVIS_MEMORY_EXTRACT_MAX_TOKENS_OUT", 700, 50, 8000))


def min_confidence() -> float:
    return _num("JARVIS_MEMORY_EXTRACT_MIN_CONFIDENCE", 0.7, 0.0, 1.0)


def facts_shown() -> int:
    return int(_num("JARVIS_MEMORY_EXTRACT_FACTS_SHOWN", 60, 0, 1000))


def max_facts() -> int:
    return int(_num("JARVIS_MEMORY_EXTRACT_MAX_FACTS", 24, 1, 500))


def calls_per_hour() -> int:
    return int(_num("JARVIS_MEMORY_EXTRACT_CALLS_PER_HOUR", 30, 0, 100000))


def retry_first_s() -> float:
    return _num("JARVIS_MEMORY_EXTRACT_RETRY_FIRST_S", 30.0, 0.01, 86400.0)


def retry_most_s() -> float:
    return _num("JARVIS_MEMORY_EXTRACT_RETRY_MAX_S", 3600.0, 0.01, 7 * 86400.0)


def schedule_ttl_s() -> float:
    """How long a temporary fact stands when nothing said when it ends."""
    return _num("JARVIS_MEMORY_SCHEDULE_TTL_DAYS", 30.0, 0.01, 3650.0) * 86400.0


# ---------------------------------------------------------------------------
# The local pre-filter: does the user say anything about themselves here?
# ---------------------------------------------------------------------------

_WORDS = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
_SUBJECTS = frozenset({"i", "we", "i'm", "im", "i've", "ive", "i'd", "i'll", "we're", "we've", "we'll", "we'd"})
#: A subject straight after one of these is being ASKED about, not stated:
#: "can I", "do we", "should I", "what do I".
_INVERTERS = frozenset({"can", "could", "do", "does", "did", "should", "would", "will", "shall", "may", "might",
                        "must", "am", "are", "were", "was", "have", "has", "had"})
_POSSESSIVES = frozenset({"my", "our"})
_STATES = frozenset({"is", "are", "was", "were", "has", "have", "will", "starts", "ends", "leaves", "lands"})
#: Words that give or change a standing instruction about the user.
_TELLS = frozenset({"remember", "call", "prefer", "always", "never", "favorite", "favourite"})


def memory_signal(request: str) -> bool:
    """Does what the user SAID tell something about them -- a statement in
    the first person ("I moved to Lisbon", "we're launching in May"), a
    thing of theirs said to be so ("my flight is on Friday"), or an
    instruction about themselves ("call me Dee", "I prefer metric")?

    A question or a command about their things is not one ("what's on my
    calendar", "open my email", "can I get a timer"): those are what a
    conversation with an assistant mostly is, and they hold nothing to keep.
    This is a filter in front of a brain, not a judge: when it is unsure
    the turn is read."""
    words = _WORDS.findall((request or "").lower())
    for i, word in enumerate(words):
        before = words[i - 1] if i else ""
        if word in _SUBJECTS and before not in _INVERTERS:
            if word in ("i", "we") and i + 1 >= len(words):
                continue                                 # "... and I" -- nothing is said of them
            return True
        if word in _POSSESSIVES and any(w in _STATES or w.endswith("'s") for w in words[i + 1:i + 6]):
            return True
        if word in _TELLS and (word != "call" or (i + 1 < len(words) and words[i + 1] in ("me", "us"))):
            return True
    return False


# ---------------------------------------------------------------------------
# What is sent
# ---------------------------------------------------------------------------

_SYSTEM = """You read a finished conversation between a user and their assistant JARVIS and list what it
tells about the USER that is worth knowing in a later conversation. You never answer the conversation.

Reply with ONE JSON object and nothing else:
{"facts": [{"op": "set" | "retract", "key": "...", "value": "...", "statement": "...",
            "source": "explicit" | "inferred", "confidence": 0.0-1.0, "source_turn_id": <id>,
            "evidence": "...", "expires_at": "YYYY-MM-DD" | null, "replaces": <fact id> | null}]}

Rules:
- Only facts about the user: who they are, what they prefer, what they work on, who matters to them,
  what is coming up for them. Not what JARVIS did, not what was asked, not general knowledge.
- key: lowercase, dotted, starting with one of: profile. preference. project. relationship. schedule.
  If a KNOWN FACT already uses a key for the same thing, use that exact key.
- op "set" gives the value that is true now (it replaces the old value of that key).
  op "retract" ends a key the user says is no longer true and gives no value.
- source "explicit": the user said it in so many words in that turn; copy those words into "evidence".
  Anything you work out from context is "inferred".
- source_turn_id: the id of the turn marked (read) that it comes from. Never a turn marked (context).
- schedule.* facts end: give expires_at (the day after it is over) whenever a date is known.
- "replaces": the id of a KNOWN FACT with no key that this fact makes out of date, else null.
- Never output a password, code, PIN, card or account number.
- If nothing is worth keeping, reply {"facts": []}."""


def _known_lines(known: Sequence[Mapping[str, Any]]) -> List[str]:
    lines = []
    for fact in known:
        if fact.get("key"):
            lines.append(f'- [fact {fact["id"]}] {fact["key"]} = "{fact["value"]}" ({fact["source"]})')
        else:
            lines.append(f'- [fact {fact["id"]}] (no key) "{fact["text"]}" ({fact["source"]})')
    return lines or ["- (none yet)"]


def payload(batch: Sequence[Mapping[str, Any]], minable: Sequence[int], known: Sequence[Mapping[str, Any]],
            *, now: Optional[float] = None) -> List[Dict[str, Any]]:
    """The messages for one batch: the standing instructions, then the
    facts that stand and the turns, oldest first. A turn a secret was taken
    out of is one placeholder line; one to be read is marked (read), the
    rest (context)."""
    from backend.core.voice_memory import OMITTED

    def day(at: float) -> str:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))

    lines = [f"Now: {day(now or time.time())}", "", "KNOWN FACTS (still true unless this conversation says otherwise):",
             *_known_lines(known), "", "CONVERSATION (oldest first):"]
    for turn in batch:
        if turn["part"] == OMITTED:
            lines.append(f"[turn {turn['id']}] {OMITTED_TURN}")
            continue
        mark = "read" if turn["id"] in minable else "context"
        lines.append(f"[turn {turn['id']}] ({mark}) {day(turn['at'])}")
        lines.append(f"  user: {' '.join(turn['request'].split())}")
        if turn.get("did"):
            lines.append(f"  JARVIS did: {', '.join(turn['did'])}")
        if turn["reply"].strip():
            cut = " (the user cut this off)" if turn.get("interrupted") else ""
            lines.append(f"  JARVIS{cut}: {' '.join(turn['reply'].split())}")
    return [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": "\n".join(lines)}]


def scrubbed(messages: Sequence[Mapping[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """*messages* through the one scrubber, whole: the last thing done
    before anything leaves the device. The turns were scrubbed as they were
    kept; this reads them TOGETHER, so a secret one turn named and another
    only repeated goes from both. How many secrets that took out."""
    from backend.core.voice_memory import scrub, secret_values

    named = secret_values(*(str(m.get("content") or "") for m in messages if m.get("role") != "system"))
    out, found = [], 0
    for message in messages:
        if message.get("role") == "system":
            out.append(dict(message))
            continue
        clean, n = scrub(str(message.get("content") or ""), named)
        found += n
        out.append({**message, "content": clean})
    return out, found


def _scrubbed_payload(turns: Sequence[Mapping[str, Any]], minable: Sequence[int],
                      known: Sequence[Mapping[str, Any]], now: float) -> Tuple[List[Dict[str, Any]], int]:
    """What is asked about *turns*, scrubbed: one call, for the worker a pass hands it to."""
    return scrubbed(payload(turns, minable, known, now=now))


# ---------------------------------------------------------------------------
# What is believed of the answer
# ---------------------------------------------------------------------------

class Malformed(ValueError):
    """The brain's answer is not the JSON object it was asked for."""


def parse(text: str, field: str = "facts") -> List[Any]:
    """The candidates in a brain's answer: the list under *field* of the one
    JSON object it was asked for (the facts, by default). Raises
    :class:`Malformed`."""
    raw = (text or "").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise Malformed("no JSON object in the answer")
    try:
        answer = json.loads(raw[start:end + 1])
    except ValueError as exc:
        raise Malformed(f"not JSON: {exc}") from exc
    found = answer.get(field) if isinstance(answer, dict) else None
    if not isinstance(found, list):
        raise Malformed(f'no "{field}" list in the answer')
    return found


def _said(text: str) -> List[str]:
    return _WORDS.findall((text or "").lower())


def _within(needle: Sequence[str], hay: Sequence[str]) -> bool:
    n = len(needle)
    return bool(n) and any(list(hay[i:i + n]) == list(needle) for i in range(len(hay) - n + 1))


def _says(value: str, words: Sequence[str]) -> bool:
    """Do *words* say *value*? Every word of the value is among them -- its
    numbers excepted when it has words too: "the fifth of December" is
    written "2026-12-05", and that is the same day, not another value. A
    value that is ONLY a number must be there as it is (34 is not 43)."""
    said = _said(value)
    named = [word for word in said if not word.isdigit()]
    return bool(said) and all(word in words for word in (named or said))


def validate(candidates: Sequence[Any], batch: Sequence[Mapping[str, Any]], minable: Sequence[int],
             known: Sequence[Mapping[str, Any]], *, now: Optional[float] = None) -> Tuple[List[Dict[str, Any]], Counter]:
    """The candidates code will stand behind, and why each other one was
    dropped. Nothing a model wrote is taken on its word:

    * the key is in a known namespace and well formed;
    * ``source_turn_id`` is a turn of THIS batch that was sent to be read;
    * the confidence is a number at or above the threshold;
    * ``explicit`` holds only if the quoted evidence AND the value are in
      what the user said in that turn -- otherwise the fact is ``inferred``;
    * a date is still ahead (a temporary fact with none gets the default
      term), and nothing in the fact is what the scrubber would take out."""
    from backend.core.voice_memory import EXPLICIT, INFERRED, parse_when, scrub

    now = now or time.time()
    requests = {int(t["id"]): _said(t["request"]) for t in batch if int(t["id"]) in minable}
    keyless = {int(f["id"]) for f in known if not f.get("key")}
    kept: Dict[str, Dict[str, Any]] = {}
    dropped: Counter = Counter()
    for raw in list(candidates)[: max_facts() * 4]:
        if not isinstance(raw, dict):
            dropped["not_an_object"] += 1
            continue
        op = str(raw.get("op") or "set").strip().lower()
        key = str(raw.get("key") or "").strip().lower()
        if op not in ("set", "retract"):
            dropped["unknown_op"] += 1
            continue
        if not _KEY.match(key):
            dropped["bad_key"] += 1
            continue
        named = raw.get("source_turn_id")
        if isinstance(named, int) and not isinstance(named, bool):
            turn_id = named
        else:
            turn_id = int(named) if isinstance(named, str) and named.strip().isdigit() else -1
        if turn_id not in requests:
            dropped["not_from_a_read_turn"] += 1
            continue
        confidence = raw.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0.0 <= confidence <= 1.0:
            dropped["bad_confidence"] += 1
            continue
        if confidence < min_confidence():
            dropped["low_confidence"] += 1
            continue
        value = " ".join(str(raw.get("value") or "").split())[:200]
        if op == "set" and not value:
            dropped["no_value"] += 1
            continue
        evidence = _said(str(raw.get("evidence") or ""))
        said = requests[turn_id]
        grounded = len(evidence) >= 2 and _within(evidence, said) and (op == "retract" or _says(value, said))
        source = EXPLICIT if str(raw.get("source") or "").strip().lower() == EXPLICIT and grounded else INFERRED
        expires = None
        if raw.get("expires_at") not in (None, "", "null"):
            when = raw.get("expires_at")
            expires = float(when) if isinstance(when, (int, float)) and not isinstance(when, bool) else parse_when(when)
            if expires is None:
                dropped["bad_date"] += 1
                continue
            if expires <= now:
                dropped["already_over"] += 1
                continue
        if op == "set" and expires is None and key.split(".", 1)[0] == TEMPORARY:
            expires = now + schedule_ttl_s()
        statement = " ".join(str(raw.get("statement") or "").split())[:240]
        if not statement or not _says(value, _said(statement)):
            # What is kept to be recalled says the value: a sentence that
            # does not is the model's own, and the plain pair stands instead.
            statement = f"{key.replace('.', ' ').replace('_', ' ')}: {value}"
        if op == "set" and (scrub(value)[1] or scrub(statement)[1]):
            dropped["holds_a_secret"] += 1
            continue
        replaces = raw.get("replaces")
        replaces = int(replaces) if isinstance(replaces, int) and not isinstance(replaces, bool) \
            and replaces in keyless else None
        kept[key] = {"op": op, "key": key, "value": value, "text": statement, "source": source,
                     "confidence": float(confidence), "source_turn_id": turn_id, "expires_at": expires,
                     "replaces": replaces}                # a key said twice in one batch: the later stands
    facts = list(kept.values())
    if len(facts) > max_facts():
        dropped["over_the_cap"] += len(facts) - max_facts()
        facts = facts[:max_facts()]
    return facts, dropped


# ---------------------------------------------------------------------------
# The task
# ---------------------------------------------------------------------------

class FactExtractor(SettledReader):
    """Reads settled conversations for facts, one batch at a time (its
    scheduling: :class:`settled_reader.SettledReader`)."""

    CALLER = CALLER
    LABEL = "[MemoryExtraction]"

    def calls_per_hour(self) -> int:
        return calls_per_hour()

    def retry_first_s(self) -> float:
        return retry_first_s()

    def retry_most_s(self) -> float:
        return retry_most_s()

    def max_tokens_out(self) -> int:
        return max_tokens_out()

    def quiet_s(self) -> float:
        return quiet_s()

    async def step(self) -> Tuple[str, Optional[float]]:
        """Read one batch. What it came to, and when to look again (an
        absolute time; None: when told). Never raises but for cancellation."""
        from backend.core import voice_brain_lane as lane
        from backend.core import voice_memory as vm

        now = self._clock()
        if not enabled() or not vm.enabled():
            return "off", None
        held = self.held_back(now)
        if held is not None:
            return held
        memory = self.memory()
        batch = await memory.extraction_batch(quiet_s=quiet_s(), idle_s=idle_s(), max_turns=max_turns(),
                                              max_chars=max_chars_in(), turn_chars=turn_chars(),
                                              context_turns=context_turns(), now=now)
        turns = batch["turns"]
        if not turns:
            return "nothing", batch.get("due_at")
        # What needs no brain is settled first: a turn a secret was taken out
        # of, and a turn that says nothing about the user.
        marks: List[Tuple[int, int, str, str]] = []
        minable: List[int] = []
        for turn in turns:
            if turn["part"] == vm.OMITTED and turn["ledger"] != vm.BLOCKED_SECRET:
                marks.append((turn["id"], turn["revision"], vm.BLOCKED_SECRET, "a secret was taken out of it"))
            elif turn["part"] == vm.MINABLE:
                if memory_signal(turn["request"]):
                    minable.append(turn["id"])
                else:
                    marks.append((turn["id"], turn["revision"], vm.SKIPPED_PHATIC, "nothing said about the user"))
        await memory.mark_extractions(marks, now=now)
        if not minable:
            return "skipped", now                        # nothing to ask: the next batch at once
        wait_until = self._over_budget(now)
        if wait_until is not None:
            self.last = {"over_budget_until": wait_until}
            return "over_budget", wait_until
        snapshot = {int(t["id"]): int(t["revision"]) for t in turns}
        known = await memory.active_facts(facts_shown(), now=now)
        # Off the loop, as every reading of a batch's text is (the loop is the
        # voice's): the secrets are taken out of ALL of it, in pure Python.
        messages, taken_out = await self.off_loop(_scrubbed_payload, turns, minable, known, now)
        if taken_out:
            logger.warning("[MemoryExtraction] %d secret(s) taken out of a payload at the last check: the turns "
                           "they were in were kept before the scrubber knew them", taken_out)
        try:
            text, served_by = await self.ask_unless_voice(messages, at=now)
        except VoiceBegan:
            return "preempted", None                     # told when the voice surface is idle again
        except lane.BrainFault as fault:
            if fault.kind in lane.STANDING_FAULTS:
                return self.standing_fault(fault, at=now)  # not an attempt at these turns
            again = await memory.fail_extraction(snapshot, minable, f"{fault.kind}: {fault.detail}",
                                                 first_s=retry_first_s(), most_s=retry_most_s(), now=self._clock())
            self.last = {"failed": fault.kind}
            return "failed", again
        self.answered()
        try:
            candidates = parse(text)
        except Malformed as exc:
            again = await memory.fail_extraction(snapshot, minable, f"malformed: {exc}",
                                                 first_s=retry_first_s(), most_s=retry_most_s(), now=self._clock())
            self.last = {"failed": "malformed"}
            return "failed", again
        facts, dropped = await self.off_loop(validate, candidates, turns, minable, known, now=self._clock())
        outcome = await memory.commit_extraction(snapshot, minable, facts, served_by=served_by, now=self._clock())
        self.last = {"served_by": served_by, "turns": len(minable), "candidates": len(candidates),
                     "dropped": dict(dropped), **outcome}
        if outcome["stale"]:
            # A turn changed while the brain was answering: nothing was
            # written, and the turns are read again as they now are.
            logger.info("[MemoryExtraction] turn(s) %s changed while they were being read: nothing kept of that "
                        "reading", outcome["stale"])
            return "stale", self._clock()
        logger.info("[MemoryExtraction] %d turn(s) read by %s: %d fact(s) added, %d superseded, %d retracted, "
                    "%d unchanged; %d refused (an explicit fact stands), %d dropped %s",
                    len(minable), served_by, outcome["added"], outcome["superseded"], outcome["retracted"],
                    outcome["unchanged"], outcome["explicit_stands"], sum(dropped.values()), dict(dropped) or "")
        return "extracted", self._clock()


# ---------------------------------------------------------------------------
# The process's extractor
# ---------------------------------------------------------------------------

_PROCESS = ProcessReader(FactExtractor, enabled)


def wake() -> None:
    """A turn was kept: make sure the process's extractor is running on
    this loop, and tell it. Called from where every exchange is recorded;
    costs nothing when extraction is switched off. Never raises."""
    _PROCESS.wake()


def get_extractor() -> Optional[FactExtractor]:
    reader = _PROCESS.reader
    return reader if isinstance(reader, FactExtractor) else None


async def close_extractor() -> None:
    """End the process's extractor, if one runs (before the memory closes)."""
    await _PROCESS.close()


__all__ = ["Brain", "CALLER", "FactExtractor", "Malformed", "NAMESPACES", "OMITTED_TURN", "close_extractor", "enabled",
           "get_extractor", "memory_signal", "parse", "payload", "scrubbed", "validate", "wake"]

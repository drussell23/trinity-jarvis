"""How a brain's prompt is laid out, so that what does not change is sent
first and is read from the provider's prompt cache.

A provider caches a prompt's PREFIX: the tools, then the system text, up to a
marked point. One byte that changes ahead of that point makes everything after
it new. So every brain's prompt (the fast brain, the hands, the planner) is
three tiers, in this order, and nothing that changes from one call to the
next may stand ahead of a tier that does not:

1. **core** -- who the model is and what it can do: static text, and the
   tools in their canonical form (:func:`canonical`). First cache point.
2. **session** -- what stands for a while: the facts that stand about the
   user, in an order that changes only when a fact does. Second cache point.
3. **tail** -- the clock, the desktop, what was recalled for these words,
   notes of the turn. After every cache point; never cached.

A builder states its tiers (:func:`compose`); the lane that sends the prompt
asks where they end (:func:`declared`) and marks them there, each only when
its reuse has been seen and the provider can cache a prefix that size
(``dw_cache_economics``). Nothing here is guessed from two prompts that
happen to agree: before this, the stable front was LEARNED by comparing a
prompt with the one before it, which took three or four calls of every
process to find (2026-11-23: five of nine fast-brain calls after each boot
read nothing from cache), ran into the clock when two calls shared a minute,
and could never see a second tier.

The text is byte-identical however it is marked: :func:`compose` returns a
plain string. What it keeps is only the stable fronts it was told of, so
that the lane can recognise them -- bounded, least recently used first out.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

#: What stands between two tiers. It belongs to the LATER tier's block, so a
#: tier's bytes do not depend on whether anything follows it.
SEPARATOR = "\n\n"

_fronts: "OrderedDict[str, None]" = OrderedDict()
_lock = threading.Lock()


def kept() -> int:
    """How many stable fronts are remembered (``JARVIS_PROMPT_LAYOUT_KEPT``):
    one or two for each kind of prompt in use, and one more each time the
    facts that stand about the user change."""
    try:
        return max(4, int(os.environ.get("JARVIS_PROMPT_LAYOUT_KEPT", "32")))
    except (TypeError, ValueError):
        return 32


def _remember(front: str) -> None:
    with _lock:
        _fronts.pop(front, None)
        _fronts[front] = None
        while len(_fronts) > kept():
            _fronts.popitem(last=False)


def compose(core: str, session: str = "", tail: str = "") -> str:
    """The system text of a prompt whose tiers are *core*, *session* and
    *tail* -- and its stable fronts remembered, for :func:`declared`.

    *core* must be the same bytes on every call of its kind; *session* may
    change, rarely; everything that changes call to call goes in *tail*."""
    core = core or ""
    if not core:
        return SEPARATOR.join(part for part in (session, tail) if part)
    _remember(core)
    text = core
    if session:
        text += SEPARATOR + session
        _remember(text)
    return text + (SEPARATOR + tail if tail else "")


def declared(text: Any) -> Tuple[int, ...]:
    """Where the stable tiers of *text* end (ascending), for a text built by
    :func:`compose`; ``()`` for any other. A front is recognised only when
    the text begins with exactly its bytes and a tier boundary follows -- a
    text changed on its way here (a secret taken out of it) is not matched
    past the change."""
    if not isinstance(text, str) or not text:
        return ()
    with _lock:
        fronts = list(_fronts)
    ends = sorted({len(front) for front in fronts
                   if text.startswith(front) and (len(text) == len(front) or text.startswith(SEPARATOR, len(front)))})
    return tuple(ends[-2:])                         # a core, and one session over it


def canonical(tools: Optional[Sequence[Mapping[str, Any]]]) -> List[Dict[str, Any]]:
    """*tools* in the one form they are sent in: every mapping's keys sorted,
    so the same tools are the same bytes however their dicts were built.

    Two orders are kept as given, because they MEAN something: the order of
    the tools, and of a schema's ``properties`` -- a model writes a call's
    arguments in the order they are declared, and what the user hears first
    ("say") is declared first."""
    def walk(value: Any, keep: bool = False) -> Any:
        if isinstance(value, Mapping):
            keys = list(value) if keep else sorted(value, key=str)
            return {str(k): walk(value[k], keep=(str(k) == "properties" and not keep)) for k in keys}
        if isinstance(value, (list, tuple)):
            return [walk(v) for v in value]
        return copy.copy(value)
    return [walk(tool) for tool in (tools or ())]


def stable_first(tools: Sequence[Mapping[str, Any]], changing: Sequence[Mapping[str, Any]] = ()) -> List[Dict[str, Any]]:
    """The tools of a call: those every call of its kind offers (*tools*),
    then those only this call offers (*changing*: a task to resume, a task to
    amend, whose own text is in them). Tools are the FIRST bytes of the cached
    prefix, so one that comes and goes ahead of the others unseats them all."""
    return canonical(list(tools) + list(changing))


def tools_bytes(tools: Optional[Sequence[Mapping[str, Any]]]) -> bytes:
    """*tools* as bytes, the same for the same tools (for sizes and digests;
    the transport's own encoding of them differs only in spacing)."""
    return json.dumps(list(tools or ()), ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def digests(text: Any, tools: Optional[Sequence[Mapping[str, Any]]] = None) -> Dict[str, str]:
    """SHA-256 of each stable tier of a prompt as it is cached -- the tools,
    then the system text up to the tier's end: ``{"core": ..., "session": ...}``
    (only the tiers *text* declares). Two calls with the same digest have the
    same cached prefix, byte for byte; a digest that changes names the tier
    that did."""
    ends = declared(text)
    if not ends:
        return {}
    head = hashlib.sha256(tools_bytes(tools))
    out: Dict[str, str] = {}
    for name, end in zip(("core", "session"), ends):
        tier = head.copy()
        tier.update(text[:end].encode("utf-8", "replace"))
        out[name] = tier.hexdigest()
    return out


def marked_chars(messages: Any) -> int:
    """How many characters of a request's system message stand at or ahead of
    its LAST cache point (0: none is marked)."""
    try:
        content = messages[0].get("content")
    except Exception:  # noqa: BLE001
        return 0
    if not isinstance(content, list):
        return 0
    total = last = 0
    for block in content:
        if not isinstance(block, Mapping):
            continue
        total += len(str(block.get("text") or ""))
        if block.get("cache_control"):
            last = total
    return last


def reset() -> None:
    """Testing seam."""
    with _lock:
        _fronts.clear()


__all__ = ["SEPARATOR", "canonical", "compose", "declared", "digests", "kept", "marked_chars", "reset",
           "stable_first", "tools_bytes"]

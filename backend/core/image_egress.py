"""image_egress - every picture that leaves JARVIS for a model leaves through here.

WHY
---
The screen gate (``frame_gate``) decided whether a picture MAY go, but the
exits never checked that a picture going had been asked about:

* the paid seam (``voice_brain_lane.paid_call``) scrubbed a payload's words
  and never looked at its pictures (gap G2);
* the Mind's vision client posted screenshots to J-Prime past the paid seam;
* nothing recorded which pictures left (G3), and nothing showed the operator
  that they were leaving (G7).

WHAT
----
* **Approvals** (G2). A picture may leave only under an approval for its exact
  bytes (sha256 of the decoded bytes, as ``secret_vault.frame_digest``), held
  in this process's own registry. Nothing a caller builds counts as one.

  - :class:`ApprovedScreenCrop` is issued only by the screen gate, on an
    allowed verdict (``frame_gate.evaluate_frame_egress``). It records the
    caller, the profile and checks that cleared it, the "stop looking"
    epoch it was cleared under (``leases.SIGHT``), when, and the crop's size
    and place.
  - :class:`ApprovedOperatorImage` is issued only where O+V reads a file the
    operator attached (:func:`seal_operator`). Never for a file under a root
    the policy names as JARVIS's own (captures, temp, caches), and only for a
    caller whose provenance is ``operator_supplied``.

* **One check at every exit** (:func:`sending`). The payload is walked whole
  (:func:`pictures`): image blocks, ``image_url`` and ``input_image`` parts,
  an ``images`` list, a ``data:image/`` URI inside any string, nested
  ``tool_result`` content. Every picture needs an approval for its bytes
  that is:

  - for this caller, of this caller's provenance, and unexpired;
  - for a screen crop: cleared by at least every check the caller's profile
    runs now, under the current "stop looking" epoch, with sight not stopped.

  A picture that cannot be read (a URL, a file id) is refused: its bytes
  cannot be checked. Who may send pictures, and where, is the policy's
  (``image_egress.callers``). An unnamed caller sends no picture.
* **The record** (G3): a refusal is written as refused. A send is written as
  ``dispatched`` before it leaves and settled ``completed``, ``cancelled`` or
  ``failed`` after (``spend_ledger``'s file, 0600). Structure only: no pixels,
  no text, no URL, no title, no file name. A send whose row cannot be written
  does not leave.
* **The badge** (G7): a send is counted by ``sight_indicator`` while it is
  under way, keyed by (caller, destination, provenance). A refusal never
  lights the badge.

A payload with no picture passes through untouched: no row, no badge.
Python 3.9+.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import io
import logging
import math
import os
import re
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import (Any, AsyncIterator, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple,
                    Union)

logger = logging.getLogger(__name__)

SCREEN = "screen_capture"
OPERATOR = "operator_supplied"
CLOUD = "cloud_paid"
LOCAL = "local_jprime"
PROVENANCES = (SCREEN, OPERATOR)
DESTINATIONS = (CLOUD, LOCAL)


class Refusal(str, Enum):
    """Why a picture did not leave. Closed: nothing else is ever said."""
    POLICY = "policy_unreadable"
    UNREGISTERED = "unregistered_caller"
    DESTINATION = "destination_not_allowed"
    UNVERIFIABLE = "unverifiable_image"
    NO_APPROVAL = "no_approval"
    CALLER = "caller_mismatch"
    PROVENANCE = "provenance_mismatch"
    EXPIRED = "approval_expired"
    STALE_EPOCH = "stale_filter_epoch"
    SIGHT_PAUSED = "sight_paused"
    PROFILE = "profile_downgrade"
    OWN_FILE = "jarvis_own_file"
    AUDIT = "audit_unwritable"


class ImageRefused(RuntimeError):
    """A picture may not leave, for :attr:`reason`."""

    def __init__(self, reason: Refusal, detail: str = "") -> None:
        super().__init__(f"{reason.value}: {detail}" if detail else reason.value)
        self.reason = reason


# -- the policy ---------------------------------------------------------------------------------------------

class PolicyUnreadable(ValueError):
    """``image_egress`` is missing or malformed: no picture leaves."""


@dataclass(frozen=True)
class Caller:
    name: str
    provenance: str
    destinations: FrozenSet[str]
    jobs: FrozenSet[str]


@dataclass(frozen=True)
class Policy:
    approval_ttl_ns: int
    max_live_approvals: int
    callers: Mapping[str, Caller]
    own_roots: Tuple[str, ...]


def _names(value: Any, what: str, *, empty: bool = False) -> Tuple[str, ...]:
    if value is None and empty:
        return ()
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v.strip() for v in value):
        raise PolicyUnreadable(f"{what} is not a list of names")
    if not value and not empty:
        raise PolicyUnreadable(f"{what} is empty")
    return tuple(v.strip() for v in value)


def _caller(name: str, raw: Any) -> Caller:
    if not isinstance(raw, Mapping):
        raise PolicyUnreadable(f"caller {name!r} is not a mapping")
    provenance = raw.get("provenance")
    if provenance not in PROVENANCES:
        raise PolicyUnreadable(f"caller {name!r} has no known provenance")
    destinations = frozenset(_names(raw.get("destinations"), f"caller {name!r} destinations"))
    if not destinations <= set(DESTINATIONS):
        raise PolicyUnreadable(f"caller {name!r} names an unknown destination")
    return Caller(name, str(provenance), destinations, frozenset(_names(raw.get("jobs"), name, empty=True)))


def _positive(raw: Mapping[str, Any], key: str) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise PolicyUnreadable(f"image_egress.{key} is not a positive number")
    return float(value)


def _callers(raw: Any) -> Dict[str, Caller]:
    if not isinstance(raw, Mapping) or not raw:
        raise PolicyUnreadable("image_egress.callers is missing")
    found = {str(name): _caller(str(name), each) for name, each in raw.items()}
    jobs = [job for each in found.values() for job in each.jobs]
    if len(jobs) != len(set(jobs)):
        raise PolicyUnreadable("a job is named by two callers")
    return found


def policy() -> Policy:
    """The policy's ``image_egress``, checked whole; raises :class:`PolicyUnreadable`."""
    from backend.core import policy_file

    raw = policy_file.section("image_egress")
    if not isinstance(raw, Mapping):
        raise PolicyUnreadable("image_egress is not in the policy")
    return Policy(int(_positive(raw, "approval_ttl_ms") * 1_000_000), int(_positive(raw, "max_live_approvals")),
                  _callers(raw.get("callers")), _names(raw.get("own_roots"), "image_egress.own_roots"))


def caller_for_job(job: str) -> Optional[str]:
    """The caller a paid call's *job* (``name`` or ``name:<anything>``) sends
    pictures as, or None (no picture then leaves). NEVER raises."""
    base = str(job or "").split(":", 1)[0]
    try:
        callers = tuple(policy().callers.values())
    except Exception:  # noqa: BLE001 -- unreadable: verify() refuses under its own reason
        return None
    exact = next((each.name for each in callers if job in each.jobs), None)     # a purpose's own caller first
    return exact or next((each.name for each in callers if base in each.jobs), None)


# -- the approvals ------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Crop:
    """What is kept of one picture: its size, where on screen it was cut
    (a screen crop's, when its caller said), its length. Never its pixels."""
    width_px: Optional[int]
    height_px: Optional[int]
    screen_rect: Optional[Tuple[int, int, int, int]]
    byte_len: int


@dataclass(frozen=True)
class ApprovedScreenCrop:
    provenance: ClassVar[str] = SCREEN
    digest: str
    caller: str
    gate_profile: str
    checks: Tuple[str, ...]
    filter_epoch: int
    issued_ns: int
    ttl_ns: int
    crop: Crop


@dataclass(frozen=True)
class ApprovedOperatorImage:
    provenance: ClassVar[str] = OPERATOR
    digest: str
    caller: str
    issued_ns: int
    ttl_ns: int
    crop: Crop


Approval = Union[ApprovedScreenCrop, ApprovedOperatorImage]


class _Registry:
    """The approvals this process issued, oldest first, at most the policy's
    ``max_live_approvals`` (the oldest leaves first: refused, never kept)."""

    def __init__(self) -> None:
        self._held: "OrderedDict[Tuple[str, str], Approval]" = OrderedDict()
        self._lock = threading.Lock()

    def keep(self, approvals: Sequence[Approval], limit: int, now_ns: int) -> None:
        with self._lock:
            for key in [k for k, a in self._held.items() if now_ns - a.issued_ns > a.ttl_ns]:
                del self._held[key]
            for approval in approvals:
                key = (approval.digest, approval.caller)
                self._held.pop(key, None)
                self._held[key] = approval
            while len(self._held) > limit:
                self._held.popitem(last=False)

    def held(self, digest: str) -> Tuple[Approval, ...]:
        with self._lock:
            return tuple(a for (d, _caller), a in self._held.items() if d == digest)

    def clear(self) -> None:
        with self._lock:
            self._held.clear()


_REGISTRY = _Registry()


def _decoded(image: Any) -> Optional[bytes]:
    """A picture's bytes as they would leave, or None when they cannot be read."""
    if isinstance(image, (bytes, bytearray, memoryview)):
        return bytes(image)
    if not isinstance(image, str) or not image:
        return None
    text = image
    if image.startswith("data:"):
        head, _, text = image.partition(",")
        if not head.endswith(";base64"):
            return None
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _size(data: bytes) -> Tuple[Optional[int], Optional[int]]:
    """Its pixel size from its header (nothing is decoded), or unknown."""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
        return int(width), int(height)
    except Exception:  # noqa: BLE001
        return None, None


def _rect(region: Any) -> Optional[Tuple[int, int, int, int]]:
    """``[x, y, w, h]`` as four finite numbers with a positive size, or None."""
    try:
        values = [float(v) for v in region]
    except (TypeError, ValueError):
        return None
    if len(values) != 4 or any(isinstance(v, bool) or not math.isfinite(v) for v in region):
        return None
    x, y, w, h = (int(round(v)) for v in values)
    return (x, y, w, h) if w > 0 and h > 0 else None


def _crop(data: bytes, region: Any) -> Crop:
    width, height = _size(data)
    return Crop(width, height, _rect(region) if region is not None else None, len(data))


def _screen_approvals(caller: str, profile: str, checks: Sequence[str], images: Sequence[Any],
                      regions: Sequence[Any], epoch: int, ttl_ns: int) -> List[ApprovedScreenCrop]:
    now = time.monotonic_ns()
    out = []
    for index, image in enumerate(images):
        data = _decoded(image)
        if data is not None:
            region = regions[index] if index < len(regions) else None
            out.append(ApprovedScreenCrop(_digest(data), caller, profile, tuple(checks), epoch, now, ttl_ns,
                                          _crop(data, region)))
    return out


def seal_screen(caller: str, profile: str, checks: Sequence[str], images: Optional[Sequence[Any]],
                regions: Optional[Sequence[Any]] = None) -> Tuple[ApprovedScreenCrop, ...]:
    """Approvals for *images* (the exact pictures about to leave: bytes,
    base64 or a ``data:`` URI), cleared by *checks* of *profile* for
    *caller*. The screen gate's alone, on an allowed verdict; nothing is
    issued while sight is stopped, for a caller the policy does not name as
    a ``screen_capture`` caller, or when the policy cannot be read. NEVER raises."""
    from backend.core.leases import SIGHT

    try:
        rules = policy()
        who = rules.callers.get(caller)
        if who is None or who.provenance != SCREEN or SIGHT.paused is not None or not images:
            return ()
        made = _screen_approvals(caller, profile, checks, list(images), list(regions or ()), SIGHT.epoch,
                                 rules.approval_ttl_ns)
        _REGISTRY.keep(made, rules.max_live_approvals, time.monotonic_ns())
        return tuple(made)
    except Exception:  # noqa: BLE001 -- not issued: the picture does not leave
        logger.warning("[ImageEgress] no approval issued for %s", caller, exc_info=True)
        return ()


def _jarvis_roots() -> List[str]:
    """JARVIS's own folders on this machine: every ``state_dirs`` role and its
    root, and this process's temp folder (so no host path is written down)."""
    found = [tempfile.gettempdir()]
    try:
        from backend.core import state_dirs
        dirs = state_dirs.get()
        found += [str(dirs.path(role)) for role in state_dirs.ROLES]
        found += [str(dirs.root)] if dirs.root is not None else []
    except Exception:  # noqa: BLE001 -- cannot be told: the policy's roots and temp still refuse
        logger.warning("[ImageEgress] JARVIS's own folders are unknown", exc_info=True)
    return found


def _roots(own_roots: Sequence[str]) -> List[Path]:
    """JARVIS's own folders and the policy's, expanded; one naming an unset variable is skipped."""
    found = []
    for root in [*_jarvis_roots(), *own_roots]:
        expanded = os.path.expanduser(os.path.expandvars(root))
        if "$" not in expanded and os.path.isabs(expanded):
            found.append(Path(os.path.realpath(expanded)))
    return found


def _own_file(path: Any, own_roots: Sequence[str]) -> bool:
    real = Path(os.path.realpath(os.fspath(path)))
    return any(real == root or root in real.parents for root in _roots(own_roots))


def seal_operator(caller: str, path: Any, data: bytes) -> ApprovedOperatorImage:
    """An approval for the operator's attached file *path*, whose bytes as
    they will leave are *data*. Raises :class:`ImageRefused`: the caller is
    not named or not ``operator_supplied``, or the file is JARVIS's own."""
    try:
        rules = policy()
    except PolicyUnreadable as exc:
        raise ImageRefused(Refusal.POLICY, str(exc)) from exc
    who = rules.callers.get(caller)
    if who is None:
        raise ImageRefused(Refusal.UNREGISTERED, caller)
    if who.provenance != OPERATOR:
        raise ImageRefused(Refusal.PROVENANCE, f"{caller} does not send the operator's files")
    if _own_file(path, rules.own_roots):
        raise ImageRefused(Refusal.OWN_FILE, "the file is under one of JARVIS's own folders")
    now = time.monotonic_ns()
    approval = ApprovedOperatorImage(_digest(bytes(data)), caller, now, rules.approval_ttl_ns,
                                     _crop(bytes(data), None))
    _REGISTRY.keep([approval], rules.max_live_approvals, now)
    return approval


# -- the walk -----------------------------------------------------------------------------------------------

_DATA_URI = re.compile(r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/]+={0,2}")


def _is_picture(data: Optional[bytes]) -> bool:
    """Bytes that open as a picture (or cannot be told: counted as one)."""
    if not data:
        return False
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001 -- cannot be told: a picture, so checked
        return True
    try:
        with Image.open(io.BytesIO(data)):
            return True
    except Exception:  # noqa: BLE001
        return False


def _in_text(text: str, found: List[Optional[str]]) -> None:
    """Pictures carried inside words: a ``data:image/`` URI whose bytes open
    as one (code that only names the scheme is not a picture)."""
    if "data:image/" not in text:
        return
    for match in _DATA_URI.finditer(text):
        if _is_picture(_decoded(match.group(0))):
            found.append(match.group(0))


def _source(source: Any) -> Optional[str]:
    """A Claude image block's bytes (base64), or None: a URL or file id cannot be checked."""
    if isinstance(source, Mapping) and source.get("type") == "base64" and isinstance(source.get("data"), str):
        return source["data"]
    return None


def _url(part: Any) -> Optional[str]:
    url = part.get("url") if isinstance(part, Mapping) else part
    return url if isinstance(url, str) and url.startswith("data:") else None


def _listed(values: Any, found: List[Optional[str]]) -> None:
    """An ``images`` list (Ollama's): each entry that is a picture."""
    for value in values:
        if isinstance(value, str) and _is_picture(_decoded(value)):
            found.append(value)
        else:
            _walk(value, found)


def _walk_mapping(node: Mapping[str, Any], found: List[Optional[str]]) -> None:
    kind = node.get("type")
    taken = {"image": "source", "image_url": "image_url", "input_image": "image_url"}.get(kind) \
        if isinstance(kind, str) else None
    if taken == "source":
        found.append(_source(node.get("source")))
    elif taken is not None:
        found.append(_url(node.get(taken)))
    for key, value in node.items():
        if key == taken:
            continue
        if key == "images" and isinstance(value, (list, tuple)):
            _listed(value, found)
        else:
            _walk(value, found)


def _walk(node: Any, found: List[Optional[str]]) -> None:
    if isinstance(node, str):
        _in_text(node, found)
    elif isinstance(node, Mapping):
        _walk_mapping(node, found)
    elif isinstance(node, (list, tuple)):
        for item in node:
            _walk(item, found)


def pictures(payload: Any) -> List[Optional[str]]:
    """Every picture in *payload* as it would leave: its base64 or ``data:``
    URI, or None for one whose bytes cannot be read (refused)."""
    found: List[Optional[str]] = []
    _walk(payload, found)
    return found


# -- the check ----------------------------------------------------------------------------------------------

def _required(who: Caller) -> FrozenSet[str]:
    """The checks *who*'s gate profile runs now (a screen caller's)."""
    if who.provenance != SCREEN:
        return frozenset()
    from backend.core.frame_gate import profile_of
    try:
        return frozenset(profile_of(who.name)[1])
    except Exception as exc:  # noqa: BLE001
        raise ImageRefused(Refusal.POLICY, f"the screen gate's policy: {exc}") from exc


def _current(approval: Approval, who: Caller, required: FrozenSet[str], now_ns: int) -> Optional[Refusal]:
    """Why *approval* no longer lets its picture leave as *who*, or None."""
    from backend.core.leases import SIGHT

    if approval.provenance != who.provenance:
        return Refusal.PROVENANCE
    if now_ns - approval.issued_ns > approval.ttl_ns:
        return Refusal.EXPIRED
    if not isinstance(approval, ApprovedScreenCrop):
        return None
    if SIGHT.paused is not None:
        return Refusal.SIGHT_PAUSED
    if approval.filter_epoch != SIGHT.epoch:
        return Refusal.STALE_EPOCH
    return None if required <= set(approval.checks) else Refusal.PROFILE


def _approval(image: Optional[str], who: Caller, required: FrozenSet[str], now_ns: int) -> Approval:
    data = _decoded(image) if image is not None else None
    if data is None:
        raise ImageRefused(Refusal.UNVERIFIABLE, "a picture whose bytes cannot be checked")
    held = _REGISTRY.held(_digest(data))
    if not held:
        raise ImageRefused(Refusal.NO_APPROVAL, "a picture the screen gate never cleared")
    mine = [a for a in held if a.caller == who.name]
    if not mine:
        raise ImageRefused(Refusal.CALLER, f"cleared for {held[-1].caller}, not {who.name}")
    why = _current(mine[-1], who, required, now_ns)
    if why is not None:
        raise ImageRefused(why)
    return mine[-1]


def _sender(caller: str, destination: str) -> Caller:
    try:
        rules = policy()
    except PolicyUnreadable as exc:
        raise ImageRefused(Refusal.POLICY, str(exc)) from exc
    who = rules.callers.get(caller)
    if who is None:
        raise ImageRefused(Refusal.UNREGISTERED, caller)
    if destination not in who.destinations:
        raise ImageRefused(Refusal.DESTINATION, f"{caller} may not send pictures to {destination}")
    return who


def verify(images: Sequence[Optional[str]], *, caller: str, destination: str
           ) -> Tuple[Caller, Tuple[Approval, ...]]:
    """*caller*'s approvals for every one of *images* (:func:`pictures`)
    bound for *destination*; raises :class:`ImageRefused` at the first that
    may not leave."""
    who = _sender(caller, destination)
    required = _required(who)
    now = time.monotonic_ns()
    return who, tuple(_approval(image, who, required, now) for image in images)


# -- the send -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Send:
    """One send of pictures: who, where, and what went (structure only)."""
    caller: str
    destination: str
    provider: str
    model: str
    hold_id: str = ""


def _crop_record(crop: Crop, digest: str) -> Dict[str, Any]:
    """One picture as the record keeps it: never its pixels."""
    return {"width_px": crop.width_px, "height_px": crop.height_px,
            "screen_rect": list(crop.screen_rect) if crop.screen_rect is not None else None,
            "byte_len": crop.byte_len, "sha256_prefix": digest[:_SHA_PREFIX]}


#: How much of a picture's digest the record keeps: enough to match two sends, never to search.
_SHA_PREFIX = 16


def _refused_records(images: Sequence[Optional[str]]) -> List[Dict[str, Any]]:
    records = []
    for image in images:
        data = _decoded(image) if image is not None else None
        records.append(_crop_record(Crop(None, None, None, len(data) if data else 0), _digest(data or b"")))
    return records


def _row(send: Send, provenance: str, records: List[Dict[str, Any]], **said: Any) -> Dict[str, Any]:
    """A send as the spend ledger's file keeps it (``spend_ledger.IMAGE_COLUMNS``)."""
    from backend.core.spend_ledger import budget_day

    now = time.time()
    row = {"id": uuid.uuid4().hex, "at": now, "day": budget_day(now), "caller": send.caller,
           "provenance": provenance, "gate_profile": "", "destination": send.destination,
           "provider": send.provider, "model": send.model, "hold_id": send.hold_id, "crop_count": len(records),
           "crops": records, "filter_epoch": None, "outcome": "dispatched", "refusal_reason": "",
           "bytes_sent": sum(r["byte_len"] for r in records), "settled_at": None}
    row.update(said)
    return row


def _dispatch_row(send: Send, who: Caller, approvals: Sequence[Approval]) -> Dict[str, Any]:
    screen = [a for a in approvals if isinstance(a, ApprovedScreenCrop)]
    return _row(send, who.provenance, [_crop_record(a.crop, a.digest) for a in approvals],
                gate_profile=screen[0].gate_profile if screen else "",
                filter_epoch=screen[0].filter_epoch if screen else None)


async def _record_refusal(send: Send, images: Sequence[Optional[str]], refused: ImageRefused) -> None:
    from backend.core import spend_ledger
    try:
        row = _row(send, _provenance_of(send.caller), _refused_records(images), outcome="refused",
                   refusal_reason=refused.reason.value, bytes_sent=0, settled_at=time.time())
        await spend_ledger.image_write(row)
    except Exception:  # noqa: BLE001 -- the refusal stands whether or not it was written
        logger.warning("[ImageEgress] a refusal (%s) was not recorded", refused.reason.value, exc_info=True)


def _provenance_of(caller: str) -> str:
    try:
        who = policy().callers.get(caller)
    except Exception:  # noqa: BLE001
        who = None
    return who.provenance if who is not None else ""


async def _dispatched(send: Send, who: Caller, approvals: Sequence[Approval]) -> str:
    from backend.core import spend_ledger
    row = _dispatch_row(send, who, approvals)
    try:
        await spend_ledger.image_write(row)
    except Exception as exc:  # noqa: BLE001 -- unrecorded: it does not leave
        raise ImageRefused(Refusal.AUDIT, f"{type(exc).__name__}: {exc}") from exc
    return str(row["id"])


async def _settle(attempt: str, outcome: str) -> None:
    from backend.core import spend_ledger
    try:
        await asyncio.shield(spend_ledger.image_settle(attempt, outcome))   # finishes even if this is cancelled
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 -- the dispatched row stands: it left, its end unknown
        logger.warning("[ImageEgress] send %s was not settled (%s)", attempt, outcome, exc_info=True)


async def _checked(send: Send, images: Sequence[Optional[str]]) -> Tuple[Caller, str]:
    try:
        who, approvals = verify(images, caller=send.caller, destination=send.destination)
        return who, await _dispatched(send, who, approvals)
    except ImageRefused as refused:
        logger.info("[ImageEgress] %d picture(s) from %s to %s refused: %s", len(images), send.caller,
                    send.destination, refused.reason.value)
        await _record_refusal(send, images, refused)
        raise


@asynccontextmanager
async def sending(payload: Any, send: Send) -> AsyncIterator[Optional[str]]:
    """Around one send of *payload*: checked, written, counted, settled (module
    docstring). Yields the send's attempt id, or None when it carries no
    picture. Raises :class:`ImageRefused` before anything leaves."""
    images = pictures(payload)
    if not images:
        yield None
        return
    who, attempt = await _checked(send, images)
    from backend.core import sight_indicator
    outcome = "failed"
    with sight_indicator.sending(send.caller, send.destination, who.provenance):
        try:
            yield attempt
            outcome = "completed"
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            await _settle(attempt, outcome)


def reset_for_tests() -> None:
    _REGISTRY.clear()


__all__ = ["ApprovedOperatorImage", "ApprovedScreenCrop", "CLOUD", "Caller", "Crop", "DESTINATIONS", "ImageRefused",
           "LOCAL", "OPERATOR", "PROVENANCES", "Policy", "PolicyUnreadable", "Refusal", "SCREEN", "Send",
           "caller_for_job", "pictures", "policy", "seal_operator", "seal_screen", "sending", "verify"]

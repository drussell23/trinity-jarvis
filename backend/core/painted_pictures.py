"""painted_pictures -- which pictures were painted before they were made small enough to send.

Everything private is painted out of a picture of the screen at its full size, and only then is it
shrunk and encoded (``backend/vision/outgoing_picture.py``, the one place that does). What comes out
is written down here, by the digest of its bytes; the screen gate's ``painted_first`` check
(``backend/core/frame_gate.py``) asks here, so a picture made any other way is refused whoever sends
it. Digests only: never a pixel. Held in memory, the oldest dropped first: forgotten is refused.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any, Iterable, Optional

_guard = threading.Lock()
_painted: "OrderedDict[str, None]" = OrderedDict()


def _digest(image: Any) -> str:
    from backend.core.secret_vault import frame_digest
    return frame_digest(image)


def record(image: Any) -> None:
    """*image*, as it will be sent, was painted at full size first. Only ``outgoing_picture`` says so
    (``tests/core/test_picture_choke_point.py``)."""
    from backend.core.tainted_fields import MAX_CLEARED
    digest = _digest(image)
    with _guard:
        _painted[digest] = None
        _painted.move_to_end(digest)
        while len(_painted) > MAX_CLEARED:
            _painted.popitem(last=False)


def carry(source: Any, derived: Any) -> None:
    """*derived* is *source* made smaller or encoded again: painted if *source* was."""
    if all_painted([source]):
        record(derived)


def all_painted(images: Optional[Iterable[Any]]) -> bool:
    """Whether every one of *images* is known to have been painted. None (not said which): False."""
    if images is None:
        return False
    digests = [_digest(image) for image in images]
    with _guard:
        return all(digest in _painted for digest in digests)


__all__ = ["all_painted", "carry", "record"]

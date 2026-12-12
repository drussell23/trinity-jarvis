"""Stand-ins for the paid seam, for tests of what is BELOW it.

The engine's DoubleWord session is metered (``metered_doubleword``) and its
batch submission is held on the seam (``metered_claude._paid``). Tests of the
provider's own transport -- SSE parsing, tiers on the wire, a batch's
bookkeeping -- are not tests of the seam (that is ``test_metered_doubleword``
and ``test_metered_claude``), and use made-up models the price table does not
price. They stand the seam in with these:

* :func:`held_already` -- every request is made as if inside a paid call that
  holds it (as the assistant's voice lane makes them): the middleware passes it.
* :func:`batches_held` -- a batch's paid call is a record of what was asked,
  and of the batch it was handed over to.
"""
from __future__ import annotations

import contextlib
from typing import Any, Dict, List


def held_already(monkeypatch: Any) -> None:
    from backend.core import voice_brain_lane

    monkeypatch.setattr(voice_brain_lane, "open_call", lambda: object())


class _Held:
    def __init__(self, payload: Any) -> None:
        self.payload, self.handed_to = payload, ""

    def handed_over(self, ref: str) -> None:
        self.handed_to = ref

    def sent(self) -> None:
        pass


def batches_held(monkeypatch: Any) -> List[Dict[str, Any]]:
    """Returns the list each held batch is recorded into."""
    from backend.core.ouroboros.governance import metered_claude, metered_doubleword

    asked: List[Dict[str, Any]] = []

    @contextlib.asynccontextmanager
    async def paid(kwargs: Any, **how: Any):
        held = _Held(how.get("payload"))
        asked.append({"kwargs": kwargs, **how, "held": held})
        yield held

    async def settled(batch_id: str, usage: Any) -> bool:
        asked.append({"settled": batch_id, "usage": usage})
        return True
    monkeypatch.setattr(metered_claude, "_paid", paid)
    monkeypatch.setattr(metered_doubleword, "settle_batch", settled)
    held_already(monkeypatch)
    return asked

"""
micro_ack - one short word that the request was heard, when the answer is slow to start.

WHY
---
Until a model's first token arrives, a spoken turn says nothing. Usually that
is half a second to two; 2026-11-23 it was once 10.4 s, and the user could
not tell a slow answer from a request that was never heard.

WHAT
----
A turn arms a :class:`MicroAck` when its words arrive. It asks the turn's
ladder (``progress_feedback``) for ONE line ("On it.") -- only when:

* the words are, with high confidence, a request that will TAKE A WHILE
  (``turn_kind.takes_a_while``: told on this Mac, no model, from how this
  user's own turns went -- and it abstains until it has earned a margin).
  A question is answered, not acknowledged;
* the delay has passed with nothing decided: the fast model's own typical
  time to first token (the TTFT observer's rolling mean), never sooner than
  ``micro_ack.min_delay_s`` nor later than ``max_delay_s`` -- so a model
  that usually starts quickly is waited for, and one that is usually slow is
  acknowledged early.

It is PRE-EMPTED, not raced: the turn calls :meth:`answered` the moment the
model's first substantive event arrives (or the turn ends, refuses or is
stopped), and the acknowledgement is then never asked for. Whether a line
may be said at all -- nothing said yet, nothing sounding, no other
acknowledgement taken -- is the ladder's one decision, shared with the
cues that need no prediction (a hedge that fired, a tool call seen).

Settings: ``micro_ack`` in ``brain_selection_policy.yaml``;
``JARVIS_MICRO_ACK_ENABLED`` overrides its switch. NEVER raises.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional, Tuple

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Policy:
    enabled: bool = False
    phrase: str = ""                    # the policy's; none set: nothing is said
    min_delay_s: float = 0.45
    max_delay_s: float = 0.6


def policy() -> Policy:
    """``micro_ack`` from the policy file (``policy_file``: read again when
    it changes); ``JARVIS_MICRO_ACK_ENABLED`` overrides its switch.
    Unreadable: off."""
    try:
        from backend.core import policy_file
        raw = policy_file.section("micro_ack")
        low = max(float(raw.get("min_delay_s", 0.45)), 0.0)
        return Policy(enabled=policy_file.switch(os.environ.get("JARVIS_MICRO_ACK_ENABLED"), raw.get("enabled", False)),
                      phrase=" ".join(str(raw.get("phrase") or "").split()),
                      min_delay_s=low, max_delay_s=max(float(raw.get("max_delay_s", 0.6)), low))
    except Exception:  # noqa: BLE001 -- unread: nothing is acknowledged
        logger.debug("[MicroAck] policy not read: off", exc_info=True)
        return Policy()


def delay_s(model: str, pol: Optional[Policy] = None) -> Tuple[float, str]:
    """``(seconds, basis)`` to wait for *model*'s first token before
    acknowledging: its typical time to first token, within the policy's
    bounds; the latest bound before there is evidence."""
    pol = pol or policy()
    try:
        from backend.core.ouroboros.governance.dw_discovery_runner import get_ttft_observer
        observer = get_ttft_observer()
        stats = observer.stats(model) if observer is not None else None
    except Exception:  # noqa: BLE001
        stats = None
    if stats is None or stats.n < 2:
        return pol.max_delay_s, "no evidence yet"
    return min(max(stats.mean_ms / 1000.0, pol.min_delay_s), pol.max_delay_s), f"typical first token of {stats.n}"


class MicroAck:
    """One turn's anticipated acknowledgement (see the module docstring).
    *acknowledge*: the turn's ladder (``progress_feedback.Feedback.acknowledge``
    for the ``anticipated`` stage) -- it decides whether anything may be said
    now, and no other acknowledgement follows one it took."""

    def __init__(self, text: str, acknowledge: Callable[[str], Awaitable[Any]], *, model: str = "") -> None:
        self._text, self._acknowledge, self._model = text, acknowledge, model
        self._answered: Optional[asyncio.Event] = None
        self._done = False
        self._task: Optional["asyncio.Task[None]"] = None
        #: What ``turn_kind`` made of the words (None until it has answered).
        self.kind: Any = None
        #: What was said ("" when nothing was), and why not.
        self.said = ""
        self.why = "not armed"

    def arm(self) -> None:
        """The words have arrived: from now. NEVER raises."""
        pol = policy()
        if not pol.enabled or not pol.phrase:
            self.why = "no phrase is set" if pol.enabled else "switched off"
            return
        try:
            self._answered = asyncio.Event()
            self._began = asyncio.get_running_loop().time()
            self._task = asyncio.ensure_future(self._run(pol))
            self.why = "armed"
        except RuntimeError:                              # no running loop
            self.why = "no event loop"

    def answered(self) -> None:
        """The model's first token arrived, or the turn has decided what to
        say (a refusal, a fault, its end): the acknowledgement is not said.
        Idempotent; NEVER raises."""
        if not self._done:
            self._done = True
            if not self.said:
                self.why = "the answer came first" if self.why == "armed" else self.why
            if self._answered is not None:
                self._answered.set()

    def cancel(self) -> None:
        """The turn is over (returned, failed, stopped)."""
        self.answered()
        task, self._task = self._task, None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    async def _run(self, pol: Policy) -> None:
        try:
            from backend.core import turn_kind

            kind = await turn_kind.takes_a_while(self._text)
            self.kind = kind
            if not kind.yes:
                self.why = f"not acknowledged: {kind.why}"
                return
            delay, basis = delay_s(self._model, pol)
            left = delay - (asyncio.get_running_loop().time() - self._began)
            assert self._answered is not None
            try:
                await asyncio.wait_for(self._answered.wait(), timeout=max(left, 0.0))
            except asyncio.TimeoutError:
                pass
            if self._done:
                return                                    # answered (or over) first: nothing to add
            self._done = True                             # claimed: a token arriving now changes nothing
            if await self._acknowledge(pol.phrase):
                self.said, self.why = pol.phrase, f"no first token after {delay:.2f}s ({basis})"
                logger.info("[MicroAck] %r: %s", pol.phrase, self.why)
            else:
                self.why = "the turn's ladder did not take it (something was said, or it had acknowledged)"
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 -- an acknowledgement is never a reason a turn fails
            logger.debug("[MicroAck] not said", exc_info=True)


__all__ = ["MicroAck", "Policy", "delay_s", "policy"]

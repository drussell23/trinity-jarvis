"""plan_presenter - the console shows each plan that waits for a person, and how to answer it.

The plan gate (``governance/plan_gate.py``) asks one rendezvous,
:class:`PlanApprovalController`; a person answers it with ``/plan approve``
or ``/plan reject`` from whichever surface they are at. This module is the
console's view of that rendezvous -- nothing more:

* every plan that starts to wait is rendered (with the ``/plan`` command's
  own renderer) together with the two lines that answer it, and so is every
  plan already waiting when the console attaches;
* when a plan it showed ends -- answered here, from a cockpit, or ended by
  the gate (expired, put off, cancelled) -- one line says how it ended;
* while the console runs, it counts as a person attached
  (``attention_ledger.SOURCE_REPL``), so the plan's decision window is spent
  only while someone could answer it.

It never answers a plan itself. The console's old Plan Gate prompt did: a
missing terminal, a missing ``prompt_toolkit`` and a bare Enter all approved,
and it ran a second prompt over the REPL's own. Python 3.9+.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Optional, Set

logger = logging.getLogger(__name__)

_ENDED = {"plan_approved": "approved", "plan_rejected": "rejected", "plan_expired": "ended unanswered",
          "plan_cancelled": "cancelled"}


def render_pending(snap: Dict[str, Any]) -> str:
    """A waiting plan, and the two lines that answer it."""
    from backend.core.ouroboros.governance.plan_approval_repl import render_plan_detail
    op_id = str(snap.get("op_id", ""))
    return (f"{render_plan_detail(snap)}\n"
            f"[bold]⏸ this plan waits for you[/bold] -- nothing is generated until you answer:\n"
            f"  /plan approve {op_id}\n  /plan reject {op_id} <why>")


def render_ended(event_type: str, snap: Dict[str, Any]) -> str:
    how = _ENDED.get(event_type, event_type)
    who, why = snap.get("reviewer") or "", snap.get("reason") or ""
    return (f"[dim]plan for {snap.get('op_id', '?')}: {how}"
            f"{f' by {who}' if who else ''}{f' ({why})' if why else ''}[/dim]")


class PlanPresenter:
    """A controller listener that hands rendered lines to *show* on the
    loop it was attached on (a listener may be called from any thread)."""

    def __init__(self, show: Callable[[str], None], loop: asyncio.AbstractEventLoop) -> None:
        self._show, self._loop = show, loop
        self._shown: Set[str] = set()

    def __call__(self, event: Dict[str, Any]) -> None:
        kind, snap = event.get("event_type", ""), event.get("projection") or {}
        op_id = str(snap.get("op_id", ""))
        if kind == "plan_pending":
            self._shown.add(op_id)
            self._post(render_pending(snap))
        elif op_id in self._shown:
            self._shown.discard(op_id)
            self._post(render_ended(kind, snap))

    def _post(self, text: str) -> None:
        try:
            self._loop.call_soon_threadsafe(self._say, text)
        except RuntimeError:                             # the console's loop has closed: nobody to show
            pass

    def _say(self, text: str) -> None:
        try:
            self._show(text)
        except Exception:  # noqa: BLE001 -- a view never breaks the console
            logger.debug("[PlanPresenter] a plan line was not shown", exc_info=True)

    def catch_up(self, controller: Any) -> None:
        """Show every plan already waiting (the console attached mid-wait)."""
        from backend.core.ouroboros.governance.plan_approval import STATE_PENDING
        for snap in controller.snapshot_all():
            if snap.get("state") == STATE_PENDING:
                self({"event_type": "plan_pending", "projection": snap})


def _presence(count: int) -> None:
    try:
        from backend.core.ouroboros.governance.attention_ledger import SOURCE_REPL, get_attention_ledger
        get_attention_ledger().set_count(SOURCE_REPL, count)
    except Exception:  # noqa: BLE001 -- presence is evidence, never a reason to fail
        logger.debug("[PlanPresenter] console presence not published", exc_info=True)


async def attended(show: Callable[[str], None], body: Awaitable[Any],
                   controller: Optional[Any] = None) -> Any:
    """Run the console's *body* as a person attached who is shown every
    waiting plan; both end when *body* does, however it ends."""
    if controller is None:
        from backend.core.ouroboros.governance.plan_approval import get_default_controller
        controller = get_default_controller()
    presenter = PlanPresenter(show, asyncio.get_running_loop())
    detach = controller.on_transition(presenter)
    _presence(1)
    try:
        try:
            presenter.catch_up(controller)
        except Exception:  # noqa: BLE001 -- the plans still wait; /plan pending lists them
            logger.debug("[PlanPresenter] waiting plans not caught up", exc_info=True)
        return await body
    finally:
        _presence(0)
        detach()


__all__ = ["PlanPresenter", "attended", "render_ended", "render_pending"]

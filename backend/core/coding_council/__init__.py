"""
coding_council - the front door for "change your own code", owned by O+V.

WHAT THIS WAS
-------------
An engine of its own ("v77 Unified Coding Council"): it chose a framework
(Aider, MetaGPT, OpenHands, Continue, a Claude or J-Prime writer), wrote the
result straight into the working tree, and kept savepoints by stashing --
and then dropping -- whatever was uncommitted there. It had its own HTTP
triggers, its own boot (a dozen loops, signal handlers, an LSP server), its
own approval flag that nothing checked, and no part of it passed through the
gates the rest of the system's self-modification passes through. Two ways to
change the code, one of them ungoverned.

WHAT THIS IS
------------
A request -- nothing more. :func:`request_evolution` hands the operator's
words to O+V as an operator goal, through the seam the cockpit's chat already
uses (``governance.chat_repl_backlog_executor``):

* O+V running in this process: dispatched to intake now (``operator_chat``),
  and the receipt names the operation.
* O+V not running here: filed in ``.jarvis/backlog.json`` (O+V's inbox),
  which the organism's Backlog sensor collects -- in whichever process O+V
  runs, now or at its next start. The receipt says "filed", never "started",
  and says which: :func:`ov_state` asks the organism's own attach socket
  (the probe ``ov doctor`` uses) whether ``ov`` is running to collect it.
  A request already waiting there is not filed twice (``backlog_store``).

From there everything is O+V's: the provider chain (the local engine through
J-Prime; paid lanes only by configuration), an isolated worktree, the Iron
Gate, the SemanticGuardian, the risk tiers, VERIFY, the promotion gate. This
package generates nothing, writes no file in the repository, runs no git
command and starts nothing at boot (``tests/core/test_coding_council_is_a_front_door.py``).

Also here, because other code uses them and they are not the engine:
``config`` (repository discovery, the switch), ``framework`` (retry and
friends), ``trinity.heartbeat_validator``. The validators that lived under
``safety`` are ``backend.core.code_safety`` now.

The switch: ``CODING_COUNCIL_ENABLED=false`` refuses requests at the door.
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .config import council_enabled

logger = logging.getLogger(__name__)

__version__ = "78.0.0"

#: States of a receipt, beyond the four an executor's receipt can report
#: (``governance.chat_response_style``: dispatched / filed / deduplicated / refused).
DISABLED = "disabled"

#: Whether ``ov`` is running to collect what is filed (``thin_client.probe_socket``'s
#: words: ``live`` / ``booting`` / ``stale`` / ``absent``), or ``unknown``.
OV_RUNNING = frozenset({"live", "booting"})
OV_UNKNOWN = "unknown"


async def ov_state(project_root: Optional[Path] = None) -> str:
    """Is the organism running? Its cockpit attach socket, probed as ``ov
    doctor`` probes it -- a bounded connect, never a write, never a clean-up
    of a stale socket (that is ``ov``'s to do). A relative socket path is the
    organism's, under the repository it runs in. NEVER raises."""
    try:
        from backend.core.ouroboros.battle_test.cockpit_attach import attach_socket_path
        from backend.core.ouroboros.cli.thin_client import probe_socket

        path = attach_socket_path()
        if not path.is_absolute():
            path = (project_root or repo_root()) / path
        return str(await probe_socket(path))
    except Exception:  # noqa: BLE001 -- not knowing is said as such
        logger.debug("[CodingCouncil] ov liveness not probed", exc_info=True)
        return OV_UNKNOWN


def _ov_state_now(project_root: Optional[Path]) -> str:
    """:func:`ov_state` from blocking code (a worker thread with no loop)."""
    try:
        asyncio.get_running_loop()
        return OV_UNKNOWN                     # never block a running loop on a probe
    except RuntimeError:
        pass
    try:
        return asyncio.run(ov_state(project_root))
    except Exception:  # noqa: BLE001
        return OV_UNKNOWN


def coding_council_enabled() -> bool:
    """Are self-development requests accepted (``config.council_enabled``)?
    (Imported with this package: a health read asking it must not pay the
    import on the event loop.)"""
    return council_enabled()


def repo_root() -> Path:
    """The repository a request is about: ``JARVIS_REPO_PATH``, else the
    checkout this code runs from."""
    configured = (os.environ.get("JARVIS_REPO_PATH") or "").strip()
    return Path(configured).expanduser() if configured else Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class EvolutionRequest:
    """One request, as the governed pipeline's operator seam reads it
    (``turn_id`` / ``session_id`` / ``origin``)."""
    turn_id: str
    session_id: str
    origin: str


@dataclass(frozen=True)
class EvolutionReceipt:
    """What became of a request. ``state`` is one of ``dispatched`` (O+V has
    it: ``reference`` is the operation), ``filed`` (in the backlog for O+V to
    collect: ``reference`` is the backlog task), ``deduplicated`` (the same
    request is already accepted), ``refused`` (nothing was done) or
    ``disabled`` (the switch is off)."""
    state: str
    reference: str = ""
    detail: str = ""
    #: Whether ``ov`` was running when the request was filed (:func:`ov_state`;
    #: "" when it was not asked: dispatched in this process, or refused).
    ov: str = ""

    @property
    def accepted(self) -> bool:
        """Is the request in O+V's hands (now, or waiting for it)?"""
        return self.state in _ACCEPTED_STATES

    @property
    def waits_for_ov(self) -> bool:
        """Filed, and nothing is running that will collect it."""
        return self.state in _WAITING_STATES and self.ov not in OV_RUNNING and self.ov != OV_UNKNOWN

    def spoken(self) -> str:
        """One sentence a person can be told. It never claims a change was
        made: at this point none has been -- and never that work is under way
        when the request only waits in O+V's inbox."""
        said = _SPOKEN.get(self.state, _SPOKEN["refused"]).format(reference=self.reference, detail=self.detail)
        if self.state in _WAITING_STATES:
            said += " " + (_OV_RUNNING_SAID if self.ov in OV_RUNNING else
                           _OV_UNKNOWN_SAID if self.ov in ("", OV_UNKNOWN) else _OV_ABSENT_SAID)
        return said


_ACCEPTED_STATES = frozenset({"dispatched", "filed", "deduplicated"})
#: The states in which the request sits in O+V's inbox.
_WAITING_STATES = frozenset({"filed", "deduplicated"})

_SPOKEN = {
    "dispatched": "I've handed that to the governed pipeline. It will plan it, write it in an isolated "
                  "worktree and put it through the gates before anything reaches main.",
    "filed": "I've filed the request in the governed pipeline's inbox; nothing has been changed.",
    "deduplicated": "That request is already in the governed pipeline's hands, so I haven't added it again.",
    "refused": "I couldn't hand that to the governed pipeline, so nothing was changed. {detail}",
    "disabled": "Self-development requests are switched off, so nothing was changed.",
}
_OV_RUNNING_SAID = "O+V is running and will collect it at its next scan of the inbox."
_OV_ABSENT_SAID = "O+V isn't running, so it waits there until you run ov."
_OV_UNKNOWN_SAID = "I couldn't tell whether O+V is running; it waits there until O+V collects it."


def request_evolution(
    description: str,
    *,
    origin: str,
    session_id: str = "",
    request_id: str = "",
    project_root: Optional[Path] = None,
    ov: Optional[str] = None,
) -> EvolutionReceipt:
    """Hand "change the code to do *description*" to O+V. BLOCKING (it may
    wait on intake's verdict, and writes one JSON file when it files): call
    it from a worker thread -- :func:`request_evolution_async` does.

    *origin* says through which door the operator asked (``"voice"``, ...);
    it travels with the request as evidence. *ov*: whether ``ov`` is
    running, already known (else asked, when the request is filed). NEVER
    raises."""
    text = (description or "").strip()
    if not text:
        return EvolutionReceipt("refused", detail="The request was empty.")
    if not coding_council_enabled():
        return EvolutionReceipt(DISABLED)
    request = EvolutionRequest(
        turn_id=request_id or uuid.uuid4().hex,
        session_id=session_id or origin,
        origin=origin,
    )
    try:
        from backend.core.ouroboros.governance.chat_repl_backlog_executor import BacklogChatActionExecutor
        from backend.core.ouroboros.governance.chat_response_style import receipt_state

        executor = BacklogChatActionExecutor(project_root=project_root or repo_root())
        reference = str(executor.dispatch_backlog(text, request))    # dispatch now, else file -- its rule, not ours
        state = receipt_state(reference)
    except Exception as exc:  # noqa: BLE001 -- the pipeline's seam is absent or broke: said, not raised
        logger.warning("[CodingCouncil] request not handed to the governed pipeline: %r", exc)
        return EvolutionReceipt("refused", detail="The pipeline's intake could not be reached.")
    running = ""
    if state in _WAITING_STATES:
        running = ov if ov is not None else _ov_state_now(project_root)
    logger.info("[CodingCouncil] request %s (origin=%s) -> %s %s%s", request.turn_id, origin, state, reference,
                f" (ov: {running})" if running else "")
    return EvolutionReceipt(state, reference=reference, ov=running)


async def request_evolution_async(description: str, **how) -> EvolutionReceipt:
    """:func:`request_evolution`, off the event loop -- with ``ov``'s
    liveness asked on the loop (an async probe) while the filing runs."""
    if coding_council_enabled() and "ov" not in how:
        how["ov"] = await ov_state(how.get("project_root"))
    return await asyncio.to_thread(lambda: request_evolution(description, **how))


def status() -> dict:
    """What the front door is, for a health read. Starts nothing."""
    enabled = coding_council_enabled()
    return {
        "enabled": enabled,
        "role": "front_door",
        "executes": False,
        "owner": "ouroboros_governance",
        "status": "accepting_requests" if enabled else DISABLED,
        "version": __version__,
    }


__all__ = [
    "DISABLED",
    "OV_RUNNING",
    "OV_UNKNOWN",
    "EvolutionReceipt",
    "EvolutionRequest",
    "coding_council_enabled",
    "ov_state",
    "repo_root",
    "request_evolution",
    "request_evolution_async",
    "status",
]

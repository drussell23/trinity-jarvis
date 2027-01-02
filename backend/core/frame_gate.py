"""
frame_gate - whether a picture of the screen may go on (to OCR, to disk, to a model), asked ONE way by every caller.

A picture of the screen can carry what text redaction never sees: digits a
secret was typed as, a credential manager's list, a login sheet. Every reader
that sends a picture onward -- the Mind's vision client
(``local_vision_client``), the O+V vision sensor's observations
(``ghost_observation``) -- asks :func:`evaluate_frame_egress`, and nothing
else, whether it may.

What is checked is the policy's, never code's: ``vision_egress.mask_gate``
in ``brain_selection_policy.yaml`` composes PROFILES from the atomic checks
of :data:`CHECKS` and names which profile each CALLER gets:

* ``tainted_fields`` -- a field this or an earlier turn typed a secret into
  may be in the picture, and it was not masked out (``secret_vault``);
* ``ax_failure_fail_closed`` -- the window's controls could not be read in
  full (no answer, an error, a view cut short): what is on it is unknown;
* ``any_secure_field`` -- the window shows a password field
  (``AXSecureTextField``);
* ``secure_input_active`` -- macOS holds keystrokes in secure entry, or
  whether it does cannot be told;
* ``sensitive_app_class`` -- the window's app is a protected app
  (``protected_apps.is_protected_app``, the one answer: the fixed denylist,
  the policy's ``sensitive_app_classes``, the user's ``forbidden_app``
  memories), or its app cannot be told;
* ``toctou_generation_check`` -- what was checked changed while it was
  being checked: the caller's mark before and after differ, or one is
  unknown. A reader of whole frames marks a frame ``(generation, seq)``;
  sight's understand stage marks ``(stream epoch, digest of the window's
  security state)`` (``backend.vision.understand.bracket``), so new pixels
  alone are not a change.

A caller the policy does not name gets its ``default_unknown_caller``
profile (shipped: the strictest), never a weaker one. A policy section that
is missing or malformed refuses every picture for every caller
(``policy_unreadable``). Each check fails closed on its own: a check that
cannot be made refuses. The verdict says WHY in a closed set of reasons
(:class:`Reason`) -- never a window title, a field's label or its text.

An allowed verdict about *images* is also what lets them leave: the gate
issues each its approval (``image_egress.seal_screen``), bound to its exact
bytes, and every exit to a model checks it. So a caller asks about the
pictures exactly as they will be sent.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Mapping, Optional, Sequence, Tuple, TypeVar

P = TypeVar("P")

logger = logging.getLogger(__name__)


class Reason(str, Enum):
    """Why a picture was refused (or that it was not). Closed: nothing else is ever said."""
    ALLOWED = "allowed"
    TAINTED_FIELD = "tainted_field_visible"
    NOT_PAINTED = "not_painted_first"            # not made by the one place that paints, then shrinks
    AX_UNAVAILABLE = "ax_unavailable"
    SECURE_TEXT_FIELD = "secure_text_field"
    SECURE_INPUT = "secure_input_active"
    SENSITIVE_APP = "sensitive_app_class"
    TOCTOU = "toctou_frame_changed"
    OCR_SECRET = "ocr_secret_detected"           # said by a reader after OCR (ghost_observation, stage 2)
    WINDOW_NOT_SHOWN = "window_not_shown"        # said by a reader: the window is not in the frame to cut out
    WINDOW_COVERED = "window_covered"            # said by a reader: another window overlaps it (its pixels would show)
    POLICY = "policy_unreadable"


@dataclass(frozen=True)
class FrameFacts:
    """What is known about one picture, gathered by its caller. Each check
    reads only its own fact; a fact not gathered is unknown (and a check that
    needs it refuses)."""
    images: Optional[Sequence[Any]] = None            # the pictures about to leave (secret_vault digests them)
    ax_view: Optional[Mapping[str, Any]] = None       # the worker's ``ax_view`` reply for the window shown
    secure_input: Optional[Any] = None                # ``secure_input.read()``
    bundle_id: Optional[str] = None                   # the window's app
    mark_before: Optional[Tuple[int, int]] = None     # the caller's mark before the checks
    mark_after: Optional[Tuple[int, int]] = None      # ... and after them (None: unknown)
    #: Where on screen each of *images* was cut, ``[x, y, w, h]`` (sight's crops); kept with its approval.
    regions: Optional[Sequence[Any]] = None


@dataclass(frozen=True)
class MaskGateVerdict:
    allowed: bool
    reason: Reason
    caller: str
    profile: str
    evaluated_checks: Tuple[str, ...] = ()
    #: A generic sentence for a person (the Mind's "withheld: ..."): never a
    #: title, a label or a value.
    detail: str = field(default="", compare=False)


Outcome = Optional[Tuple[Reason, str]]


def _tainted(facts: FrameFacts, gate: "_Gate") -> Outcome:
    from backend.core.secret_vault import frames_leave_unmasked
    held = frames_leave_unmasked(facts.images)
    return (Reason.TAINTED_FIELD, held) if held else None


def _painted_first(facts: FrameFacts, gate: "_Gate") -> Outcome:
    from backend.core.painted_pictures import all_painted
    if all_painted(facts.images):
        return None
    return Reason.NOT_PAINTED, "the picture was not made by the one place that paints out what stays home"


def _readable(view: Optional[Mapping[str, Any]]) -> bool:
    return isinstance(view, Mapping) and view.get("ok") is True and not view.get("truncated") \
        and isinstance(view.get("elements"), list)


def _ax_failure(facts: FrameFacts, gate: "_Gate") -> Outcome:
    if _readable(facts.ax_view):
        return None
    return Reason.AX_UNAVAILABLE, "the window's controls could not be read in full"


def _secure_field(facts: FrameFacts, gate: "_Gate") -> Outcome:
    view = facts.ax_view
    if not _readable(view):
        return None                       # unknown: refusing an unreadable view is ax_failure_fail_closed's
    if any(isinstance(e, Mapping) and e.get("secure") for e in view["elements"]):
        return Reason.SECURE_TEXT_FIELD, "a password field is on screen"
    return None


def _secure_input(facts: FrameFacts, gate: "_Gate") -> Outcome:
    enabled = getattr(facts.secure_input, "enabled", None)
    if enabled is False:
        return None
    return Reason.SECURE_INPUT, ("the keyboard is in secure entry" if enabled
                                 else "whether the keyboard is in secure entry cannot be told")


def _sensitive_app(facts: FrameFacts, gate: "_Gate") -> Outcome:
    from backend.core.protected_apps import is_protected_app

    bundle = (facts.bundle_id or "").strip()
    if not bundle:
        return Reason.SENSITIVE_APP, "the window's app cannot be told"
    if is_protected_app(bundle):
        return Reason.SENSITIVE_APP, "the window belongs to a protected app"
    return None


def _toctou(facts: FrameFacts, gate: "_Gate") -> Outcome:
    if facts.mark_before is not None and facts.mark_before == facts.mark_after:
        return None
    return Reason.TOCTOU, "the picture changed while it was being checked"


#: Every atomic check, by the name the policy composes profiles from.
CHECKS: Dict[str, Callable[[FrameFacts, "_Gate"], Outcome]] = {
    "painted_first": _painted_first,
    "tainted_fields": _tainted,
    "ax_failure_fail_closed": _ax_failure,
    "any_secure_field": _secure_field,
    "secure_input_active": _secure_input,
    "sensitive_app_class": _sensitive_app,
    "toctou_generation_check": _toctou,
}


@dataclass(frozen=True)
class _Gate:
    profiles: Mapping[str, Tuple[str, ...]]
    callers: Mapping[str, str]
    default_profile: str


class _Unreadable(ValueError):
    pass


def _strings(value: Any, what: str) -> Tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v.strip() for v in value):
        raise _Unreadable(f"{what} is not a list of names")
    return tuple(v.strip() for v in value)


def _gate() -> _Gate:
    """The policy's ``vision_egress.mask_gate``, checked whole. Raises
    :class:`_Unreadable` on anything missing or malformed."""
    from backend.core import policy_file

    declared = (policy_file.section("vision_egress") or {}).get("mask_gate")
    if not isinstance(declared, Mapping):
        raise _Unreadable("vision_egress.mask_gate is not in the policy")
    raw_profiles = declared.get("profiles")
    if not isinstance(raw_profiles, Mapping) or not raw_profiles:
        raise _Unreadable("mask_gate.profiles is missing")
    profiles: Dict[str, Tuple[str, ...]] = {}
    for name, checks in raw_profiles.items():
        listed = _strings(checks, f"profile {name!r}")
        unknown = [c for c in listed if c not in CHECKS]
        if unknown or not listed:
            raise _Unreadable(f"profile {name!r} names no check or an unknown one")
        profiles[str(name)] = listed
    callers = declared.get("callers")
    if not isinstance(callers, Mapping) or not all(isinstance(p, str) and p in profiles for p in callers.values()):
        raise _Unreadable("mask_gate.callers names a profile that is not declared")
    default = declared.get("default_unknown_caller")
    if not isinstance(default, str) or default not in profiles:
        raise _Unreadable("mask_gate.default_unknown_caller is not a declared profile")
    _sensitive_classes_readable()
    return _Gate(profiles, {str(k): v for k, v in callers.items()}, default)


def _sensitive_classes_readable() -> None:
    """The protected apps' policy patterns are read by their one reader
    (``protected_apps.sensitive_classes``); unreadable, the whole gate is."""
    from backend.core.protected_apps import sensitive_classes
    try:
        sensitive_classes()
    except ValueError as exc:
        raise _Unreadable(str(exc)) from exc


def profile_of(caller: str) -> Tuple[str, Tuple[str, ...]]:
    """The profile *caller* gets, and its checks. Raises :class:`_Unreadable`
    when the policy cannot be read."""
    gate = _gate()
    name = gate.callers.get(caller, gate.default_profile)
    return name, gate.profiles[name]


def evaluate_frame_egress(caller: str, facts: FrameFacts) -> MaskGateVerdict:
    """Whether the picture *facts* describes may go on, for *caller*. The
    profile's checks run in the policy's order; the first that refuses is the
    verdict. Never raises: a check that cannot be made refuses."""
    try:
        gate = _gate()
    except Exception as exc:  # noqa: BLE001 -- an unreadable policy refuses everything
        logger.warning("[FrameGate] %s: picture refused for %s: %s", Reason.POLICY.value, caller, exc)
        return MaskGateVerdict(False, Reason.POLICY, caller, "", (), "the screen policy cannot be read")
    profile = gate.callers.get(caller, gate.default_profile)
    evaluated = []
    for name in gate.profiles[profile]:
        evaluated.append(name)
        try:
            outcome = CHECKS[name](facts, gate)
        except Exception:  # noqa: BLE001 -- a check that cannot be made refuses, under its own name
            logger.debug("[FrameGate] check %s raised", name, exc_info=True)
            outcome = (_FAILED_AS[name], "the picture could not be checked")
        if outcome is not None:
            reason, detail = outcome
            logger.info("[FrameGate] picture refused for %s (%s): %s", caller, profile, reason.value)
            return MaskGateVerdict(False, reason, caller, profile, tuple(evaluated), detail)
    _approve(caller, profile, tuple(evaluated), facts)
    return MaskGateVerdict(True, Reason.ALLOWED, caller, profile, tuple(evaluated), "")


def _approve(caller: str, profile: str, checks: Tuple[str, ...], facts: FrameFacts) -> None:
    """An allowed verdict is the only way a screen picture gets the approval
    every exit asks for (``image_egress``): one for each of *facts.images*,
    its exact bytes, under the checks that cleared it."""
    from backend.core import image_egress
    image_egress.seal_screen(caller, profile, checks, facts.images, facts.regions)


def evaluate_payload_egress(caller: str, payload: Any) -> MaskGateVerdict:
    """:func:`evaluate_frame_egress` for every picture in *payload* exactly
    as it will be sent (``image_egress.pictures``), with nothing else known:
    for a caller whose profile reads the pictures alone (``tainted_fields``).
    Asked right before each send, so a conversation that sends its earlier
    screenshots again has each cleared again, under the epoch it leaves in."""
    from backend.core.image_egress import pictures
    return evaluate_frame_egress(caller, FrameFacts(images=pictures(payload)))


class PicturesWithheld(RuntimeError):
    """The screen gate refused the pictures a payload carries (:attr:`verdict` says why)."""

    def __init__(self, verdict: MaskGateVerdict) -> None:
        super().__init__(f"withheld: {verdict.reason.value}")
        self.verdict = verdict


def require_payload_egress(caller: str, payload: P) -> P:
    """:func:`evaluate_payload_egress`: *payload* itself when allowed (so a sender
    clears it where it hands it over), :class:`PicturesWithheld` when refused."""
    verdict = evaluate_payload_egress(caller, payload)
    if not verdict.allowed:
        raise PicturesWithheld(verdict)
    return payload


#: The reason a check refuses under when it cannot be made at all.
_FAILED_AS: Dict[str, Reason] = {
    "painted_first": Reason.NOT_PAINTED,
    "tainted_fields": Reason.TAINTED_FIELD,
    "ax_failure_fail_closed": Reason.AX_UNAVAILABLE,
    "any_secure_field": Reason.AX_UNAVAILABLE,
    "secure_input_active": Reason.SECURE_INPUT,
    "sensitive_app_class": Reason.SENSITIVE_APP,
    "toctou_generation_check": Reason.TOCTOU,
}


__all__ = ["CHECKS", "FrameFacts", "MaskGateVerdict", "PicturesWithheld", "Reason", "evaluate_frame_egress",
           "evaluate_payload_egress", "profile_of", "require_payload_egress"]

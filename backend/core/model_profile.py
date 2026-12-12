"""
model_profile - what each model's API accepts, declared once, and every request made to fit it.

A request is written for a job (a phase of the engine, a spoken turn). Which
MODEL finally answers it is decided later and by others: the job's tier in
the policy, an escalation after a failed repair, an operator's pin. What a
model's API accepts belongs to the model -- and until now it was written on
each job (``sampling: false`` on every phase tier, ``thinking`` chosen per
job), so it held only while the job's own model answered:

* a job asked with ``thinking: disabled`` and answered by a model that
  cannot turn thinking off was a 400 (the voice turn's cloud fallback on its
  heavier model);
* an operator's pin replaced the model and skipped the tier's settings, so a
  request built with a temperature and a thinking budget reached a model
  that takes neither;
* nothing anywhere knew that some models refuse a forced ``tool_choice``.

So the capability is declared per model (``model_profiles`` in the policy
file) and applied by ONE pure function, :func:`normalized`, after the model
is final -- by both places a Claude request is assembled
(``metered_claude.as_tiered`` for the engine,
``claude_lane_transport.request_from`` for the assistant).

WHAT A PROFILE SAYS
-------------------
``thinking``                the ``thinking.type`` values the model accepts
``thinking_off``            the one of them that means "do not think", if any
``thinking_off_max_effort`` the highest effort at which that is accepted
``default_effort``          the effort a request that names none runs at
``sampling``                whether ``temperature`` / ``top_p`` / ``top_k`` are taken
``forced_tool_choice``      whether ``tool_choice`` may force a tool (``any`` / ``tool``)

WHAT NORMALIZING DOES
---------------------
Only what the model would otherwise refuse, and each change is returned in
words (and said once per model): a thinking mode the model lacks becomes the
nearest it has (off -> its own off when the effort allows, else adaptive; a
budget -> adaptive, the budget dropped); sampling parameters are dropped; a
forced tool choice becomes ``auto`` (keeping ``disable_parallel_tool_use``).
It never changes the model, the effort, the words or the tools. A model the
policy has no profile for is sent as asked (said once): nothing is guessed.

The effort ladder is the API's own vocabulary, not a tunable.

Python 3.9+, ``from __future__ import annotations``. Pure but for the policy
read and the once-only log lines; NEVER raises.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

#: ``output_config.effort``, lowest first (the Messages API's vocabulary).
EFFORTS: Tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
ADAPTIVE, ENABLED, AUTO = "adaptive", "enabled", "auto"
_SAMPLING = ("temperature", "top_p", "top_k")
_FORCED = ("any", "tool")

#: What has been said already (one line per distinct thing).
_SAID: set = set()


def _say_once(text: str, *, warn: bool = False) -> None:
    if text not in _SAID:
        _SAID.add(text)
        (logger.warning if warn else logger.info)("[ModelProfile] %s", text)


@dataclass(frozen=True)
class Profile:
    """What one model's API accepts (module docstring)."""

    model: str
    thinking: Tuple[str, ...]
    thinking_off: str = ""
    thinking_off_max_effort: str = ""
    default_effort: str = ""
    sampling: bool = True
    forced_tool_choice: bool = True


def _profile_of(model: str, found: Mapping[str, Any]) -> Profile:
    thinking = tuple(str(t).strip() for t in (found["thinking"] or ()) if str(t).strip())
    off = str(found.get("thinking_off") or "").strip()
    off_max = str(found.get("thinking_off_max_effort") or "").strip()
    default_effort = str(found.get("default_effort") or "").strip()
    if not thinking:
        raise ValueError("thinking names no mode")
    if off and off not in thinking:
        raise ValueError(f"thinking_off {off!r} is not one of its thinking modes")
    for name, effort in (("thinking_off_max_effort", off_max), ("default_effort", default_effort)):
        if effort and effort not in EFFORTS:
            raise ValueError(f"{name} {effort!r} is not an effort ({', '.join(EFFORTS)})")
    for flag in ("sampling", "forced_tool_choice"):
        if not isinstance(found.get(flag), bool):
            raise ValueError(f"{flag} is true or false")
    return Profile(model=model, thinking=thinking, thinking_off=off, thinking_off_max_effort=off_max,
                   default_effort=default_effort, sampling=found["sampling"],
                   forced_tool_choice=found["forced_tool_choice"])


def profile(model: str) -> Optional[Profile]:
    """The policy's profile of *model*, or None: the policy names none for
    it, or the one it names does not hold (said once). NEVER raises."""
    name = str(model or "").strip()
    if not name:
        return None
    try:
        from backend.core import policy_file
        found = (policy_file.section("model_profiles") or {}).get(name)
    except Exception as exc:  # noqa: BLE001
        _say_once(f"model_profiles could not be read ({type(exc).__name__}): requests are sent as asked", warn=True)
        return None
    if found is None:
        _say_once(f"no profile for model {name!r}: its requests are sent as asked")
        return None
    try:
        return _profile_of(name, found)
    except Exception as exc:  # noqa: BLE001
        _say_once(f"the profile of {name!r} does not hold ({exc}): its requests are sent as asked", warn=True)
        return None


def effort_of(request: Mapping[str, Any], found: Profile) -> str:
    """The effort *request* runs at: the one it names (``output_config``, in
    the body or beside it), else the model's own default ("" when unknown)."""
    for holder in (request.get("extra_body"), request):
        config = holder.get("output_config") if isinstance(holder, Mapping) else None
        if isinstance(config, Mapping) and str(config.get("effort") or "").strip():
            return str(config["effort"]).strip()
    return found.default_effort


def _off_allowed(found: Profile, effort: str) -> bool:
    """May this model's thinking be off at *effort*? (No ceiling: always. An
    effort that is not on the ladder: not shown to be allowed.)"""
    if not found.thinking_off:
        return False
    if not found.thinking_off_max_effort:
        return True
    return effort in EFFORTS and EFFORTS.index(effort) <= EFFORTS.index(found.thinking_off_max_effort)


def _fit_thinking(request: Dict[str, Any], found: Profile, changes: List[str]) -> None:
    from backend.core import untrusted_thinking_guard as utg

    verdict = utg.inspect_request(request)
    asked = request.get("thinking")
    if verdict.must_enforce_thinking:
        kept = (
            {k: v for k, v in asked.items() if k == "display"}
            if isinstance(asked, Mapping)
            else {}
        )
        mode = str(asked.get("type") or "").strip() if isinstance(asked, Mapping) else ""
        prior_label = mode or "omitted"
        # Preserve budget-mode ("enabled") when the model natively supports it and
        # the caller asked for "enabled" (or the model has no "adaptive" mode),
        # flooring budget_tokens up to min_budget_tokens.
        if ENABLED in found.thinking and (mode == ENABLED or ADAPTIVE not in found.thinking):
            cur_budget = 0
            if isinstance(asked, Mapping) and "budget_tokens" in asked:
                try:
                    cur_budget = int(asked["budget_tokens"])
                except (TypeError, ValueError):
                    cur_budget = 0
            eff_budget = max(cur_budget, verdict.policy.min_budget_tokens)
            target_enabled: Dict[str, Any] = {"type": ENABLED, "budget_tokens": eff_budget, **kept}
            if mode != ENABLED or cur_budget < verdict.policy.min_budget_tokens:
                request["thinking"] = target_enabled
                changes.append(
                    f"thinking {prior_label} -> {ENABLED}(budget_tokens={eff_budget}) "
                    f"(untrusted input requires deliberative thinking: {verdict.reason})"
                )
            cur_max = int(request.get("max_tokens") or 0)
            needed_max = max(verdict.policy.min_max_tokens_with_thinking, eff_budget + 256)
            if 0 < cur_max < needed_max:
                request["max_tokens"] = needed_max
            return
        if ADAPTIVE in found.thinking:
            target_thinking: Dict[str, Any] = {"type": ADAPTIVE, **kept}
            if asked != target_thinking:
                request["thinking"] = target_thinking
                changes.append(
                    f"thinking {prior_label} -> {ADAPTIVE} "
                    f"(untrusted input requires deliberative thinking: {verdict.reason})"
                )
            cur_max = int(request.get("max_tokens") or 0)
            if 0 < cur_max < verdict.policy.min_max_tokens_with_thinking:
                request["max_tokens"] = verdict.policy.min_max_tokens_with_thinking
            return

    if not isinstance(asked, Mapping):
        return
    mode = str(asked.get("type") or "").strip()
    wants_off = mode in ("disabled", "between_tools") or (bool(found.thinking_off) and mode == found.thinking_off)
    effort = effort_of(request, found)
    if wants_off:
        if _off_allowed(found, effort):
            if mode != found.thinking_off:
                changes.append(f"thinking {mode} -> {found.thinking_off} (this model's way to not think)")
            elif len(asked) > 1:
                changes.append(f"thinking {mode}: its other fields dropped (off takes none)")
            request["thinking"] = {"type": found.thinking_off}       # the model's own "off" takes no other field
            return
        fitted = ADAPTIVE if ADAPTIVE in found.thinking else found.thinking[0]
        request["thinking"] = {"type": fitted}
        why = (f"it cannot be off at effort {effort or 'unknown'}" if found.thinking_off
               else "this model always thinks")
        changes.append(f"thinking {mode} -> {fitted} ({why})")
        return
    if mode in found.thinking:
        return
    fitted = ADAPTIVE if ADAPTIVE in found.thinking else found.thinking[0]
    kept = {k: v for k, v in asked.items() if k == "display"}
    request["thinking"] = {"type": fitted, **kept}
    dropped = " (its budget is not taken)" if "budget_tokens" in asked else ""
    changes.append(f"thinking {mode or 'unnamed'} -> {fitted}{dropped}")


def _fit_sampling(request: Dict[str, Any], found: Profile, changes: List[str]) -> None:
    if found.sampling:
        return
    dropped = [knob for knob in _SAMPLING if request.pop(knob, None) is not None]
    if dropped:
        changes.append(f"{', '.join(dropped)} dropped (this model takes no sampling parameters)")


def _fit_tool_choice(request: Dict[str, Any], found: Profile, changes: List[str]) -> None:
    choice = request.get("tool_choice")
    if found.forced_tool_choice or not isinstance(choice, Mapping):
        return
    kind = str(choice.get("type") or "").strip()
    if kind not in _FORCED:
        return
    fitted: Dict[str, Any] = {"type": AUTO}
    if "disable_parallel_tool_use" in choice:
        fitted["disable_parallel_tool_use"] = choice["disable_parallel_tool_use"]
    request["tool_choice"] = fitted
    named = f" {choice.get('name')!r}" if kind == "tool" and choice.get("name") else ""
    changes.append(f"tool_choice {kind}{named} -> auto (this model does not take a forced tool: the prompt must ask for it)")


def normalized(request: Mapping[str, Any], *, job: str = "") -> Tuple[Dict[str, Any], List[str]]:
    """*request* as its model's API accepts it, and what was changed, in
    words. The model is the request's own (``model``): call this after it is
    final. A model with no profile, or a request with none: unchanged.
    The input is never mutated. NEVER raises."""
    out = dict(request)
    try:
        found = profile(str(out.get("model") or ""))
        if found is None:
            return out, []
        changes: List[str] = []
        _fit_thinking(out, found, changes)
        _fit_sampling(out, found, changes)
        _fit_tool_choice(out, found, changes)
        for change in changes:
            _say_once(f"{found.model}{f' ({job})' if job else ''}: {change}")
        return out, changes
    except Exception:  # noqa: BLE001 -- the request is sent as asked; the provider says what it refuses
        logger.debug("[ModelProfile] not normalized", exc_info=True)
        return dict(request), []


def reset_for_tests() -> None:
    _SAID.clear()


__all__ = ["EFFORTS", "Profile", "effort_of", "normalized", "profile", "reset_for_tests"]

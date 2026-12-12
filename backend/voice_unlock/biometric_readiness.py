"""
biometric_readiness -- is the voice check good enough, judged against the
operator's own targets, per device and level?

WHY
---
The calibration, identity and liveness evaluations report numbers: a
false-accept rate and its upper bound, false-reject rates, replays accepted.
None of them says whether those numbers MEET the operator's targets
(2026-11-09: false accepts at most 0.2 % for actions and 1 % for reads; the
owner refused at most 5 % for actions), or what evidence is missing before
they could. Read side by side, a 0.19 % false-accept rate measured only
against synthetic system voices, with a 95 % upper bound of 0.43 %, looked
like a pass. It is not one.

WHAT
----
:func:`assess` takes the three evaluations as they are computed
(``voiceprint_calibration.derive`` / ``identity_report`` /
``liveness_report``) and gives a verdict for each criterion:

* ``PASS``      -- shown, with the 95 % upper bound inside the target;
* ``FAIL``      -- the measurement itself is outside the target, or a person
                   or a replay got in;
* ``NOT SHOWN`` -- no failure measured, but the evidence cannot show a pass:
                   synthetic impostors only, too few samples for the bound,
                   no replays. Each says what to capture next.

A device is READY for a level only when every criterion for it passes. An
unproven criterion is never rounded up.

It judges; it does not act. No threshold is moved, nothing is enforced, and
nothing is written: the report runs the evaluations in memory on the
evidence as it is now, and says when the recorded calibration (what the gate
reads) is behind that evidence.

The targets are ``voiceprint_calibration.target_far`` and ``max_frr``; the
bounds are that module's Wilson bound. Nothing here has a number of its own.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

PASS = "PASS"
FAIL = "FAIL"
NOT_SHOWN = "NOT SHOWN"


@dataclass(frozen=True)
class Criterion:
    name: str
    verdict: str
    detail: str
    next_step: str = ""


@dataclass
class DeviceReadiness:
    device: str
    level: str
    criteria: List[Criterion] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return bool(self.criteria) and all(c.verdict == PASS for c in self.criteria)

    @property
    def verdict(self) -> str:
        if self.ready:
            return "READY"
        return FAIL if any(c.verdict == FAIL for c in self.criteria) else NOT_SHOWN


def _cal():
    from backend.voice_unlock import voiceprint_calibration as vc

    return vc


def samples_to_show(rate_cap: float) -> int:
    """The fewest trials, all without an error, whose 95 % upper bound is
    inside *rate_cap*: what "enough samples" means for that cap."""
    upper = _cal()._wilson_upper
    lo, hi = 1, 1
    while upper(0, hi) > rate_cap:
        lo, hi = hi, hi * 2
        if hi > 10_000_000:
            return hi
    while lo < hi:
        mid = (lo + hi) // 2
        if upper(0, mid) <= rate_cap:
            hi = mid
        else:
            lo = mid + 1
    return hi


def _pct(x: Optional[float]) -> str:
    return "-" if x is None else f"{x:.2%}"


def rate_against_cap(name: str, rate: Optional[float], n: int, cap: Optional[float], what: str,
                      capture: str) -> Optional[Criterion]:
    """A rate measured on *n* trials judged against *cap*, by its upper bound."""
    if cap is None:
        return None
    if rate is None or n <= 0:
        return Criterion(name, NOT_SHOWN, f"no {what} measured (cap {_pct(cap)})", capture)
    k = round(rate * n)
    upper = _cal()._wilson_upper(k, n)
    detail = f"{_pct(rate)} of {n} {what} (95% upper {_pct(upper)}, cap {_pct(cap)})"
    if rate > cap:
        return Criterion(name, FAIL, detail)
    if upper > cap:
        need = samples_to_show(cap) if k == 0 else None
        more = f"; at least {need} with none refused would show it" if need else ""
        return Criterion(name, NOT_SHOWN, detail + more, capture)
    return Criterion(name, PASS, detail)


def _identity_far(level: str, lv: Optional[Dict[str, Any]], channel_level: Dict[str, Any]) -> Criterion:
    target = _cal().target_far(level)
    name = "false accepts (people)"
    if lv is None:
        far, up = channel_level.get("far"), channel_level.get("far_upper95")
        if channel_level.get("threshold") is None:
            return Criterion(name, NOT_SHOWN, channel_level.get("reason") or "not calibrated",
                             "enroll_voiceprint impostors")
        return Criterion(name, NOT_SHOWN,
                         f"{_pct(far)} against synthetic voices only (95% upper {_pct(up)}, target {_pct(target)})",
                         "adversarial capture --kind human")
    if lv.get("human_breaches"):
        return Criterion(name, FAIL, f"{len(lv['human_breaches'])} clip(s) from a person at or above the threshold")
    if lv.get("basis") != "human+synthetic":
        up = channel_level.get("far_upper95")
        return Criterion(name, NOT_SHOWN,
                         f"modelled on synthetic voices only (channel FAR 95% upper {_pct(up)}, target {_pct(target)})",
                         "adversarial capture --kind human")
    people = ((lv.get("human_model") or {}).get("people"))
    return Criterion(name, PASS, f"threshold set at target {_pct(target)} by a model of {people} people, "
                                 "none of whose clips reach it")


def _liveness(level: str, model: Optional[Dict[str, Any]]) -> List[Criterion]:
    vc = _cal()
    target, cap = vc.target_far(level), vc.max_frr(level)
    capture = "adversarial capture --kind replay --source <the loudspeaker>"
    if model is None or not model.get("derivable"):
        why = (model or {}).get("why") or "no live or replay evidence through this device"
        return [Criterion("replays accepted", NOT_SHOWN, why, capture)]
    lv = (model.get("levels") or {}).get(level) or {}
    out: List[Criterion] = []
    hold = model.get("source_holdout") or {}
    acc = lv.get("apcer_in_sample")
    if hold.get("breaches"):
        out.append(Criterion("replays accepted", FAIL,
                             f"{len(hold['breaches'])} replay(s) from a held-out source get in"))
    elif acc is not None and acc > target:
        out.append(Criterion("replays accepted", FAIL, f"{_pct(acc)} of replays (target {_pct(target)})"))
    elif not hold.get("checked"):
        out.append(Criterion("replays accepted", NOT_SHOWN,
                             f"{_pct(acc)} in sample; unseen loudspeakers not checked ({hold.get('why')})",
                             "replays from a second loudspeaker (--source)"))
    else:
        out.append(Criterion("replays accepted", PASS,
                             f"{_pct(acc)} in sample, and no replay from a held-out source passes"))
    c = rate_against_cap("owner refused as a replay", lv.get("frr"), int(model.get("live") or 0), cap,
                          "live captures", "adversarial capture --kind genuine")
    if c is not None:
        out.append(c)
    return out


def assess(calibration: Dict[str, Any], identity: Optional[Dict[str, Any]],
           liveness: Optional[Dict[str, Any]]) -> List[DeviceReadiness]:
    """Every device and level, judged. Pure: the evaluations are its inputs."""
    vc = _cal()
    levels = calibration.get("levels") or {}
    devices: Dict[str, Dict[str, Any]] = {}
    for d in ((identity or {}).get("devices") or {}).values():
        devices.setdefault(str(d["device"].get("name")), {})["identity"] = d
    for m in ((liveness or {}).get("models") or {}).values():
        devices.setdefault(str(m.get("device")), {})["liveness"] = m
    if not devices:
        devices["(every device)"] = {}
    out: List[DeviceReadiness] = []
    for name, ev in sorted(devices.items()):
        ident = ev.get("identity")
        for level in vc.LEVELS:
            r = DeviceReadiness(name, level)
            lv = ((ident or {}).get("levels") or {}).get(level)
            r.criteria.append(_identity_far(level, lv, levels.get(level) or {}))
            if ident is not None and ident.get("needs"):
                r.criteria.append(Criterion("owner refused", NOT_SHOWN, "device not mapped", ident["needs"]))
            else:
                n = int((ident or {}).get("genuine") or calibration.get("n_genuine") or 0)
                frr = (lv or {}).get("frr_unconditional", (levels.get(level) or {}).get("frr"))
                c = rate_against_cap("owner refused", frr, n, vc.max_frr(level), "owner samples",
                                      "adversarial capture --kind genuine (on this device)")
                if c is not None:
                    r.criteria.append(c)
            if level == vc.LEVEL_ACT:
                r.criteria.extend(_liveness(level, ev.get("liveness")))
            out.append(r)
    return out


def current(speaker: str, channel: str, *, view: Any = None) -> Dict[str, Any]:
    """The evaluations on the evidence as it is now (memory only, nothing
    recorded), the assessment, and whether the recorded calibration -- what
    the gate reads -- agrees with them. NEVER raises."""
    vc = _cal()
    try:
        if view is None:
            view = vc.get_voiceprint_projection()
        view.refresh()
        state = view.channel(speaker, channel)
        if state is None:
            return {"error": f"{speaker} has no voiceprint on {channel}"}
        gen = vc.genuine_scores(state)
        imp, _ = vc.impostor_scores(view, channel, state.active)
        derived = vc.derive(gen, imp)
        ident = vc.identity_report(state, view, channel, gen)
        live = vc.liveness_report(state, view, channel)
        rec = view.calibration(speaker, channel)
        stats = (rec or {}).get("stats") or {}
        now = {**derived, "template_seq": state.active.seq, "identity": ident, "liveness": live}
        return {"assessment": assess(derived, ident, live), "recorded_seq": (rec or {}).get("seq"),
                "recorded_current": rec is not None and vc._same(stats, now)}
    except Exception as exc:  # noqa: BLE001 -- a report never takes anything down
        return {"error": f"{type(exc).__name__}: {exc}"}


def render(result: Dict[str, Any]) -> List[str]:
    if result.get("error"):
        return [f"readiness: not assessed -- {result['error']}"]
    vc = _cal()
    targets = ", ".join(f"{lv} false accepts {_pct(vc.target_far(lv))}" for lv in vc.LEVELS)
    caps = ", ".join(f"{lv} owner refused {_pct(vc.max_frr(lv))}" for lv in vc.LEVELS if vc.max_frr(lv) is not None)
    out = [f"readiness against the targets ({targets}; {caps}) -- judged by 95% upper bounds; nothing is enforced:"]
    if not result.get("recorded_current"):
        out.append(f"  the recorded calibration (v{result.get('recorded_seq', '-')}, what the gate reads) is behind "
                   "this evidence; it is re-derived with the next capture")
    for r in result["assessment"]:
        out.append(f"  {r.device} / {r.level}: {r.verdict}")
        for c in r.criteria:
            out.append(f"    {c.verdict:<9} {c.name}: {c.detail}" + (f"  -> {c.next_step}" if c.next_step else ""))
    return out


__all__ = ["Criterion", "DeviceReadiness", "FAIL", "NOT_SHOWN", "PASS", "assess", "current", "render",
           "samples_to_show"]

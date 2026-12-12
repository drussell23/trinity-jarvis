"""
vision_sense - what JARVIS's own display shows to be systematic: the sight sense (Senses -> O+V, item 7).

The kernel observes its own display (``backend/vision/observation_service``,
Ferrari PR2-5b) and keeps each observation as structure only
(``backend/vision/observation_ledger``): the screen gate's verdict in its
closed vocabulary, the window's app, the frame's place in its stream, the
run it was seen in, and the NAMES of the kept frame and redacted text. This
sense READS that ledger through its own reader -- O+V's one read of the
desktop for it (``tests/host_paths.py`` OV_ENGINE_READS) -- and finds what
RECURS ACROSS RUNS, on the one engine (``sense_sensor``):

* **refused** -- a window the gate refused for a reason that is a DEFECT
  when it recurs (the policy's ``refused``: its controls unreadable, a window
  not in its frame, windows overlapping, one never still for its checks),
  keyed by the reason and the window's app. A refusal that is right (secure
  input, a password field, a sensitive app) is not named, and weighs nothing.
* **shown** -- a clean frame whose redacted text carries a label of the
  policy's deterministic screen-defect patterns (``vision_sense.patterns`` in
  ``brain_selection_policy.yaml``: tracebacks, panics, crashes, modal errors,
  linter diagnostics, or any pattern declared there), keyed by the label and
  the app. Patterns are compiled once per policy change and hot-reloaded
  automatically; when patterns change at runtime, cached file labels are
  re-evaluated on the next pass. The text is read by the runtime's reader,
  off the loop, only to give those labels: it is never kept, carried,
  described or proposed (the design's rule: observed text never enters a
  goal, a prompt or a fixture). Pixels are never read here.

* **looks** -- the looks a turn asked for ("what's on my screen": caller
  ``mind``), read from the turn trace's own reader (``turn_trace.records``,
  as the body's sense): withheld at the gate for a defect, let through and
  never answered (the closed failure), on a turn whose words the user had to
  correct (``hearing_outcomes``, joined by the words' id), or followed in the
  same turn by a hands operation that ended in error. A look is called used
  or corrected ONLY where one of those signals exists; otherwise nothing is
  claimed (the design's rule). Keyed by what showed it, and by the look's role.

Between passes, :meth:`VisionSense.watch` names the observation ledger and
the turn trace, so the sense engine wakes on kernel ``file_watch``
notifications rather than waiting out the poll interval.

A record without a run id counts for nothing (as the body's sense). Each
finding's weight is the policy's for its kind, so the rank is recurrence x
severity. What it PROPOSES is nothing yet: a sight finding is reported
(``/senses``, the log) in every mode -- a proposal needs a target file and a
declared class of goal, and a screen's state names neither.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any, Dict, Iterable, List, Mapping, Optional, Pattern, Sequence, Tuple

from backend.core.ouroboros.governance.intake.sensors.sense_sensor import Sense, SenseCluster, clustered
from backend.vision import observation_ledger

logger = logging.getLogger("Ouroboros.VisionSense")

REFUSED, SHOWN = "refused", "shown"
#: The looks a turn asked for (``turn_trace.looked``), by what they show:
#: withheld at the gate for a defect, let through and never answered, on a
#: turn the user had to say again, or followed by a hands operation of the
#: same turn that ended in error.
LOOK_WITHHELD, LOOK_FAILED, LOOK_CORRECTED, LOOK_HANDS_FAILED = (
    "look_withheld", "look_failed", "look_corrected", "look_hands_failed")
#: Where read() carries a look (a record of its own, beside the observations).
LOOK = "look"
_HANDS_OP = "hands.op"
#: Where a record's text labels are carried (read() adds them; never the text).
LABELS = "text_labels"
_UNKNOWN_APP = "-"
_LABEL_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_REGEX_FLAGS: Dict[str, int] = {
    "ignorecase": re.IGNORECASE,
    "dotall": re.DOTALL,
    "multiline": re.MULTILINE,
}
_SAID: set = set()
_COMPILE_LOCK = threading.Lock()
_COMPILED_CACHE: Dict[str, Any] = {}


def _say_once(key: str, problem: str) -> None:
    """*problem* said once while *key* holds (said again once it stopped holding)."""
    if key not in _SAID:
        _SAID.add(key)
        logger.warning("[VisionSense] %s", problem)


def _parse_flag_mask(raw_flags: Any, label: str) -> int:
    if raw_flags is None:
        return 0
    if isinstance(raw_flags, (str, bytes)) or not isinstance(raw_flags, Sequence):
        raise ValueError(f"vision_sense.patterns.{label}.flags must be a sequence of flag names")
    mask = 0
    for item in raw_flags:
        key = str(item or "").strip().lower()
        if key not in _REGEX_FLAGS:
            allowed = ", ".join(sorted(_REGEX_FLAGS))
            raise ValueError(f"vision_sense.patterns.{label}.flags names {item!r}, not one of {allowed}")
        mask |= _REGEX_FLAGS[key]
    return mask


def _compile_declared_patterns(
    declared: Any,
) -> Tuple[Dict[str, Pattern[str]], Tuple[Tuple[str, str, int], ...]]:
    """Validate and compile ``vision_sense.patterns``, memoized by structural signature."""
    if not isinstance(declared, Mapping) or not declared:
        raise ValueError("vision_sense.patterns is not a mapping of labels to regex specs")
    spec_sig: List[Tuple[str, str, int]] = []
    for raw_name, raw_spec in declared.items():
        name = str(raw_name or "").strip()
        if not _LABEL_NAME.match(name):
            raise ValueError(f"vision_sense.patterns label {raw_name!r} is not a valid identifier")
        if isinstance(raw_spec, str):
            expr, mask = raw_spec, 0
        elif isinstance(raw_spec, Mapping):
            raw_expr = raw_spec.get("regex")
            if not isinstance(raw_expr, str) or not raw_expr:
                raise ValueError(f"vision_sense.patterns.{name}.regex must be a non-empty string")
            expr = raw_expr
            mask = _parse_flag_mask(raw_spec.get("flags"), name)
        else:
            raise ValueError(f"vision_sense.patterns.{name} must be a regex string or mapping")
        if not expr:
            raise ValueError(f"vision_sense.patterns.{name} regex is empty")
        spec_sig.append((name, expr, mask))
    signature = tuple(spec_sig)
    with _COMPILE_LOCK:
        if _COMPILED_CACHE.get("sig") == signature:
            return dict(_COMPILED_CACHE["patterns"]), signature
    compiled: Dict[str, Pattern[str]] = {}
    for name, expr, mask in signature:
        try:
            compiled[name] = re.compile(expr, mask)
        except re.error as exc:
            raise ValueError(f"vision_sense.patterns.{name} invalid regex: {exc}") from exc
    with _COMPILE_LOCK:
        _COMPILED_CACHE["sig"] = signature
        _COMPILED_CACHE["patterns"] = compiled
    return dict(compiled), signature


def compiled_patterns() -> Dict[str, Pattern[str]]:
    """The active compiled deterministic patterns from ``vision_sense.patterns``
    in ``brain_selection_policy.yaml`` ({} when unreadable). NEVER raises."""
    try:
        from backend.core import policy_file
        found = policy_file.section("vision_sense")
        patterns, _ = _compile_declared_patterns(found.get("patterns"))
        _SAID.discard("patterns")
        return patterns
    except Exception as exc:  # noqa: BLE001
        _say_once("patterns", f"vision_sense.patterns invalid ({exc}): no text labels active")
        return {}


def labels_of(text: str, *, patterns: Optional[Mapping[str, Pattern[str]]] = None) -> List[str]:
    """The deterministic labels of *text* -- evaluated in policy declaration
    order against ``vision_sense.patterns``. Empty text or unreadable policy
    yields ``[]``. NEVER raises."""
    if not text:
        return []
    active = compiled_patterns() if patterns is None else patterns
    return [name for name, pattern in active.items() if pattern.search(text)]


def known_labels() -> Tuple[str, ...]:
    """Every deterministic label currently declared in ``vision_sense.patterns``."""
    return tuple(compiled_patterns())


def _weights(found: Any, allowed: Sequence[str], what: str) -> Dict[str, float]:
    if not isinstance(found, Mapping) or not found:
        raise ValueError(f"vision_sense.{what} is not a mapping of names to weights")
    out: Dict[str, float] = {}
    for name, weight in found.items():
        if name not in allowed:
            raise ValueError(f"vision_sense.{what} names {name!r}, which is not one of {', '.join(allowed)}")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight <= 0:
            raise ValueError(f"vision_sense.{what}.{name} is not a positive weight")
        out[str(name)] = float(weight)
    return out


def _look_weights(found: Any, defects: Sequence[str]) -> Dict[str, Any]:
    """``vision_sense.looks``, validated against each signal's own closed
    vocabulary: the gate's reasons, ``turn_trace``'s look failures and
    ``hearing_outcomes``' outcomes."""
    from backend.core import turn_trace
    from backend.voice import hearing_outcomes

    if not isinstance(found, Mapping):
        raise ValueError("vision_sense.looks is not a mapping")
    failures = tuple(f for f in turn_trace.LOOK_FAILURES if f != "withheld")
    # Every outcome the hearing ledger keeps: its confirm-back answers (tier
    # A) and the correction a repeat implies (tier B).
    outcomes = tuple(hearing_outcomes.TIER_A) + (hearing_outcomes.IMPLICIT_CORRECTION,)
    hands = found.get("hands_failed")
    if isinstance(hands, bool) or not isinstance(hands, (int, float)) or hands <= 0:
        raise ValueError("vision_sense.looks.hands_failed is not a positive weight")
    return {"withheld": _weights(found.get("withheld"), defects, "looks.withheld"),
            "failed": _weights(found.get("failed"), failures, "looks.failed"),
            "corrected": _weights(found.get("corrected"), outcomes, "looks.corrected"),
            "hands_failed": float(hands)}


def look_records(turns: Sequence[Any], outcomes: Sequence[Any]) -> List[Dict[str, Any]]:
    """Each look of *turns* (``turn_trace.records()``) as a record of its
    own: the gate's caller, profile and reason, what it was for, how it
    ended -- and whether it was USED or CORRECTED, only where a signal says
    so: *outcomes* (``hearing_outcomes.records()``) holding an outcome for
    the words the turn answered (``corrected``: that outcome), or a
    ``hands.op`` of the same turn begun after the look (``hands``: "error"
    when one ended in error, else "ok"). Neither signal: no claim (absent).
    Structure only, as both ledgers keep it. NEVER raises."""
    said: Dict[str, List[str]] = {}
    for o in outcomes or ():
        if isinstance(o, Mapping) and o.get("turn"):
            said.setdefault(str(o["turn"]), []).append(str(o.get("outcome") or ""))
    out: List[Dict[str, Any]] = []
    for t in turns or ():
        if not isinstance(t, Mapping):
            continue
        for look in t.get("looks") or ():
            if not isinstance(look, Mapping):
                continue
            entry: Dict[str, Any] = {LOOK: dict(look), "session": str(t.get("session") or ""),
                                     "turn_id": str(t.get("turn_id") or "")}
            corrected = said.get(str(t.get("utterance") or "")) if t.get("utterance") else None
            if corrected:
                entry["corrected"] = tuple(corrected)
            try:
                after = float(look.get("at_ms") or 0.0)
            except (TypeError, ValueError):
                after = 0.0
            ops = [sp for sp in t.get("spans") or () if isinstance(sp, Mapping) and sp.get("name") == _HANDS_OP
                   and isinstance(sp.get("start_ms"), (int, float)) and sp["start_ms"] >= after]
            if ops:
                entry["hands"] = "error" if any(sp.get("status") == "error" for sp in ops) else "ok"
            out.append(entry)
    return out


def policy() -> Optional[Dict[str, Any]]:
    """``vision_sense``, validated; None when it does not hold (the sense finds nothing, said once)."""
    try:
        from backend.core import policy_file
        found = policy_file.section("vision_sense")
        out: Dict[str, Any] = {
            "enabled": found["enabled"],
            "poll_interval_s": float(found["poll_interval_s"]),
            "min_sessions": int(found["min_sessions"]),
            "min_recurrence": int(found["min_recurrence"]),
            "max_proposals": int(found["max_proposals"]),
        }
        if not isinstance(out["enabled"], bool):
            raise ValueError("enabled is not yes or no")
        if (
            out["poll_interval_s"] <= 0
            or out["min_sessions"] < 1
            or out["min_recurrence"] < 1
            or out["max_proposals"] < 1
        ):
            raise ValueError("positive interval, minimums and cap")
        patterns, _ = _compile_declared_patterns(found.get("patterns"))
        defects = [r for r in observation_ledger.reasons() if r != "allowed"]
        out["refused"] = _weights(found.get("refused"), defects, "refused")
        out["shown"] = _weights(found.get("shown"), tuple(patterns), "shown")
        out["looks"] = _look_weights(found.get("looks"), defects)
        _SAID.discard("policy")
        _SAID.discard("patterns")
        return out
    except Exception as exc:  # noqa: BLE001
        _say_once("policy", f"vision_sense is not in the policy ({exc}): nothing is found")
        return None


def _entries(found: Mapping[str, Any]) -> Any:
    refused, shown, looks = found["refused"], found["shown"], found["looks"]

    def entries(record: Mapping[str, Any]) -> Iterable[Tuple[Tuple[Any, ...], float, Any]]:
        if not record.get("session"):
            return
        look = record.get(LOOK)
        if isinstance(look, Mapping):
            yield from _look_entries(record, look, looks)
            return
        app = str(record.get("bundle_id") or _UNKNOWN_APP)
        if not record.get("allowed"):
            reason = str(record.get("reason") or "")
            if reason in refused:
                yield ((REFUSED, reason, app), refused[reason], None)
            return
        for label in record.get(LABELS) or ():
            if label in shown:
                yield ((SHOWN, str(label), app), shown[label], None)
    return entries


def _look_entries(record: Mapping[str, Any], look: Mapping[str, Any],
                  looks: Mapping[str, Any]) -> Iterable[Tuple[Tuple[Any, ...], float, Any]]:
    role = str(look.get("role") or _UNKNOWN_APP)
    reason = str(look.get("reason") or "")
    if reason != "allowed":
        if reason in looks["withheld"]:
            yield ((LOOK_WITHHELD, reason, str(look.get("caller") or _UNKNOWN_APP)), looks["withheld"][reason], None)
        return
    failure = str(look.get("failure") or "")
    if not look.get("ok") and failure in looks["failed"]:
        yield ((LOOK_FAILED, failure, role), looks["failed"][failure], None)
    for outcome in dict.fromkeys(record.get("corrected") or ()):
        if outcome in looks["corrected"]:
            yield ((LOOK_CORRECTED, outcome, role), looks["corrected"][outcome], None)
    if record.get("hands") == "error":
        yield ((LOOK_HANDS_FAILED, "hands.op", role), looks["hands_failed"], None)


def clusters(records: Sequence[Any], found: Mapping[str, Any]) -> List[SenseCluster]:
    """What recurs on JARVIS's display, best (most weight) first."""
    return clustered(records, _entries(found), min_sessions=found["min_sessions"],
                     min_recurrence=found["min_recurrence"])


def describe(cluster: SenseCluster) -> str:
    """One line a person can read: structure only (the kind, the gate's word or
    the label, the app), never what the screen said."""
    kind, what, app = cluster.key
    times = f"{cluster.recurrence} times in {len(cluster.sessions)} runs"
    where = "an unknown app" if app == _UNKNOWN_APP else app
    if kind == REFUSED:
        return f"sight: windows of {where} refused at the screen gate ({what}): {times}"
    role = "a look" if app == _UNKNOWN_APP else f"a {app} look"
    if kind == LOOK_WITHHELD:
        return f"sight: looks asked of the screen gate as {app} withheld ({what}): {times}"
    if kind == LOOK_FAILED:
        return f"sight: {role} let through and never answered ({what.replace('_', ' ')}): {times}"
    if kind == LOOK_CORRECTED:
        return f"sight: {role} on a turn the user had to correct ({what.replace('_', ' ')}): {times}"
    if kind == LOOK_HANDS_FAILED:
        return f"sight: {role} followed by a hands operation that failed: {times}"
    return f"sight: {where} showed {what.replace('_', ' ')} on JARVIS's display: {times}"


class VisionSense(Sense):
    """The observation ledger, as the engine's declaration: findings only (module docstring)."""

    name = "sight"
    source = "vision_sense"
    proposes = False

    def __init__(self) -> None:
        #: Each kept text's labels, by its file name (a kept file never changes;
        #: only names still in the ledger are held, invalidated if patterns hot-reload).
        self._labels: Dict[str, Tuple[str, ...]] = {}
        self._pattern_sig: Optional[Tuple[Tuple[str, str, int], ...]] = None

    def policy(self) -> Optional[Dict[str, Any]]:
        return policy()

    def watch(self) -> Sequence[Any]:
        """The observation ledger and the turn trace: a kernel file-watch
        notification of either starts the next pass early."""
        from backend.core import turn_trace
        return (observation_ledger.ledger_path(), turn_trace.trace_path())

    def read(self) -> Sequence[Any]:
        """The ledger's records, each clean one with the labels of its text
        (read by the runtime's reader, here, off the loop; never carried)."""
        try:
            from backend.core import policy_file
            active_patterns, sig = _compile_declared_patterns(
                policy_file.section("vision_sense").get("patterns"),
            )
            _SAID.discard("patterns")
        except Exception as exc:  # noqa: BLE001
            _say_once("patterns", f"vision_sense.patterns invalid ({exc}): no text labels active")
            active_patterns, sig = {}, ()
        if sig != self._pattern_sig:
            self._labels.clear()
            self._pattern_sig = sig
        records = observation_ledger.records()
        held: Dict[str, Tuple[str, ...]] = {}
        out: List[Dict[str, Any]] = []
        for record in records:
            if not isinstance(record, Mapping):
                continue
            entry = dict(record)
            name = entry.get("text_file")
            if entry.get("allowed") and isinstance(name, str) and name:
                labels = self._labels.get(name)
                if labels is None:
                    text = observation_ledger.text_of(entry)
                    labels = tuple(labels_of(text, patterns=active_patterns)) if text else ()
                held[name] = labels
                entry[LABELS] = labels
            out.append(entry)
        self._labels = held
        from backend.core import turn_trace
        from backend.voice import hearing_outcomes
        return out + look_records(turn_trace.records(), hearing_outcomes.records())

    def clusters(self, records: Sequence[Any], found: Mapping[str, Any]) -> List[SenseCluster]:
        return clusters(records, found)

    def describe(self, cluster: SenseCluster) -> str:
        return describe(cluster)

    def proposal(self, cluster: SenseCluster, found: Mapping[str, Any]) -> Any:
        return None                          # a sight finding is reported, not proposed (module docstring)


def reset_for_tests() -> None:
    _SAID.clear()
    with _COMPILE_LOCK:
        _COMPILED_CACHE.clear()


__all__ = [
    "LABELS",
    "LOOK",
    "LOOK_CORRECTED",
    "LOOK_FAILED",
    "LOOK_HANDS_FAILED",
    "LOOK_WITHHELD",
    "REFUSED",
    "SHOWN",
    "VisionSense",
    "clusters",
    "compiled_patterns",
    "describe",
    "known_labels",
    "labels_of",
    "look_records",
    "policy",
    "reset_for_tests",
]

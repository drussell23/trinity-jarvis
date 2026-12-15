"""
hearing_policy_replay - a hearing threshold proven offline on the owner's own outcomes, reported, never applied (D-4.5 B3).

The operator's rule (2026-11-26): O+V never tunes the recogniser's policy
by itself. The sensor replays the hearing-outcome ledger
(``backend.voice.hearing_outcomes``) offline, proves a BOUNDED change, and
files it as an evidence report for the operator to approve and apply. The
policy file is governance substrate; nothing here writes it.

ONE threshold is replayed: the lattice's lock bar
(``asr_lattice.lock_min_confidence``), the one the ledger can judge
honestly:

* **What it costs when too low** -- a word the user corrected (a verified
  pair: a confirm-back's answer, or an implicit correction heard clearly)
  that the lattice LOCKED: the arbiter may not change a locked word, so
  that mishearing could never have been read right in context. Counted per
  candidate bar with the lattice's own rule (``hypothesis_lattice.is_locked``).
* **What a higher bar costs** -- the correct words it would leave editable
  (more for the arbiter to weigh), counted the same way.
* **What it cannot cost** -- clear-turn latency or spend: the lattice is built
  only for a turn already escalated (D-3's gate, which the lock bar does not
  read), and an arbiter call carries every word whatever its state. Stated
  in the report as a property of the code, not a measurement.

The proposal is the LEAST bar inside the policy's envelope
(``hearing_policy_replay.lock_min_confidence``: min, max, step) that locks
no corrected word, and only when the current bar locks some, from at least
``min_records`` verified records in ``min_sessions`` separate runs. A bar
the envelope cannot reach is reported as such. Only raising is proposed:
the evidence is of words locked wrongly, never of words left open.

The report (JSON for tools, Markdown for the operator, owner-only under the
data dir's ``asr_evidence/policy_reports``) is written once per distinct
finding. NEVER raises.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    try:
        from core import state_dirs as _sd  # type: ignore[no-redef]
    except ModuleNotFoundError:  # run as a file: the checkout this file is in
        import sys as _sys
        from pathlib import Path as _Path

        _sys.path.insert(0, str(next(p for p in _Path(__file__).resolve().parents
                                     if (p / "backend" / "core" / "state_dirs.py").is_file())))
        from backend.core import state_dirs as _sd  # type: ignore[no-redef]

import hashlib
import json
import logging
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger("Ouroboros.HearingPolicyReplay")

KNOB = "asr_lattice.lock_min_confidence"


def policy() -> Optional[Dict[str, Any]]:
    """``hearing_policy_replay``, validated; None when it does not hold (nothing is replayed)."""
    try:
        from backend.core import policy_file
        found = policy_file.section("hearing_policy_replay")
        env = dict(found["lock_min_confidence"])
        out = {"enabled": bool(found["enabled"]), "min_records": int(found["min_records"]),
               "min_sessions": int(found["min_sessions"]),
               "min": Decimal(str(env["min"])), "max": Decimal(str(env["max"])), "step": Decimal(str(env["step"]))}
        if out["min_records"] < 1 or out["min_sessions"] < 1:
            raise ValueError("min_records and min_sessions are 1 or more")
        if not (Decimal(0) < out["min"] <= out["max"] <= Decimal(1)) or out["step"] <= 0:
            raise ValueError("0 < min <= max <= 1 and a positive step")
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[HearingPolicyReplay] hearing_policy_replay is not in the policy (%s): nothing is replayed",
                       exc)
        return None


def reports_dir() -> Path:
    return _sd.get().data_dir / "asr_evidence" / "policy_reports"


def _corrected(record: Mapping[str, Any]) -> List[int]:
    """The word indexes of *record* the user corrected: each pair's heard words, found in order."""
    words = [str(w).lower() for w in record.get("words") or ()]
    out: List[int] = []
    for pair in record.get("pairs") or ():
        heard = str(pair.get("heard") or "").lower().split() if isinstance(pair, Mapping) else []
        meant = str(pair.get("meant") or "").lower().split() if isinstance(pair, Mapping) else []
        if not heard or heard == meant:
            continue
        for i in range(len(words) - len(heard) + 1):
            if words[i:i + len(heard)] == heard:
                out.extend(range(i, i + len(heard)))
                break
    return sorted(set(out))


def evidence(records: Sequence[Mapping[str, Any]]) -> List[Tuple[str, List[Tuple[float, bool, bool]]]]:
    """Per verified record: (its run, [(confidence, at the junction, corrected)])
    -- the words of the hearings the user corrected. Verified as the bias
    source verifies (``asr_context.verified``: one rule of what counts)."""
    from backend.voice import asr_context
    found = asr_context.corrections_policy()
    if found is None:
        return []
    out = []
    for record in records:
        if not isinstance(record, Mapping) or not asr_context.verified(dict(record), found):
            continue
        lattice, wrong = list(record.get("lattice") or ()), set(_corrected(record))
        if not wrong or len(lattice) != len(record.get("words") or ()):
            continue
        out.append((str(record.get("session") or ""),
                    [(float(s.get("confidence", 0.0)), bool(s.get("wake_junction")), i in wrong)
                     for i, s in enumerate(lattice)]))
    return out


def counts(rows: Sequence[Tuple[str, List[Tuple[float, bool, bool]]]], bar: Decimal) -> Dict[str, int]:
    """At *bar*: corrected words it would lock, correct words it would leave editable."""
    from backend.voice.hypothesis_lattice import is_locked
    locked_wrong = editable_right = 0
    for _run, words in rows:
        for confidence, junction, wrong in words:
            locked = is_locked(confidence, at_junction=junction, lock_min_confidence=float(bar))
            locked_wrong += int(locked and wrong)
            editable_right += int(not locked and not wrong)
    return {"locked_corrected_words": locked_wrong, "editable_correct_words": editable_right}


def replay(records: Optional[Sequence[Mapping[str, Any]]] = None, *, current: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The finding: the current bar's cost, the least envelope bar that
    locks no corrected word, and whether that is a proposal. None when the
    policy does not hold or the evidence is too thin. NEVER raises."""
    try:
        found = policy()
        if found is None or not found["enabled"]:
            return None
        from backend.voice import hearing_outcomes, hypothesis_lattice
        rows = evidence(hearing_outcomes.records() if records is None else records)
        runs = {run for run, _words in rows}
        if len(rows) < found["min_records"] or len(runs) < found["min_sessions"]:
            return None
        if current is None:
            lattice_policy = hypothesis_lattice.policy()
            if lattice_policy is None:
                return None
            current = lattice_policy["lock_min_confidence"]
        now_bar = Decimal(str(current))
        now = counts(rows, now_bar)
        bars, bar = [], found["min"]
        while bar <= found["max"]:
            bars.append(bar)
            bar += found["step"]
        # The least bar that locks no corrected word. A lower bar than the
        # current one locks at least as many, so this is only ever a raise.
        proposal = next((b for b in bars if counts(rows, b)["locked_corrected_words"] == 0), None)
        finding = {
            "knob": KNOB, "current": float(now_bar), "at_current": now,
            "evidence": {"records": len(rows), "runs": len(runs)},
            "envelope": {"min": float(found["min"]), "max": float(found["max"]), "step": float(found["step"])},
            "proposed": float(proposal) if proposal is not None and now["locked_corrected_words"] > 0 else None,
            "unreachable": now["locked_corrected_words"] > 0 and proposal is None,
        }
        if finding["proposed"] is not None:
            finding["at_proposed"] = counts(rows, proposal)
        finding["digest"] = hashlib.sha256(json.dumps({k: finding[k] for k in ("knob", "current", "proposed",
                                                                                "unreachable", "at_current")},
                                                      sort_keys=True).encode("utf-8")).hexdigest()[:12]
        return finding
    except Exception:  # noqa: BLE001
        logger.debug("[HearingPolicyReplay] replay failed", exc_info=True)
        return None


def markdown(finding: Mapping[str, Any]) -> str:
    """The report as the operator reads it."""
    now, ev = finding["at_current"], finding["evidence"]
    lines = [f"# Hearing policy replay: `{finding['knob']}`", "",
             f"Replayed offline on {ev['records']} verified hearing outcomes from {ev['runs']} separate runs.", "",
             f"- **At the current bar ({finding['current']:g}):** {now['locked_corrected_words']} word(s) the user "
             f"corrected were locked, so the arbiter could not have fixed them; "
             f"{now['editable_correct_words']} correct word(s) were editable."]
    if finding.get("proposed") is not None:
        then = finding["at_proposed"]
        lines += [f"- **At the proposed bar ({finding['proposed']:g}):** {then['locked_corrected_words']} locked "
                  f"corrected word(s); {then['editable_correct_words']} correct word(s) editable (more for the "
                  f"arbiter to weigh, on unsure turns only).", "",
                  "**Proposed change** (not applied -- the operator applies it):", "", "```yaml", "asr_lattice:",
                  f"  lock_min_confidence: {finding['proposed']:g}   # was {finding['current']:g}", "```"]
    elif finding.get("unreachable"):
        lines += ["", f"No bar inside the envelope ({finding['envelope']['min']:g}-{finding['envelope']['max']:g}) "
                      "locks no corrected word: no change is proposed; the envelope itself would have to move."]
    else:
        lines += ["", "No corrected word was locked: no change is proposed."]
    lines += ["", "**Clear turns are unaffected by construction:** the lattice is built only for a turn the "
                  "second-hearing gate already escalated, and that gate does not read the lock bar; an arbiter call "
                  "carries every word whatever its state, so its size and count do not change."]
    return "\n".join(lines) + "\n"


def file_report(finding: Optional[Mapping[str, Any]]) -> Optional[Path]:
    """Write *finding* (once per distinct digest): the JSON path, or None
    when there is nothing new to file. Owner-only, durable. NEVER raises."""
    if not finding:
        return None
    try:
        from backend.core.ouroboros.governance.durable_io import atomic_write_text
        folder = reports_dir()
        base = folder / f"lock_min_confidence-{finding['digest']}"
        target = base.with_suffix(".json")
        if target.exists():
            return None
        folder.mkdir(parents=True, exist_ok=True)
        atomic_write_text(base.with_suffix(".md"), markdown(finding))
        atomic_write_text(target, json.dumps(dict(finding, filed_at=round(time.time(), 3)), indent=2, sort_keys=True))
        logger.info("[HearingPolicyReplay] %s: %s -- report %s", finding["knob"],
                    f"proposed {finding['proposed']:g} (now {finding['current']:g})"
                    if finding.get("proposed") is not None else "no change proposed", base.with_suffix(".md"))
        return target
    except Exception:  # noqa: BLE001
        logger.debug("[HearingPolicyReplay] report not filed", exc_info=True)
        return None


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``python -m backend.core.ouroboros.governance.hearing_policy_replay``:
    replay now and print the report (filed too, if new)."""
    finding = replay()
    if finding is None:
        print("Nothing to replay: the policy is off or the evidence is too thin.")
        return 1
    print(markdown(finding))
    path = file_report(finding)
    print(f"Filed: {path}" if path else "Already filed: this finding has a report.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["KNOB", "counts", "evidence", "file_report", "main", "markdown", "policy", "replay", "reports_dir"]

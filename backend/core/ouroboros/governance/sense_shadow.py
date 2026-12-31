"""sense_shadow - what each sense WOULD have proposed, kept while it may only observe.

North Star 3.2 lets a sense leave ``observe`` on evidence it can produce there:
its *shadow* findings. In ``observe`` the engine (``sense_sensor``) reports a
finding and forgets it, so there was no such evidence. This keeps it.

For every finding of an observing pass the sense builds the proposal it would
have made. Nothing is routed: no inbox, no intake, no provenance. What is
written down is structure only -- ids, hashes, a file path, counts; never the
proposal's text or a word of the user's -- and each finding is then judged by
what later runs of JARVIS show:

* **refused** -- a gate would have turned it away (its safety contract, a
  protected zone, governance code);
* **solid** -- it came back in a run that began after it was written down;
* **changed** -- it did not, but the file it names was changed since: says
  nothing either way;
* **false_alarm** -- ``quiet_runs`` later runs passed without it, the file as it was;
* **waiting** -- too early to say.

A *repeat* is the same finding under a new proposal key while the inbox would
still hold the old one: the inbox would have taken it as new work again.

Every finding is judged, not the first ``max_proposals``: nothing here fixes
the top ones, so a cap would keep the rest from ever being seen.

:func:`standings` says how each sense stands, per kind of work, against
``senses.shadow``. It DECIDES NOTHING: no mode is read from it and none is
changed by it. ``senses.mode`` stays the operator's.

One private ``0600`` file. Blocking; the engine calls it off the loop. NEVER raises.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

logger = logging.getLogger("Ouroboros.SenseShadow")

SCHEMA = "sense_shadow.1"
FILENAME = "sense_shadow.json"
REFUSED, SOLID, CHANGED, FALSE_ALARM, WAITING = "refused", "solid", "changed", "false_alarm", "waiting"
TEST, DOCS, CONFIG, PRODUCTION = "test", "docs", "config", "production"
_KINDS = {".md": DOCS, ".rst": DOCS, ".txt": DOCS, ".yaml": CONFIG, ".yml": CONFIG, ".json": CONFIG,
          ".toml": CONFIG, ".ini": CONFIG, ".cfg": CONFIG}

_SAID: Set[str] = set()


@dataclass(frozen=True)
class Bar:
    """``senses.shadow``: what ``observe -> propose`` asks for."""

    min_findings: int
    min_runs: int
    quiet_runs: int
    max_repeat_rate: float
    max_false_alarm_rate: float
    keep: int


def bar() -> Optional[Bar]:
    """The bar, validated; None (said once) when it does not hold: nothing is recorded."""
    try:
        from backend.core import policy_file
        raw = policy_file.section("senses")["shadow"]
        found = Bar(int(raw["min_findings"]), int(raw["min_runs"]), int(raw["quiet_runs"]),
                    float(raw["max_repeat_rate"]), float(raw["max_false_alarm_rate"]), int(raw["keep"]))
        rates = (found.max_repeat_rate, found.max_false_alarm_rate)
        if min(found.min_findings, found.min_runs, found.quiet_runs, found.keep) < 1 or not all(0 <= r < 1 for r in rates):
            raise ValueError("counts of one or more, rates from 0 to under 1")
        return found
    except Exception as exc:  # noqa: BLE001
        if "bar" not in _SAID:
            _SAID.add("bar")
            logger.warning("[SenseShadow] senses.shadow does not hold (%s: %s): nothing is recorded",
                           type(exc).__name__, exc)
        return None


def record_path() -> Path:
    return _sd.get().data_dir / "ouroboros" / FILENAME


def kind_of_work(target: str) -> str:
    """``test``, ``docs``, ``config`` or ``production``, from the file's name alone."""
    from backend.core.ouroboros.governance.patch_domain_guard import is_test_path
    if is_test_path(target):
        return TEST
    return _KINDS.get(PurePosixPath(target).suffix.lower(), PRODUCTION)


# ------------------------------------------------------------------ one pass
def _short(value: Any) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:12]


def _runs(records: Iterable[Any]) -> List[str]:
    """The runs *records* are from, hashed, in the ledger's order (the last one may still be going)."""
    named = [str(r.get("session") or "") for r in records if isinstance(r, Mapping)]
    return [_short(s) for s in dict.fromkeys(named) if s]


def _digest(root: Path, target: str) -> str:
    try:
        return hashlib.sha256((root / target).read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def _refusal(proposal: Any, envelope: Any, root: Path) -> str:
    """The gate that would turn *proposal* away ("" when none would)."""
    from backend.core.ouroboros.governance import capability_contract, protected_zones
    from backend.core.ouroboros.governance.autonomy import proposal_inbox
    if capability_contract.refusal(envelope.source, envelope.evidence, envelope.target_files,
                                   requires_human_ack=bool(envelope.requires_human_ack), repo_root=root):
        return "contract"
    if protected_zones.zone_of(proposal.target_file, root) is not None:
        return "protected_zone"
    return "governance" if proposal_inbox._is_governance(proposal.target_file) else ""


def _would_propose(sense: Any, cluster: Any, found: Mapping[str, Any], root: Path, repo: str) -> Optional[Dict[str, Any]]:
    """The structure of the proposal *sense* would have made for *cluster*; None when it would make none."""
    from backend.core.ouroboros.governance import sense_provenance
    try:
        proposal = sense.proposal(cluster, found)
        if proposal is None:
            return None
        proposal = sense_provenance.named(proposal, sense_id=sense.name, cluster=cluster)
        target = str(proposal.target_file).replace("\\", "/")
        return {"sense": sense.name, "kind": kind_of_work(target), "fingerprint": cluster.fingerprint,
                "target": target, "key": proposal.key,
                "refused": _refusal(proposal, sense.envelope(proposal, repo), root)}
    except Exception:  # noqa: BLE001 -- one finding that cannot be judged never loses the others
        logger.debug("[SenseShadow] %s: a finding could not be judged", sense.name, exc_info=True)
        return None


def _kept(old: Optional[Mapping[str, Any]], would: Mapping[str, Any], runs: Sequence[str], root: Path,
          now: float, ttl: float) -> Dict[str, Any]:
    """The entry for a finding seen in this pass: a new one, or *old* with what it would now propose."""
    if old is None:
        return {**would, "first_at": now, "proposed_at": now, "digest": _digest(root, would["target"]),
                "known": list(runs), "again": [], "without": [], "repeats": 0, "changed": False}
    out = {**old, "refused": would["refused"]}
    if would["key"] != old["key"]:
        out.update(key=would["key"], proposed_at=now,
                   repeats=old["repeats"] + (1 if now - old["proposed_at"] < ttl else 0))
    return out


def _aged(entry: Dict[str, Any], seen_in: Set[str], runs: Sequence[str], root: Path) -> Dict[str, Any]:
    """*entry* with what the runs since it was written down show. The last
    run may still be going: it can show the finding again, never its absence."""
    since = [r for r in runs if r not in entry["known"]]
    again = set(entry["again"]) | (set(since) & seen_in)
    without = (set(entry["without"]) | (set(since) - set(runs[-1:]))) - again
    changed = entry["changed"] or _digest(root, entry["target"]) != entry["digest"]
    return {**entry, "again": sorted(again), "without": sorted(without), "changed": changed}


def _entries(held: Any) -> Dict[str, Dict[str, Any]]:
    if not isinstance(held, Mapping) or held.get("schema") != SCHEMA:
        return {}
    return {str(k): dict(v) for k, v in (held.get("findings") or {}).items() if isinstance(v, Mapping)}


def note(sense: Any, clusters: Sequence[Any], records: Sequence[Any], found: Mapping[str, Any], *,
         root: Any, repo: str, now: Optional[float] = None) -> int:
    """Write down what *sense* would have proposed for *clusters*, and what
    *records* show of the findings written down before. How many findings of
    this sense are kept. Routes nothing. NEVER raises."""
    asked = bar()
    if asked is None or root is None:
        return 0
    try:
        from backend.core.ouroboros.governance.autonomy import proposal_inbox
        root, at, runs = Path(root), time.time() if now is None else now, _runs(records)
        would = [w for w in (_would_propose(sense, c, found, root, repo) for c in clusters) if w is not None]
        # Every occurrence, also of a finding now too rare to be reported.
        every = sense.clusters(records, {**found, "min_sessions": 1, "min_recurrence": 1})
        seen = {c.fingerprint: {_short(s) for s in c.sessions if s} for c in every}
        ttl = proposal_inbox.ttl_s()

        def merged(held: Any) -> Dict[str, Any]:
            kept = _entries(held)
            for w in would:
                key = f"{w['sense']}:{w['fingerprint']}"
                kept[key] = _kept(kept.get(key), w, runs, root, at, ttl)
            for key, entry in kept.items():
                if entry["sense"] == sense.name:
                    kept[key] = _aged(entry, seen.get(entry["fingerprint"], set()), runs, root)
            newest = sorted(kept, key=lambda k: -kept[k]["first_at"])[:asked.keep]
            return {"schema": SCHEMA, "findings": {k: kept[k] for k in newest}}
        written = _entries(_sd.atomic_update_json(record_path(), merged))
        return sum(1 for e in written.values() if e["sense"] == sense.name)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[SenseShadow] %s: what it would have proposed was not recorded (%s: %s)",
                       getattr(sense, "name", "?"), type(exc).__name__, exc)
        return 0


# ------------------------------------------------------------------ how each sense stands
def state_of(entry: Mapping[str, Any], quiet_runs: int) -> str:
    """What later runs say of one finding (module docstring)."""
    if entry["refused"]:
        return REFUSED
    if entry["again"]:
        return SOLID
    if entry["changed"]:
        return CHANGED
    return FALSE_ALARM if len(entry["without"]) >= quiet_runs else WAITING


@dataclass(frozen=True)
class Standing:
    """One sense, one kind of work, against the bar."""

    sense: str
    kind: str
    counts: Mapping[str, int]
    runs: int
    repeat_rate: float
    false_alarm_rate: float
    met: bool


def _standing(name: Tuple[str, str], entries: Sequence[Mapping[str, Any]], asked: Bar) -> Standing:
    states = [state_of(e, asked.quiet_runs) for e in entries]
    counts = {s: states.count(s) for s in (SOLID, WAITING, FALSE_ALARM, CHANGED, REFUSED)}
    runs = {r for e, s in zip(entries, states) if s == SOLID for r in e["again"]}
    fair = [e for e, s in zip(entries, states) if s != REFUSED]
    repeats = sum(int(e["repeats"]) for e in fair)
    repeat_rate = repeats / (len(fair) + repeats) if fair else 0.0
    judged = counts[SOLID] + counts[FALSE_ALARM]
    false_rate = counts[FALSE_ALARM] / judged if judged else 0.0
    met = (counts[SOLID] >= asked.min_findings and len(runs) >= asked.min_runs
           and repeat_rate <= asked.max_repeat_rate and false_rate <= asked.max_false_alarm_rate)
    return Standing(name[0], name[1], counts, len(runs), repeat_rate, false_rate, met)


def standings(asked: Bar) -> List[Standing]:
    """How each sense stands, per kind of work, by name. Raises when the
    record is there and cannot be read: that is said, never shown as no evidence."""
    try:
        text = record_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    held: Dict[Tuple[str, str], List[Mapping[str, Any]]] = {}
    for entry in _entries(json.loads(text)).values():
        held.setdefault((entry["sense"], entry["kind"]), []).append(entry)
    return [_standing(name, held[name], asked) for name in sorted(held)]


def _line(st: Standing, asked: Bar) -> str:
    notes = [f"{st.counts[SOLID]} solid (needs {asked.min_findings})", f"in {st.runs} runs (needs {asked.min_runs})",
             f"{st.repeat_rate:.0%} repeats (at most {asked.max_repeat_rate:.0%})",
             f"{st.false_alarm_rate:.0%} false alarms (at most {asked.max_false_alarm_rate:.0%})"]
    notes += [f"{st.counts[s]} {said}" for s, said in ((WAITING, "waiting"), (CHANGED, "changed since"),
                                                       (REFUSED, "refused by a gate")) if st.counts[s]]
    return f"  {st.sense}, {st.kind}: {'bar met' if st.met else 'not yet'}; " + "; ".join(notes)


def render() -> str:
    """``/senses shadow``. NEVER raises."""
    asked = bar()
    if asked is None:
        return "senses shadow: senses.shadow does not hold in the policy: nothing is recorded"
    try:
        rows = standings(asked)
    except Exception as exc:  # noqa: BLE001
        return f"senses shadow: the record cannot be read ({type(exc).__name__})"
    if not rows:
        return "senses shadow: nothing recorded yet"
    return "\n".join(["senses shadow: what each sense would have proposed (nothing was; the mode is yours to change)",
                      *(_line(st, asked) for st in rows)])


__all__ = ["Bar", "CHANGED", "FALSE_ALARM", "REFUSED", "SOLID", "Standing", "WAITING", "bar", "kind_of_work", "note",
           "record_path", "render", "standings", "state_of"]

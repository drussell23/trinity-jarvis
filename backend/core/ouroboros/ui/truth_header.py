"""truth_header - the O+V header, said only from what the running organism reports.

The cockpit's old banner printed ``[Sentinel] ARMED`` from the environment of
the process that DREW it. That process is the ``ov`` client: a different
process from the organism, with a different environment. Attached to an
organism JARVIS started, it described a daemon that was not the one answering
(the client's switches, not the daemon's), and it said nothing of what an
operator must know there: whose organism this is, whether its work lands, and
in which mode it treats what JARVIS's senses show.

So the organism reports it (``battle_test.cockpit_truth.snapshot``, carried in
the hydration frame and re-sent when it changes) and THIS module is the one
renderer of it -- for the attached cockpit and for the in-process boot alike.

A field the organism did not report is not drawn: nothing is back-filled from
the drawing process (an older organism reports none of it, and the header is
then empty rather than guessed).

Pure, standard library only (the cockpit's import isolation). NEVER raises.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple

#: Who owns the organism's lifetime.
JARVIS, STANDALONE = "jarvis", "standalone"
#: What happens to a verified landing.
HELD, DIRECT = "held", "direct"


@dataclass(frozen=True)
class HealthSnapshot:
    """Whether the organism can work, as IT judged it (``capability_state``,
    read in the organism: its live op counts, its lanes, its remote host).

    The cockpit judged it in its own process (audit 2026-12-01): there the
    op counts are nobody's and the remote host is never contacted, so it
    said what no process knew. Now the organism reports this, and the
    cockpit draws it as given -- the words decided there (``badge``,
    ``funding_issue``), so no vocabulary is kept twice."""

    state: str
    badge: str
    reason: str
    funding_issue: bool
    attempted: int
    completed: int
    failed: int
    provenance: str

    @classmethod
    def from_reading(cls, reading: Any) -> "HealthSnapshot":
        """From a ``capability_state.CapabilityReading``."""
        return cls(state=str(reading.state.value), badge=str(reading.badge), reason=str(reading.reason),
                   funding_issue=bool(reading.is_funding_issue), attempted=int(reading.attempted),
                   completed=int(reading.completed), failed=int(reading.failed),
                   provenance=str(reading.provenance))

    @classmethod
    def parse(cls, found: Any) -> Optional["HealthSnapshot"]:
        """The snapshot a report carries, or None when it carries none or not
        this shape (never half-read). NEVER raises."""
        try:
            if not isinstance(found, Mapping):
                return None
            words = {k: found[k] for k in ("state", "badge", "reason", "provenance")}
            counts = {k: found[k] for k in ("attempted", "completed", "failed")}
            if not all(isinstance(v, str) for v in words.values()) or not words["badge"].strip() \
                    or not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in counts.values()) \
                    or not isinstance(found["funding_issue"], bool):
                return None
            return cls(funding_issue=found["funding_issue"], **words, **counts)
        except Exception:  # noqa: BLE001
            return None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _health(truth: Mapping[str, Any]) -> str:
    """"healthy", or the badge and why ("degraded — 3 ops failed")."""
    found = HealthSnapshot.parse(truth.get("health"))
    if found is None:
        return ""
    reason = found.reason.strip()
    return found.badge if found.badge == "healthy" or not reason else f"{found.badge} — {reason}"


def _memory(truth: Mapping[str, Any]) -> str:
    """Operations waiting for their memory, and why (``burst_gate``); nothing
    when none waits."""
    found = truth.get("memory")
    if not isinstance(found, Mapping):
        return ""
    waiting = [w for w in found.get("waiting") or [] if isinstance(w, Mapping)]
    if not waiting:
        return ""
    why = str(waiting[0].get("why") or "").strip()                      # the longest waiting, first
    said = f"{len(waiting)} waiting for memory"
    return f"{said} ({why})" if why else said


def _mode(truth: Mapping[str, Any]) -> str:
    """ARMED when the organism finds and applies its own work; else how it
    treats what the senses show (observe | propose | act), as it reported --
    the mode in force and, when the declared one is capped, why."""
    mode = str(truth.get("mode") or "").strip().upper()
    capped = str(truth.get("mode_capped") or "").strip()
    if mode and capped:
        mode = f"{mode} ({capped})"
    armed = truth.get("sentinel_armed")
    if armed is True:
        return f"{mode} / ARMED" if mode else "ARMED"
    if armed is False:
        held = truth.get("held_while_dormant")
        count = held.get("held") if isinstance(held, Mapping) else 0
        dormant = f"sentinel dormant ({count} held)" if count else "sentinel dormant"
        return f"{mode} / {dormant}" if mode else dormant
    return mode


def _owner(truth: Mapping[str, Any]) -> str:
    managed = str(truth.get("managed_by") or "").strip().lower()
    if managed == JARVIS:
        return "started by JARVIS (ends when JARVIS ends)"
    if managed == STANDALONE:
        return "standalone (goes on when this window closes)"
    return ""


def _landings(truth: Mapping[str, Any]) -> str:
    found = truth.get("landings")
    if not isinstance(found, Mapping):
        return ""
    policy = str(found.get("policy") or "").strip().lower()
    why = str(found.get("why") or "").strip()
    ready = found.get("ready")
    waiting = f", {int(ready)} ready" if isinstance(ready, int) and not isinstance(ready, bool) else ""
    if policy == HELD:
        return f"HELD{f' ({why})' if why else ''}{waiting}"
    if policy == DIRECT:
        return f"applied to the local branch{waiting}"
    return ""


def _quarantined(truth: Mapping[str, Any]) -> str:
    held = truth.get("quarantined")
    if not isinstance(held, int) or isinstance(held, bool) or held < 0:
        return ""
    return f"{held} (STORM: landings paused)" if truth.get("quarantine_storm") is True else str(held)


def _power(truth: Mapping[str, Any]) -> str:
    """Each live process's power badge ("AC · Awake (...)"); O+V's named."""
    found = truth.get("power")
    if not isinstance(found, list):
        return ""
    said = []
    for each in found:
        if not isinstance(each, Mapping) or not str(each.get("badge") or "").strip():
            continue
        role = str(each.get("role") or "").strip()
        badge = str(each.get("badge")).strip()
        said.append(badge if role in ("", "kernel") else f"{role.upper() if role == 'ov' else role}: {badge}")
    return " | ".join(said)


def _sends(found: Mapping[str, Any]) -> str:
    """Who is sending pictures, where: "computer_use -> cloud_paid (screen_capture) x2"."""
    said = []
    for each in found.get("active_sends") or ():
        if not isinstance(each, Mapping) or each.get("stale") is True:
            continue
        count = each.get("count")
        times = f" x{count}" if isinstance(count, int) and count > 1 else ""
        said.append(f"{each.get('caller')} -> {each.get('destination')} ({each.get('provenance')}){times}")
    return ", ".join(said)


def _sight(truth: Mapping[str, Any]) -> str:
    """Whether JARVIS watches the screen and who is sending pictures; nothing while it does neither."""
    found = truth.get("sight")
    if not isinstance(found, Mapping):
        return ""
    words = ["WATCHING"] if found.get("watching") is True else []
    if found.get("sending") is True:
        words.append(f"SENDING {_sends(found)}".rstrip())
    if found.get("stale") is True:
        words.append("stale (a process stopped saying)")
    degraded = [d for d in found.get("degraded") or () if isinstance(d, str)]
    if "hud_unreachable" in degraded:
        words.append("the HUD is not connected to show it")
    if "policy_unreadable" in degraded:
        words.append("sight_indicator policy unreadable")
    return " · ".join(words)


def _dial(truth: Mapping[str, Any]) -> str:
    """The trust dial as the organism reported it, said only when it is off
    its resting rung, held by a session request, or clamped by a saved dial
    ("explore (saved explore) -- clamped to explore by saved dial (/trust
    reset to clear)"). Nothing at rest."""
    view = truth.get("dial")
    if not isinstance(view, Mapping) or not isinstance(view.get("effective"), str):
        return ""
    words = lambda key: view.get(key) if isinstance(view.get(key), str) and view.get(key) else ""  # noqa: E731
    held = [f"{label} {words(key)}" for key, label in (("saved", "saved"), ("session", "session")) if words(key)]
    if not words("clamp") and not words("session") and view["effective"] == words("resting"):
        return ""
    said = view["effective"] + (f" ({', '.join(held)})" if held else "")
    return f"{said} -- {words('clamp')}" if words("clamp") else said


def fields(truth: Any) -> List[Tuple[str, str]]:
    """``(label, value)`` for each thing the organism reported, in reading
    order. Nothing reported: an empty list."""
    try:
        if not isinstance(truth, Mapping):
            return []
        found = [("health", _health(truth)), ("memory", _memory(truth)), ("mode", _mode(truth)),
                 ("trust", _dial(truth)),
                 ("organism", _owner(truth)),
                 ("landings", _landings(truth)),
                 ("quarantined", _quarantined(truth)), ("power", _power(truth)), ("sight", _sight(truth))]
        return [(label, value) for label, value in found if value]
    except Exception:  # noqa: BLE001
        return []


def line(truth: Any, *, separator: str = "  ·  ") -> str:
    """The header as one line of plain words ("" when nothing was reported)."""
    return separator.join(f"{label} {value}" for label, value in fields(truth))


__all__ = ["DIRECT", "HELD", "HealthSnapshot", "JARVIS", "STANDALONE", "fields", "line"]

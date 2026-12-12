"""The file contract between the planner and the bridge, and the mission check.

Stdlib only, with no I/O beyond the spool directory. The bridge re-runs
:func:`validate_proposal` at the moment of upload, so the planner's own check
is advice and the bridge's is the gate.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

TELEMETRY_FILE = "telemetry.json"
ENVELOPE_FILE = "envelope.json"
PROPOSALS_DIR = "proposals"
UPLOADED_DIR = "uploaded"

_ID_RE = re.compile(r"^[a-z0-9-]{1,48}$")
_EARTH_RADIUS_M = 6_371_000.0


def spool_dir() -> Path:
    raw = os.environ.get("MAVSIM_SPOOL_DIR", "").strip()
    if not raw:
        raise ValueError("MAVSIM_SPOOL_DIR is not set")
    return Path(raw)


def write_json_atomic(path: Path, data: Mapping[str, Any]) -> None:
    """Whole file or nothing, so a reader never sees half a snapshot."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle, sort_keys=True, allow_nan=False)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@dataclass(frozen=True)
class Envelope:
    """Where a simulated mission may go. Set by the operator, never the planner."""

    center_lat: float
    center_lon: float
    radius_m: float
    min_alt_m: float
    max_alt_m: float
    max_waypoints: int = 32
    max_telemetry_age_s: float = 5.0

    @classmethod
    def load(cls, spool: Path) -> "Envelope":
        data = json.loads((spool / ENVELOPE_FILE).read_text())
        return cls(**{k: data[k] for k in data if k in cls.__dataclass_fields__})


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(math.sqrt(a))


def telemetry_state(telemetry: Optional[Mapping[str, Any]], *, now: float, max_age_s: float) -> str:
    """``fresh``, ``stale`` or ``unknown``. Only ``fresh`` satisfies a check:
    a position nobody can vouch for must not count as a known position."""
    if not isinstance(telemetry, Mapping):
        return "unknown"
    stamp = telemetry.get("received_at")
    if not _finite(stamp) or not _finite(telemetry.get("lat")) or not _finite(telemetry.get("lon")):
        return "unknown"
    return "fresh" if 0 <= now - float(stamp) <= max_age_s else "stale"


def read_telemetry(spool: Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads((spool / TELEMETRY_FILE).read_text())
    except (OSError, ValueError):
        return None


def validate_proposal(
    proposal: Any,
    telemetry: Optional[Mapping[str, Any]],
    envelope: Envelope,
    *,
    now: float,
) -> List[str]:
    """Every reason this mission may not be uploaded. Empty means it may.

    Waypoints only: the format has no field for a command, so there is nothing
    in a proposal that could ask for an arm or a takeoff.
    """
    if not isinstance(proposal, Mapping):
        return ["proposal is not an object"]
    reasons: List[str] = []
    if set(proposal) - {"id", "waypoints", "rationale", "created_at"}:
        reasons.append("proposal has unknown fields")
    state = telemetry_state(telemetry, now=now, max_age_s=envelope.max_telemetry_age_s)
    if state != "fresh":
        reasons.append(f"telemetry is {state}")
    elif telemetry.get("armed") is not False:
        reasons.append("vehicle is not known to be disarmed")
    waypoints = proposal.get("waypoints")
    if not isinstance(waypoints, list) or not waypoints:
        return reasons + ["no waypoints"]
    if len(waypoints) > envelope.max_waypoints:
        reasons.append(f"more than {envelope.max_waypoints} waypoints")
    for index, point in enumerate(waypoints[: envelope.max_waypoints]):
        if not isinstance(point, Mapping) or set(point) != {"lat", "lon", "alt_m"}:
            reasons.append(f"waypoint {index}: must have exactly lat, lon and alt_m")
            continue
        lat, lon, alt = point["lat"], point["lon"], point["alt_m"]
        if not (_finite(lat) and _finite(lon) and _finite(alt)):
            reasons.append(f"waypoint {index}: not finite numbers")
            continue
        if abs(lat) > 90 or abs(lon) > 180:
            reasons.append(f"waypoint {index}: impossible coordinates")
        elif distance_m(envelope.center_lat, envelope.center_lon, lat, lon) > envelope.radius_m:
            reasons.append(f"waypoint {index}: outside the {envelope.radius_m:.0f} m geofence")
        if not envelope.min_alt_m <= alt <= envelope.max_alt_m:
            reasons.append(f"waypoint {index}: altitude outside the envelope")
    return reasons


def proposal_digest(proposal: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(proposal, sort_keys=True).encode()).hexdigest()


def proposal_path(spool: Path, proposal_id: str) -> Path:
    if not _ID_RE.match(proposal_id):
        raise ValueError("invalid proposal id")
    return spool / PROPOSALS_DIR / f"{proposal_id}.json"


def approval_path(spool: Path, proposal_id: str) -> Path:
    return proposal_path(spool, proposal_id).with_suffix(".approved")


def is_approved(spool: Path, proposal_id: str, proposal: Mapping[str, Any]) -> bool:
    """An approval names the exact content, so editing a proposal voids it."""
    try:
        return approval_path(spool, proposal_id).read_text().strip() == proposal_digest(proposal)
    except OSError:
        return False


def pending_proposals(spool: Path) -> List[Tuple[str, Dict[str, Any]]]:
    out: List[Tuple[str, Dict[str, Any]]] = []
    for path in sorted((spool / PROPOSALS_DIR).glob("*.json")):
        try:
            out.append((path.stem, json.loads(path.read_text())))
        except (OSError, ValueError):
            continue
    return out

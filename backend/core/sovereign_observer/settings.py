"""settings -- ``memory_sovereign.observer`` from brain_selection_policy.yaml, checked.

The kernel's launcher reads the section and hands it to the observer as JSON
(the observer imports nothing outside the standard library, so it cannot read
YAML). :func:`parse` checks it on both sides: one parser, one set of rules.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Mapping, Tuple

from . import swap_watch, verdict

SCHEMA = "sovereign_sample.v1"
BACKENDS = ("python_bridge", "swift_native")
NO_FALLBACK = "none"
READINGS = ("procs", "system", "power", "libs", "context", "threads", "pauses")
#: How JARVIS's processes are found: ``tree`` asks the OS only for the
#: kernel's descendants (no other process is ever named or read); ``scan``
#: lists every process and matches the role patterns (it can see JARVIS
#: processes outside the kernel's tree, and other apps for ``context``).
DISCOVERY = ("tree", "scan")

#: Numbers that must be above zero.
_POSITIVE = (
    "observer_ready_timeout_ms", "stop_wait_ms", "boot_burst_window_s", "burst_interval_s",
    "calm_interval_s", "spike_hold_s", "spike_pageins_per_s", "spike_footprint_mb_per_s",
    "postmortem_tail_s", "libs_interval_s", "context_interval_s", "max_active_mb",
    "max_capture_total_mb", "threads_interval_s", "thread_report_min_ms",
)
#: Whole numbers of at least one.
_COUNTS = ("context_top", "max_capture_files", "spike_pressure_above", "libs_max_regions", "thread_top")


@dataclass(frozen=True)
class Settings:
    enabled: bool
    backend: str
    fallback_backend: str
    profile: str
    discovery: str
    readings: Tuple[str, ...]
    roles: Mapping[str, str]
    library_families: Mapping[str, str]
    relax_factor: float
    observer_ready_timeout_ms: float
    stop_wait_ms: float
    boot_burst_window_s: float
    burst_interval_s: float
    calm_interval_s: float
    spike_hold_s: float
    spike_pageins_per_s: float
    spike_footprint_mb_per_s: float
    postmortem_tail_s: float
    libs_interval_s: float
    context_interval_s: float
    max_active_mb: float
    max_capture_total_mb: float
    threads_interval_s: float
    thread_report_min_ms: float
    context_top: int
    max_capture_files: int
    spike_pressure_above: int
    libs_max_regions: int
    thread_top: int
    out_dir: str = ""
    lock_path: str = ""
    #: ``memory_sovereign.state`` (checked by ``verdict.parse``) and where the
    #: verdict is published; empty: the observer records and publishes nothing.
    state: Mapping[str, Any] = field(default_factory=dict)
    state_path: str = ""
    #: Where JARVIS's programs write their own pauses: ``pauses.KINDS`` -> a path.
    pause_files: Mapping[str, str] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _positive(raw: Mapping[str, Any], key: str) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise ValueError(f"{key} must be a number above zero, not {value!r}")
    return float(value)


def _count(raw: Mapping[str, Any], key: str) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{key} must be a whole number of at least 1, not {value!r}")
    return value


def _patterns(raw: Mapping[str, Any], key: str) -> Dict[str, str]:
    table = raw.get(key)
    if not isinstance(table, Mapping) or not table:
        raise ValueError(f"{key} must name at least one pattern")
    for name, text in table.items():
        if not isinstance(text, str):
            raise ValueError(f"{key}.{name} must be a pattern, not {text!r}")
        try:
            re.compile(text)
        except re.error as exc:
            raise ValueError(f"{key}.{name} is not a pattern: {exc}") from None
    return {str(name): text for name, text in table.items()}


def _profile(raw: Mapping[str, Any]) -> Tuple[str, str, Tuple[str, ...]]:
    """(profile, discovery, readings) of the profile the policy picks."""
    profile, table = raw.get("profile"), raw.get("profiles")
    if not isinstance(table, Mapping) or profile not in table or not isinstance(table[profile], Mapping):
        raise ValueError(f"profile {profile!r} is not one profiles names")
    discovery, chosen = table[profile].get("discovery"), table[profile].get("readings")
    if discovery not in DISCOVERY:
        raise ValueError(f"profiles.{profile}.discovery must be one of {DISCOVERY}, not {discovery!r}")
    if not isinstance(chosen, (list, tuple)) or not chosen:
        raise ValueError(f"profiles.{profile}.readings must list readings")
    unknown = [name for name in chosen if name not in READINGS]
    if unknown or "procs" not in chosen:
        raise ValueError(f"profiles.{profile}.readings must include procs and only {READINGS}; got {unknown}")
    if "context" in chosen and discovery != "scan":
        raise ValueError(f"profiles.{profile}: context (other apps) needs discovery scan")
    return str(profile), str(discovery), tuple(chosen)


def _shape(raw: Mapping[str, Any]) -> Tuple[bool, str, float]:
    enabled, backend = raw.get("enabled"), raw.get("backend")
    if not isinstance(enabled, bool):
        raise ValueError(f"enabled must be true or false, not {enabled!r}")
    if backend not in BACKENDS:
        raise ValueError(f"backend must be one of {BACKENDS}, not {backend!r}")
    if raw.get("fallback_backend") not in BACKENDS + (NO_FALLBACK,):
        raise ValueError(f"fallback_backend must be one of {BACKENDS + (NO_FALLBACK,)}, "
                         f"not {raw.get('fallback_backend')!r}")
    relax = _positive(raw, "relax_factor")
    if relax <= 1:
        raise ValueError(f"relax_factor must be above 1 (it lengthens the interval), not {relax}")
    return enabled, str(backend), relax


def _state(raw: Mapping[str, Any], calm_interval_s: float) -> Dict[str, Any]:
    """The verdict's section, checked here as the observer will use it."""
    section = raw.get("state")
    if not section:                       # absent, or the empty one a handover carries
        return {}
    verdict.parse(section, calm_interval_s)
    swap_watch.parse(section.get("swapping"))
    return dict(section)


def parse(raw: Any, *, out_dir: str = "", lock_path: str = "", state_path: str = "",
          pause_files: Mapping[str, str] = {}) -> Settings:
    """*raw* (the policy section, or the JSON the launcher handed over) as
    :class:`Settings`. Raises ValueError saying what is wrong."""
    if not isinstance(raw, Mapping):
        raise ValueError("memory_sovereign.observer is missing")
    enabled, backend, relax = _shape(raw)
    profile, discovery, readings = _profile(raw)
    numbers = {key: _positive(raw, key) for key in _POSITIVE}
    counts = {key: _count(raw, key) for key in _COUNTS}
    if numbers["burst_interval_s"] > numbers["calm_interval_s"]:
        raise ValueError("burst_interval_s must not be longer than calm_interval_s")
    return Settings(enabled=enabled, backend=backend, fallback_backend=str(raw["fallback_backend"]),
                    profile=profile, discovery=discovery, readings=readings,
                    roles=_patterns(raw, "roles"), library_families=_patterns(raw, "library_families"),
                    relax_factor=relax, out_dir=str(raw.get("out_dir") or out_dir),
                    lock_path=str(raw.get("lock_path") or lock_path),
                    state=_state(raw, numbers["calm_interval_s"]),
                    state_path=str(raw.get("state_path") or state_path),
                    pause_files=dict(raw.get("pause_files") or pause_files), **numbers, **counts)


def handover(s: Settings) -> Dict[str, Any]:
    """*s* as the JSON the observer is handed: :func:`parse` reads it back."""
    raw = s.as_dict()
    raw["profiles"] = {s.profile: {"discovery": s.discovery, "readings": list(s.readings)}}
    del raw["readings"], raw["discovery"]
    return raw

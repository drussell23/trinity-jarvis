"""gcp_spawn_policy -- no billed Google Cloud CLI call while the account refuses every one.

A project whose billing is disabled answers every Compute, Cloud SQL, Cloud
Run (...) request with a 403. ``gcp_account_state`` knows that (and, with
``gcp_account.persist_account_block``, remembers it across boots), but about
45 places start ``gcloud`` directly, and each one started a Cloud SDK
interpreter to be told so again.

This is a ``spawn_seam`` policy hook (``spawn.policy_hooks``): before any
child is created, :func:`refuses` reads its argv and refuses a BILLED
subcommand -- ``gcloud compute ...``, ``gcloud sql ...``, ``gsutil``, ``bq``
(the policy's ``gcp_account.spawn_policy``) -- while ``gcp_account_state``
says the account (or that service) refuses it. Everything else is always
started: ``auth``, ``config``, ``billing``, ``info``, ``--version`` (the
policy's ``always_allowed``, which wins over any billed entry), so the
operator can never be locked out of fixing or rechecking the project.

The hook is in memory: its settings and the remembered account state are
read once, by :func:`prime` (the seam's ``install`` at boot, or the first
spawn). A missing or malformed section refuses nothing.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Mapping, Optional, Sequence

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    billed: Mapping[str, Optional[str]]          # gcloud subcommand -> the service it bills (None: the account)
    billed_programs: FrozenSet[str]              # CLIs that only make billed calls (gsutil, bq)
    always_allowed: FrozenSet[str]
    release_tracks: FrozenSet[str]


def _words(raw: Any) -> Optional[FrozenSet[str]]:
    if not isinstance(raw, list) or not all(isinstance(w, str) and w for w in raw):
        return None
    return frozenset(w.lower() for w in raw)


def parse(section: Any) -> Optional[Settings]:
    """``gcp_account.spawn_policy``, validated; None refuses nothing."""
    if not isinstance(section, dict):
        return None
    billed = section.get("billed_subcommands")
    if not isinstance(billed, dict) or not all(isinstance(k, str) and (v is None or isinstance(v, str))
                                               for k, v in billed.items()):
        return None
    parts = [_words(section.get(k)) for k in ("billed_programs", "always_allowed", "release_tracks")]
    if any(p is None for p in parts):
        return None
    allowed = parts[1]
    return Settings({k.lower(): v for k, v in billed.items() if k.lower() not in allowed},  # allowed wins
                    parts[0], allowed, parts[2])


_settings: Optional[Settings] = None
_primed = False
_LOCK = threading.Lock()


def prime() -> None:
    """Read the settings and the remembered account state, once."""
    global _settings, _primed
    with _LOCK:
        if _primed:
            return
        _primed = True
        from backend.core import gcp_account_state, policy_file
        raw = (policy_file.section("gcp_account") or {}).get("spawn_policy")
        _settings = parse(raw)
        if _settings is None:
            logger.info("[GCP] gcp_account.spawn_policy missing or malformed: no gcloud call is refused")
    gcp_account_state.status()                   # restores a remembered state now, not in a spawn


def _program(path: str) -> str:
    """The program's name, from a POSIX or a Windows path, whatever this OS is."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for suffix in (".cmd", ".exe", ".bat", ".py"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _subcommand(args: Sequence[str], s: Settings) -> Optional[str]:
    """gcloud's command group: the first word that is not a flag or a release track."""
    for word in args:
        low = word.lower()
        if low.startswith("-") or low in s.release_tracks:
            continue
        return low
    return None


def refuses(argv: Sequence[str]) -> Optional[str]:
    """Why *argv* must not be started now; None to start it. In memory."""
    if not _primed:
        prime()
    s = _settings
    if s is None or not argv:
        return None
    program = _program(argv[0])
    if program in s.billed_programs:
        service: Optional[str] = None
    elif program == "gcloud":
        group = _subcommand(argv[1:], s)
        if group is None or group not in s.billed:          # always_allowed was taken out by parse
            return None
        service = s.billed[group]
    else:
        return None
    from backend.core import gcp_account_state
    state = gcp_account_state.blocked(service)
    return f"{state}: billed {program} calls are refused until it is resolved " \
           f"(python -m backend.core.gcp_account_state recheck)" if state else None


def reset_for_tests() -> None:
    global _settings, _primed
    with _LOCK:
        _settings, _primed = None, False


__all__ = ["Settings", "parse", "prime", "refuses"]

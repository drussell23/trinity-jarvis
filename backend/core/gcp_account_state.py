"""
gcp_account_state - is the GCP project able to answer at all?

Some refusals from Google Cloud are not about the call that was made. A
project whose billing is disabled answers EVERY Compute, Cloud SQL and Cloud
Run request with a 403, whatever it asked and whoever asked it. Nothing in the
kernel knew that: on 2026-11-10 one boot against such a project

* asked for the health-check firewall rule six times, and each time printed
  "PERMISSION DENIED ... grant roles/compute.securityAdmin" -- advice that
  was wrong (the 403 said billing, not permission; a 403 was taken to mean
  one thing);
* tried to create a VM three times, with backoff, and reported
  FIREWALL_RULE_MISSING as the cause;
* scanned for orphaned VMs and for VMs to adopt on a timer, an ERROR each;

twice over (the manager was also loaded under two module names), while the
event loop it shared was being held for seconds at a time.

This is the one place that fact is held. ``note(error)`` recognises an
account-level refusal, records it for a bounded time and says it ONCE, with
what to do about it. ``blocked()`` answers every caller before it spends a
request. The record lapses on its own (``JARVIS_GCP_ACCOUNT_BLOCK_TTL_S``),
so a project whose billing is restored is found again without a restart and
without anyone editing a flag -- the same shape as the paid lanes' economic
state (``governance/economic_state``): out of money is a state, not an outage.

A refusal can also be about ONE service, still whatever was asked of it:
on 2026-11-14 23:30 the Cloud SQL instance the learning database is
configured for (``~/.jarvis/gcp/database_config.json``) did not exist, and
the Cloud SQL proxy answered every connection with Google's "404: The Cloud
SQL instance does not exist" -- while the connection pool retried five
times, the readiness gate waited 43.7 s, and the kernel's phase asked again.
Each state names the services it refuses (:data:`_SCOPE`); ``blocked(service)``
answers for that service, ``blocked()`` for the account as a whole -- a
missing database never stops a VM.

Standard library only. NEVER raises.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    try:
        from core import state_dirs  # type: ignore[no-redef]
    except ModuleNotFoundError:  # run as a file: the checkout this file is in
        import sys as _sys
        from pathlib import Path as _Path

        _sys.path.insert(0, str(next(p for p in _Path(__file__).resolve().parents
                                     if (p / "backend" / "core" / "state_dirs.py").is_file())))
        from backend.core import state_dirs  # type: ignore[no-redef]

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    try:
        from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
    except ModuleNotFoundError:  # run as a file: the checkout this file is in
        import sys as _sys
        from pathlib import Path as _Path

        _sys.path.insert(0, str(next(p for p in _Path(__file__).resolve().parents
                                     if (p / "backend" / "core" / "state_dirs.py").is_file())))
        from backend.core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from backend.core.module_identity import unify as _unify_module_identity

_unify_module_identity(__name__)

logger = logging.getLogger(__name__)

BILLING_DISABLED = "billing_disabled"
CLOUD_SQL_INSTANCE_MISSING = "cloud_sql_instance_missing"

#: The services a state refuses: None is every one (the account itself).
CLOUD_SQL = "cloudsql"
_SCOPE: Dict[str, Optional[str]] = {
    BILLING_DISABLED: None,
    CLOUD_SQL_INSTANCE_MISSING: CLOUD_SQL,
}

#: What each account-level refusal looks like, as Google states it: the
#: structured reason of the error (``ErrorInfo.reason`` / the REST error's
#: ``reason``) and the phrases of its message. DATA, not code paths -- another
#: account-level state is one entry.
_SIGNS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    BILLING_DISABLED: (
        ("BILLING_DISABLED", "billingNotEnabled", "accountDisabled"),
        ("requires billing to be enabled", "billing to be enabled", "billing account for the owning project "
         "is disabled", "billing has not been enabled", "billing is disabled"),
    ),
    # As the Cloud SQL proxy (and the SQL Admin API) states it.
    CLOUD_SQL_INSTANCE_MISSING: (
        (),
        ("the cloud sql instance does not exist",),
    ),
}

#: What an operator can do about each, said once.
_REMEDY: Dict[str, str] = {
    BILLING_DISABLED: "billing is disabled on the GCP project: every Compute, Cloud SQL and Cloud Run call is "
                      "refused until it is enabled (console.cloud.google.com/billing). JARVIS runs locally "
                      "without it",
    CLOUD_SQL_INSTANCE_MISSING: "the Cloud SQL instance the learning database is configured for does not exist "
                                f"(Google: 404; the instance in {_state_dirs().data_dir / 'gcp' / 'database_config.json'}): "
                                "it uses its local SQLite until the instance exists",
}


#: Used only when neither the operator's override nor the policy gives a usable value.
_FALLBACK_TTL_S = 900.0


def _policy() -> Dict[str, Any]:
    try:
        from backend.core import policy_file
        found = policy_file.section("gcp_account")
        return found if isinstance(found, dict) else {}
    except Exception:  # noqa: BLE001 -- no policy: the fallbacks below
        return {}


def _positive(raw: Any) -> Optional[float]:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def block_ttl_s() -> float:
    """How long an account-level refusal is believed before one caller may
    ask Google again: the operator's ``JARVIS_GCP_ACCOUNT_BLOCK_TTL_S``, else
    the policy's ``gcp_account.billing_block_ttl_s``."""
    return (_positive((os.environ.get("JARVIS_GCP_ACCOUNT_BLOCK_TTL_S") or "").strip())
            or _positive(_policy().get("billing_block_ttl_s")) or _FALLBACK_TTL_S)


@dataclass
class _Block:
    reason: str
    since: float
    until: float
    source: str
    refused: int = 0          # calls answered from the record instead of Google


_LOCK = threading.Lock()
_BLOCKS: Dict[str, _Block] = {}          # state -> its record


# -- remembered across boots -------------------------------------------------------------------------------
# An account-level state (billing disabled) was learned again by every boot,
# by a refused call. It is kept in a private file (0600, ``<data>/gcp/
# account_state.json``) with what it was true of: the project and a digest of
# the credentials file. A different project, other credentials, the lapse of
# its period or ``recheck()`` and it is not believed.

_restored = False


def _store_path():
    return _state_dirs().data_dir / "gcp" / "account_state.json"


def _persisting() -> bool:
    return _policy().get("persist_account_block") is True


def _identity() -> Tuple[str, str]:
    """(project, credentials digest) the record is true of; reads files."""
    import hashlib
    try:
        from backend.core import gcp_auth
        path = gcp_auth.credentials_file()
        digest = hashlib.sha256(open(path, "rb").read()).hexdigest()[:16] if path else ""
        return gcp_auth.project_id() or "", digest
    except Exception as exc:  # noqa: BLE001
        logger.debug("[GCP] identity unreadable: %s", exc)
        return "", ""


def _remember(block: _Block) -> None:
    project, digest = _identity()
    entry = {"project_id": project, "account_digest": digest, "observed_at": block.since,
             "expires_at": block.until, "source": block.source}
    _update_store(lambda kept: {**kept, block.reason: entry})


def _forget_stored(states: Any) -> None:
    gone = set(states)
    _update_store(lambda kept: {k: v for k, v in kept.items() if k not in gone})


def _update_store(change: Any) -> None:
    if not _persisting():
        return
    try:
        state_dirs.atomic_update_json(_store_path(), lambda raw: change(raw if isinstance(raw, dict) else {}))
    except Exception as exc:  # noqa: BLE001 -- memory still holds it; the next boot asks Google
        logger.debug("[GCP] account state not written: %s", exc)


def _restore() -> None:
    """Once per process: believe a remembered account-level state that is
    still true of this project and these credentials, and still in its period."""
    global _restored
    if _restored:
        return
    _restored = True
    if not _persisting():
        return
    try:
        import json
        kept = json.loads(_store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    _believe(kept if isinstance(kept, dict) else {})


def _believe(kept: Dict[str, Any]) -> None:
    now, here, stale = time.time(), _identity(), []
    for state, entry in kept.items():
        try:
            still = (_SCOPE.get(state, "") is None and (entry["project_id"], entry["account_digest"]) == here
                     and float(entry["observed_at"]) <= now < float(entry["expires_at"]))
        except (KeyError, TypeError, ValueError):
            still = False
        if not still:
            stale.append(state)
            continue
        _BLOCKS.setdefault(state, _Block(state, float(entry["observed_at"]), float(entry["expires_at"]),
                                         f"remembered: {entry.get('source') or 'an earlier boot'}"))
        logger.info("[GCP] %s, as an earlier boot found it (until %s): not asked again until then",
                    state, time.strftime("%H:%M", time.localtime(float(entry["expires_at"]))))
    if stale:
        _forget_stored(stale)


def recheck() -> None:
    """The operator's ``recheck``: forget every state, here and remembered, so
    the next call asks Google."""
    with _LOCK:
        states = list(_BLOCKS)
        _BLOCKS.clear()
    _forget_stored(set(states) | set(_SCOPE))
    logger.info("[GCP] account state forgotten: the next call asks Google")


def _applies(state: str, service: Optional[str]) -> bool:
    """Does *state* refuse *service* (None: the account as a whole)?"""
    scope = _SCOPE.get(state)
    return scope is None or (service is not None and scope == service)


def classify(error: Any) -> Optional[str]:
    """The account-level state *error* reports, or None when it is about the
    call itself (a missing rule, a quota, a permission, the network)."""
    try:
        structured = {str(getattr(error, "reason", "") or "")}
        for item in (getattr(error, "errors", None) or []):
            if isinstance(item, dict):
                structured.add(str(item.get("reason") or ""))
        text = str(error).lower()
        for state, (reasons, phrases) in _SIGNS.items():
            if structured & set(reasons) or any(p in text for p in phrases):
                return state
    except Exception:  # noqa: BLE001
        pass
    return None


def note(error: Any, *, source: str = "") -> Optional[str]:
    """If *error* is an account- or service-level refusal, record it and
    return the state (the caller stops: no retry can help). Said once per
    onset, at WARNING, with what to do; None for any other error."""
    state = classify(error)
    if state is None:
        return None
    now = time.time()
    with _LOCK:
        held = _BLOCKS.get(state)
        fresh = held is None or now >= held.until
        if fresh:
            _BLOCKS[state] = _Block(state, now, now + block_ttl_s(), source)
        else:
            held.until = now + block_ttl_s()             # still refused: believed for another period
        found = _BLOCKS[state]
    if fresh and _SCOPE.get(state) is None:
        _remember(found)                                 # the account's own state: the next boot knows it
    if fresh:
        scope = _SCOPE.get(state)
        logger.warning("[GCP] %s (first seen by %s). %s calls are skipped for %.0f min at a time until it answers.",
                       _REMEDY.get(state, state), source or "a GCP call",
                       "GCP" if scope is None else _SERVICE_NAMES.get(scope, scope), block_ttl_s() / 60.0)
    return state


#: How a service is named when it is said.
_SERVICE_NAMES: Dict[str, str] = {CLOUD_SQL: "Cloud SQL"}


def _standing(service: Optional[str]) -> Optional[_Block]:
    _restore()
    now = time.time()
    for state, block in _BLOCKS.items():
        if now < block.until and _applies(state, service):
            return block
    return None


def blocked(service: Optional[str] = None) -> Optional[str]:
    """The state that refuses *service* right now (None: the account as a
    whole -- only an account-level state), or None: ask Google."""
    with _LOCK:
        block = _standing(service)
        if block is None:
            return None                                # none, or lapsed: the next caller asks again
        block.refused += 1
        return block.reason


def clear(service: Optional[str] = None) -> None:
    """A call to *service* succeeded (or a test begins): what refused it no
    longer stands -- the account's states, and that service's. ``clear()``
    with no service: the account answers (its states only)."""
    now = time.time()
    with _LOCK:
        was = [_BLOCKS.pop(state) for state in [st for st in _BLOCKS if _applies(st, service)]]
    if any(_SCOPE.get(b.reason) is None for b in was):
        _forget_stored(b.reason for b in was if _SCOPE.get(b.reason) is None)
    for block in was:
        if now < block.until:
            scope = _SCOPE.get(block.reason)
            logger.info("[GCP] %s answers again (%s cleared after %.0f s)",
                        "the project" if scope is None else _SERVICE_NAMES.get(scope, scope),
                        block.reason, now - block.since)


def reset() -> None:
    """Forget every state (a test begins); the remembered file is not read again."""
    global _restored
    with _LOCK:
        _BLOCKS.clear()
        _restored = True


def restart_for_tests() -> None:
    """As a new process: nothing in memory, the remembered file read by the next question."""
    global _restored
    with _LOCK:
        _BLOCKS.clear()
        _restored = False


def refuses_endpoint(endpoint: Optional[str]) -> Optional[str]:
    """The account-level state that refuses a request to *endpoint* now, or
    None: a backend off this host is GCP's to serve (Cloud Run, a GCP VM) and
    is refused while the account refuses every call; one on this host
    (loopback, ``localhost``) never is. Every caller of a GCP-hosted endpoint
    asks this before it spends a request."""
    from urllib.parse import urlparse
    import ipaddress

    host = (urlparse((endpoint or "").strip()).hostname or "").strip("[]").lower()
    if not host or host == "localhost":
        return None
    try:
        if ipaddress.ip_address(host).is_loopback:
            return None
    except ValueError:
        pass                                            # a name: not this host
    return blocked()


def remedy(state: Optional[str]) -> Optional[str]:
    """What an operator can do about *state* (an account- or service-level
    refusal), as said when it was first seen; None for anything else."""
    return _REMEDY.get(state or "")


def status(service: Optional[str] = None) -> Dict[str, Any]:
    with _LOCK:
        b = _standing(service)
        if b is None:
            return {"blocked": False}
        return {"blocked": True, "reason": b.reason, "since": b.since, "retry_after_s": round(b.until - time.time(), 1),
                "first_seen_by": b.source, "calls_skipped": b.refused}


__all__ = ["BILLING_DISABLED", "CLOUD_SQL", "CLOUD_SQL_INSTANCE_MISSING", "block_ttl_s", "blocked", "classify", "recheck",
           "clear", "note", "refuses_endpoint", "remedy", "reset", "status"]


def main(argv: Optional[list] = None) -> int:
    """``python -m backend.core.gcp_account_state recheck`` (or ``status``)."""
    import sys
    words = list(sys.argv[1:] if argv is None else argv)
    if words == ["recheck"]:
        recheck()
        print("GCP account state forgotten: the next call asks Google")
        return 0
    if words == ["status"]:
        print(status())
        return 0
    print("usage: python -m backend.core.gcp_account_state recheck|status")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

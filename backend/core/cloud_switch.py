"""cloud_switch -- ONE switch for everything GCP: the policy's ``cloud.gcp.enabled``.

There were five ways to say "GCP is on", read in sixty places with different
defaults (``GCP_ENABLED``, ``GCP_VM_ENABLED``, ``JARVIS_SPOT_VM_ENABLED``,
``JARVIS_GCP_ENABLED`` -- on unless said otherwise -- ``GCP_SPOT_VM_ENABLED``),
and two modules that set one of them themselves. On 2026-12-27 the boot said
"GCP: Disabled" (``JARVIS_GCP_ENABLED=false``) while an overlay file set
another of the five: the VM manager came up, its monitoring loop ran, and the
import of its client libraries alone held the event loop for 3.5 s.

Now the policy decides and the flags follow it:

* :func:`gcp_enabled` is the answer. An unreadable policy is "off": GCP costs
  money, and nothing here needs it.
* :func:`apply` -- run where the environment is loaded
  (``env_bootstrap.load_env_once``), so in every process -- turns every flag
  the policy lists (``cloud.gcp.flags``) OFF in the environment while the
  switch is off. Each of the sixty readers then reads "off" without knowing
  about the switch, and a child process inherits it.
* While the switch is on, the flags say which parts run, as before.
* :func:`compute_library` is the one door to Google's compute library, and it
  is shut while the switch is off: loaded, it costs 137 MB and 1.3 s.

Precedence, one rule: while the switch is off it outranks every file AND
the shell for the names it lists (:func:`forced`); the one loader never
applies a file's value for them. Whoever asked for "on" is named in ONE
warning a process (the file's path, or "the environment").

Standard library only at import. NEVER raises, but for :func:`compute_library`.
"""
from __future__ import annotations

import importlib
import logging
import os
from typing import Any, Dict, Mapping, MutableMapping, Optional, Set, Tuple

logger = logging.getLogger(__name__)

SECTION = "cloud"
_ON = ("1", "true", "yes", "on")
#: Who asked, when it was the shell or a parent process (``env_bootstrap.ENVIRONMENT``'s words).
ENVIRONMENT = "the environment"
#: (flag, who asked for it on) already named in a warning.
_SAID: Set[Tuple[str, str]] = set()


def _gcp() -> Dict[str, Any]:
    try:
        from . import policy_file              # beside this module, under either of its import names
        found = policy_file.section(SECTION).get("gcp")
        return found if isinstance(found, dict) else {}
    except Exception:  # noqa: BLE001 -- no policy: off
        return {}


def gcp_enabled() -> bool:
    """Is GCP switched on? The policy's ``cloud.gcp.enabled``, exactly ``true``."""
    return _gcp().get("enabled") is True


def compute_library() -> Any:
    """``google.cloud.compute_v1``, or ``None``, unloaded, while GCP is off.
    Raises ImportError when GCP is on and the library is not installed."""
    return importlib.import_module("google.cloud.compute_v1") if gcp_enabled() else None


def gcp_flags() -> Tuple[str, ...]:
    """The environment names that switch a part of GCP on (``cloud.gcp.flags``)."""
    found = _gcp().get("flags")
    return tuple(str(name) for name in found) if isinstance(found, (list, tuple)) else ()


def forced() -> Dict[str, str]:
    """The names this switch decides right now, with the value each reads:
    every listed flag "false" while GCP is off; nothing while it is on."""
    return {} if gcp_enabled() else {name: "false" for name in gcp_flags()}


def _is_on(value: Any) -> bool:
    return str(value if value is not None else "").strip().lower() in _ON


def apply(environ: Optional[MutableMapping[str, str]] = None,
          offered: Optional[Mapping[str, Tuple[str, str]]] = None) -> Tuple[str, ...]:
    """While GCP is off, every flag in the policy's list reads "false" in
    *environ*. *offered*: what the configuration files would set (name ->
    (value, file)), for the warning. The names that said "on" and were
    overruled."""
    environ = os.environ if environ is None else environ
    try:
        decided = forced()
        asked = {name: ENVIRONMENT for name in decided if _is_on(environ.get(name))}
        asked.update({name: where for name, (value, where) in (offered or {}).items()
                      if name in decided and _is_on(value)})
        environ.update(decided)
        _say_overruled(asked)
        return tuple(name for name in decided if name in asked)
    except Exception:  # noqa: BLE001
        logger.debug("[Cloud] the GCP switch was not applied", exc_info=True)
        return ()


def _say_overruled(asked: Mapping[str, str]) -> None:
    """ONE warning for the flags that asked for GCP while it is off, by who
    asked; a (flag, asker) pair is said once a process."""
    new = {name: where for name, where in asked.items() if (name, where) not in _SAID}
    if not new:
        return
    _SAID.update(new.items())
    by_asker: Dict[str, list] = {}
    for name, where in sorted(new.items()):
        by_asker.setdefault(where, []).append(f"{name}=true")
    logger.warning("[Cloud] GCP stays OFF: cloud.gcp.enabled is false in the policy file, and it outranks "
                   "every file and the shell. Ignored: %s. To use GCP, set cloud.gcp.enabled: true.",
                   "; ".join(f"{', '.join(names)} from {where}" for where, names in by_asker.items()))


def may_switch_on(name: str) -> bool:
    """May code set the flag *name* itself? Only while GCP is on."""
    if gcp_enabled():
        return True
    logger.info("[Cloud] %s stays off: GCP is off (cloud.gcp.enabled)", name)
    return False


__all__ = ["SECTION", "apply", "compute_library", "forced", "gcp_enabled", "gcp_flags", "may_switch_on"]

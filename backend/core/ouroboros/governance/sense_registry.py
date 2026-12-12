"""sense_registry - the one list of JARVIS's senses that O+V reads.

Every reader of a sense named it by its own string: the engine took
``Sense.name`` from each declaration ("sight"), proof of effect guessed a
sense from a ``Source:`` trailer by looking for "vision" in it (no sense is
called that), the intake layer built each sensor in its own copied block,
and ``/senses`` listed only the sensors that happened to be running. Nothing
held these together, so they drifted.

Here the senses are DECLARED once, in the policy file (``senses.declared``:
each sense's id, the class that declares it to the engine, and its policy
section), and every reader asks this module:

* :func:`entries` -- the senses whose declaration holds, in policy order;
* :func:`entry` -- a sense by its id;
* :func:`declared_ids` -- every declared id in policy order, without importing
  a single sense class (for readers that only name senses, such as the
  cockpit's snake, whose body is one segment per declared sense);
* :func:`canonical` -- the declared id a speaker's name stands for, if any;
* :func:`problems` -- why a declaration does not hold (said at boot by the
  intake layer, pinned empty by a test);
* :func:`intake_refuses` -- the senses whose proposals no intake would take
  (their source is not an envelope source): findings only, said by ``/senses``.

A declaration holds when its class imports, is a ``Sense``, carries the
sense's id as its ``name`` and a ``source``, and its policy section exists.
The class keeps its own ``source`` (the class is the declaration: the policy
names it, never repeats it). Nothing here runs at import; NEVER raises.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import importlib
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("Ouroboros.SenseRegistry")

#: The policy section, and its key, that declare the senses.
SECTION = "senses"
KEY = "declared"


@dataclass(frozen=True)
class SenseEntry:
    """One declared sense whose declaration holds."""

    id: str
    declaration: str          # "package.module:ClassName"
    section: str              # its own policy section
    source: str               # the intake source its proposals carry (from the class)
    sense_class: Any

    def make(self) -> Any:
        """A fresh declaration for the engine (``SenseSensor(entry.make(), ...)``)."""
        return self.sense_class()


def _declared() -> Tuple[List[Tuple[str, Dict[str, Any]]], List[str]]:
    """``[(id, spec)]`` in policy order, and why the declaration list itself does not hold."""
    try:
        from backend.core import policy_file
        found = (policy_file.section(SECTION) or {}).get(KEY)
    except Exception as exc:  # noqa: BLE001
        return [], [f"the policy file could not be read ({type(exc).__name__}: {exc})"]
    if not isinstance(found, dict) or not found:
        return [], [f"{SECTION}.{KEY} is not in the policy: no sense is declared"]
    out: List[Tuple[str, Dict[str, Any]]] = []
    why: List[str] = []
    for sid, spec in found.items():
        if not isinstance(spec, dict):
            why.append(f"{SECTION}.{KEY}.{sid} is not a mapping")
            continue
        out.append((str(sid), spec))
    return out, why


def _resolve(sid: str, spec: Dict[str, Any]) -> Tuple[Optional[SenseEntry], str]:
    declaration = str(spec.get("declaration") or "").strip()
    section = str(spec.get("section") or "").strip()
    if ":" not in declaration or not section:
        return None, f"sense {sid!r}: 'declaration' (module:Class) and 'section' are both required"
    module_name, _, class_name = declaration.partition(":")
    try:
        cls = getattr(importlib.import_module(module_name), class_name)
    except Exception as exc:  # noqa: BLE001
        return None, f"sense {sid!r}: {declaration} does not import ({type(exc).__name__}: {exc})"
    from backend.core.ouroboros.governance.intake.sensors.sense_sensor import Sense
    if not (isinstance(cls, type) and issubclass(cls, Sense)):
        return None, f"sense {sid!r}: {declaration} is not a Sense"
    if str(getattr(cls, "name", "")) != sid:
        return None, f"sense {sid!r}: {declaration} calls itself {getattr(cls, 'name', '')!r}"
    source = str(getattr(cls, "source", "") or "").strip()
    if not source:
        return None, f"sense {sid!r}: {declaration} names no source"
    try:
        from backend.core import policy_file
        if section not in policy_file.sections():
            return None, f"sense {sid!r}: its policy section {section!r} is not in the policy"
    except Exception as exc:  # noqa: BLE001
        return None, f"sense {sid!r}: the policy could not be read ({type(exc).__name__})"
    return SenseEntry(sid, declaration, section, source, cls), ""


def _all() -> Tuple[List[SenseEntry], List[str]]:
    declared, why = _declared()
    held: List[SenseEntry] = []
    seen_sources: Dict[str, str] = {}
    for sid, spec in declared:
        found, problem = _resolve(sid, spec)
        if found is None:
            why.append(problem)
            continue
        other = seen_sources.get(found.source)
        if other is not None:
            why.append(f"sense {sid!r} carries the source {found.source!r} that {other!r} carries")
            continue
        seen_sources[found.source] = sid
        held.append(found)
    return held, why


def entries() -> List[SenseEntry]:
    """Every sense whose declaration holds, in policy order. NEVER raises."""
    try:
        return _all()[0]
    except Exception:  # noqa: BLE001
        logger.debug("[SenseRegistry] entries unreadable", exc_info=True)
        return []


def problems() -> List[str]:
    """Why each declaration that does not hold does not. NEVER raises."""
    try:
        return _all()[1]
    except Exception as exc:  # noqa: BLE001
        return [f"the sense registry could not be read ({type(exc).__name__}: {exc})"]


def ids() -> Tuple[str, ...]:
    return tuple(e.id for e in entries())


def declared_ids() -> Tuple[str, ...]:
    """Every declared sense id, in policy order, whether or not its class
    imports: naming a sense is not running it. NEVER raises."""
    try:
        return tuple(_key(sid) for sid, _spec in _declared()[0])
    except Exception:  # noqa: BLE001
        logger.debug("[SenseRegistry] declared ids unreadable", exc_info=True)
        return ()


def _key(name: Any) -> str:
    return str(name or "").strip().lower()


def canonical(name: Any, among: Tuple[str, ...]) -> Optional[str]:
    """The id in *among* (as :func:`declared_ids` gives them) that *name*
    stands for -- case and spaces do not matter -- or None."""
    want = _key(name)
    return want if want and want in among else None


def entry(sense_id: Any) -> Optional[SenseEntry]:
    """The sense *sense_id* (as declared; case and spaces do not matter), or None."""
    want = str(sense_id or "").strip().lower()
    return next((e for e in entries() if e.id == want), None) if want else None


def intake_refuses() -> Dict[str, str]:
    """``{sense id: why}`` for each sense that reaches no intake: its source
    is not one intake takes, or the sense itself proposes nothing yet."""
    try:
        from backend.core.ouroboros.governance.intake.intent_envelope import _VALID_SOURCES
    except Exception as exc:  # noqa: BLE001
        return {e.id: f"intake sources unreadable ({type(exc).__name__})" for e in entries()}
    said = {e.id: f"its source {e.source!r} is not an intake source" for e in entries()
            if e.source not in _VALID_SOURCES}
    for e in entries():
        if e.id not in said and not getattr(e.sense_class, "proposes", True):
            said[e.id] = "it reports findings and proposes nothing yet"
    return said


__all__ = ["KEY", "SECTION", "SenseEntry", "canonical", "declared_ids", "entries", "entry", "ids", "intake_refuses",
           "problems"]

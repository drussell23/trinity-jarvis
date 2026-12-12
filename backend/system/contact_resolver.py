"""
Contact Resolver — macOS Contacts integration via JXA.

Queries macOS Contacts.app for contact information (name, phone, email)
using JavaScript for Automation (backend.system.jxa: the name is an
argument to the script, never script text; spawned off the event loop).

Boundary Principle (Manifesto §4):
  Deterministic: JXA query, result parsing, caching.
  Agentic: None — pure data retrieval.

Note: First call triggers macOS Contacts permission prompt (one-time approval).
      JXA launches Contacts.app if not running (lightweight, no visible window).
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_CACHE_TTL_S = int(os.environ.get("JARVIS_CONTACTS_CACHE_TTL_S", "3600"))


def _max_matches() -> int:
    """How many matching people one lookup reads (``JARVIS_CONTACTS_MAX_MATCHES``)."""
    try:
        return max(1, int(os.environ.get("JARVIS_CONTACTS_MAX_MATCHES", "") or 5))
    except ValueError:
        return 5


#: argv[0] = the name to look for, argv[1] = how many people to read.
_PEOPLE_SCRIPT = """
function run(argv) {
  var app = Application('Contacts');
  var people = app.people.whose({name: {_contains: argv[0]}});
  var n = Math.min(people.length, parseInt(argv[1], 10));
  var results = [];
  for (var i = 0; i < n; i++) {
    var p = people[i];
    var phones = [], emails = [];
    try { phones = p.phones().map(function (x) { return {label: x.label(), value: x.value()}; }); } catch (e) {}
    try { emails = p.emails().map(function (x) { return {label: x.label(), value: x.value()}; }); } catch (e) {}
    results.push({name: p.name(), phones: phones, emails: emails});
  }
  return JSON.stringify(results);
}
"""


#: Every person: id, name, phone numbers, email addresses -- one bulk read
#: (the properties of all people at once: 686 people in ~2 s on this Mac,
#: 2026-11-17), never one Apple Event per person.
_DIRECTORY_SCRIPT = """
function run(argv) {
  var people = Application('Contacts').people;
  var ids = people.id(), names = people.name();
  var phones = people.phones.value(), emails = people.emails.value();
  return JSON.stringify(ids.map(function (id, i) {
    return {id: id, name: names[i], phones: phones[i] || [], emails: emails[i] || []};
  }));
}
"""


def directory_ttl_s() -> float:
    """How long the directory read stands before it is read again
    (``JARVIS_CONTACTS_DIRECTORY_TTL_S``)."""
    try:
        return max(0.0, float(os.environ.get("JARVIS_CONTACTS_DIRECTORY_TTL_S", "") or 600.0))
    except ValueError:
        return 600.0


@dataclass(frozen=True)
class Person:
    """One person in Contacts: its id (stable), its name, and the handles a
    message can be addressed to."""

    id: str
    name: str
    phones: Tuple[str, ...] = ()
    emails: Tuple[str, ...] = ()

    @property
    def handles(self) -> Tuple[str, ...]:
        return self.phones + self.emails


@dataclass
class ContactInfo:
    """Resolved contact from macOS Contacts."""

    name: str
    phones: List[Dict[str, str]] = field(default_factory=list)
    emails: List[Dict[str, str]] = field(default_factory=list)
    confidence: float = 1.0
    resolution_time_ms: float = 0.0


@dataclass
class _CacheEntry:
    contact: Optional[ContactInfo]
    created_at: float  # time.monotonic()


class ContactResolver:
    """Query macOS Contacts for contact information.

    Uses JXA (JavaScript for Automation) via ``osascript -l JavaScript``
    for native JSON output.  Results are cached with configurable TTL.
    """

    _instance: Optional["ContactResolver"] = None

    def __new__(cls) -> "ContactResolver":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        self._cache: Dict[str, _CacheEntry] = {}
        self._people: Optional[Tuple[Person, ...]] = None
        self._people_at = 0.0
        self._people_lock: Optional[asyncio.Lock] = None
        logger.info("[ContactResolver] initialized")

    async def people(self, *, refresh: bool = False) -> Optional[Tuple[Person, ...]]:
        """Everyone in Contacts (read in one query, kept for
        :func:`directory_ttl_s`; concurrent callers share one read). None
        when Contacts could not be read -- not "nobody": a caller that needs
        to know who a name is must not take an unread directory for an
        empty one. NEVER raises."""
        fresh = self._people is not None and time.monotonic() - self._people_at < directory_ttl_s()
        if fresh and not refresh:
            return self._people
        if self._people_lock is None:
            self._people_lock = asyncio.Lock()
        async with self._people_lock:
            if not refresh and self._people is not None and time.monotonic() - self._people_at < directory_ttl_s():
                return self._people
            from backend.system.jxa import run_jxa

            result = await run_jxa(_DIRECTORY_SCRIPT, key="jxa:Contacts")
            if not result.ok or not isinstance(result.value, list):
                logger.warning("[ContactResolver] the Contacts directory was not read: %s %s",
                               result.status, (result.error or "")[:200])
                return None
            people: List[Person] = []
            for item in result.value:
                if not isinstance(item, dict) or not item.get("id") or not str(item.get("name") or "").strip():
                    continue
                people.append(Person(id=str(item["id"]), name=str(item["name"]).strip(),
                                     phones=tuple(str(v) for v in item.get("phones") or () if v),
                                     emails=tuple(str(v) for v in item.get("emails") or () if v)))
            self._people, self._people_at = tuple(people), time.monotonic()
            logger.info("[ContactResolver] directory: %d people", len(people))
            return self._people

    async def resolve(self, name: str) -> Optional[ContactInfo]:
        """Resolve a contact by name from macOS Contacts.

        Returns the best-matching ContactInfo or None if not found.
        """
        if not name or not name.strip():
            return None

        normalized = name.strip().lower()

        # Cache hit
        if normalized in self._cache:
            entry = self._cache[normalized]
            if time.monotonic() - entry.created_at < _CACHE_TTL_S:
                return entry.contact

        t0 = time.monotonic()

        from backend.system.jxa import run_jxa

        # The name reaches the script as an argument (argv), never as script
        # text: nothing in a name can change the query.
        result_jxa = await run_jxa(_PEOPLE_SCRIPT, name.strip(), _max_matches(), key="jxa:Contacts")
        if not result_jxa.ok:
            logger.warning("[ContactResolver] Contacts query for '%s': %s %s",
                           name, result_jxa.status, result_jxa.error[:200])
            if result_jxa.status != "no_answer":       # an unanswered query is not "no such contact"
                self._cache[normalized] = _CacheEntry(None, time.monotonic())
            return None
        contacts: List[Dict[str, Any]] = result_jxa.value or []
        if not contacts:
            self._cache[normalized] = _CacheEntry(None, time.monotonic())
            return None

        best = contacts[0]
        elapsed_ms = (time.monotonic() - t0) * 1000
        result = ContactInfo(
            name=best.get("name", name),
            phones=best.get("phones", []),
            emails=best.get("emails", []),
            resolution_time_ms=elapsed_ms,
        )
        self._cache[normalized] = _CacheEntry(result, time.monotonic())
        logger.info(
            "[ContactResolver] '%s' -> '%s' (%d phones, %d emails) in %.0fms",
            name, result.name, len(result.phones), len(result.emails), elapsed_ms,
        )
        return result

    def clear_cache(self) -> None:
        """Flush the contact cache."""
        self._cache.clear()
        self._people, self._people_at = None, 0.0


def get_contact_resolver() -> ContactResolver:
    """Get the singleton ContactResolver instance."""
    return ContactResolver()

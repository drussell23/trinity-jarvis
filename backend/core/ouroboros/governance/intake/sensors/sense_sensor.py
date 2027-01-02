"""
sense_sensor - one engine for what JARVIS's senses show to be SYSTEMATIC (Senses -> O+V, step 3).

The runtime's senses keep their own ledgers (hearing outcomes, voice
verdicts, the turn trace, the hands' causal ledger). A sense sensor READS one
-- it never writes it, and nothing of the runtime imports O+V -- and turns
what recurs into proposals through the ONE route every producer of
model-proposed work takes (``proposal_inbox.route_proposal``).
``MishearingSensor`` was this for one sense; four more copies of it would be
four copies of the same engine. This module is that engine, and a sense is a
DECLARATION handed to it (:class:`Sense`):

* **read**: the ledger's records, by the runtime's own reader (the format
  has one owner), off the event loop;
* **cluster**: by structure -- each record yields ``(key, weight, carried)``
  entries (:func:`clustered`); a key is what makes two events the same
  defect;
* **gate**: a cluster counts only past the sense's ``min_sessions`` (separate
  runs of JARVIS) and ``min_recurrence``, so one noisy evening is never a
  goal; ranked by summed weight (recurrence x severity);
* **propose**: at most ``max_proposals`` per pass, each built by the sense
  (its closed class of goal) and routed through the inbox and Goal
  Discovery's gate.

MODE
----
``senses.mode`` in the policy file is the operator's: ``observe`` (clusters
are found and reported -- :attr:`SenseSensor.findings`, the log -- what each
would have proposed is written down (``sense_shadow``), and NOTHING is
proposed), ``propose`` (proposals are routed; what may then run
unattended is the Sentinel's ceiling, not this module's) and ``act``. A mode
that does not hold is ``observe``, said once: the engine fails toward doing
less.

THE ACT LOCK: ``act`` is in force only with an owner scope the owner
authority verified (North Star 1: "Autonomous ``act`` is locked behind Item
6"; the ladder "tops out at ``propose`` until then"). Item 6a's signed scope
is not built, so nothing can verify one: a declared ``act`` is ``propose``,
said once in the log and wherever the mode is shown (``/senses``, the
cockpit's header). :func:`mode_in_force` alone decides it, and its
``owner_scope`` is the ONE seam a verified scope will come through.

A sense whose own policy does not hold proposes nothing (its ``policy()``
returns None and says why). The loop NEVER raises, and polls at the sense's
interval -- the last one that held when it stops holding; with none ever, the
sensor stops.

WAKING
------
The interval is the BACKSTOP. A sense names the files of its ledger
(:meth:`Sense.watch`), and between passes the sensor waits on them
(``core.file_watch``: the kernel says when a file changes -- no polling, and
nothing at all while O+V is not running): a change starts the next pass
early, once the ledger has been quiet for ``senses.settle_s`` (a
conversation writes many records; they are read as one pass), and never
later than the interval. There is no channel from the runtime to O+V: the
file is the signal. Where files cannot be watched, or a sense names none,
the interval is all there is.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import weakref
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, TypeVar

logger = logging.getLogger("Ouroboros.SenseSensor")

OBSERVE, PROPOSE, ACT = "observe", "propose", "act"
MODES = (OBSERVE, PROPOSE, ACT)

#: No owner scope is verified: what :func:`mode_in_force` is given until Item 6a's
#: signed scope exists. Nothing in this module can make it True.
NO_OWNER_SCOPE = False
#: Why a declared ``act`` is not in force: said once in the log, and wherever the mode is shown.
ACT_CAPPED = "act is declared, capped at propose: no owner scope is verified, Item 6a is not built"

#: The sense sensors of this process (``/senses`` reads them); a sensor dropped is forgotten.
_LIVE: "weakref.WeakSet[SenseSensor]" = weakref.WeakSet()

#: Policy problems already said (one warning per distinct problem).
_SAID: set = set()


def _say_once(problem: str) -> None:
    if problem not in _SAID:
        _SAID.add(problem)
        logger.warning("[SenseSensor] %s", problem)


def mode_in_force(declared: Any, owner_scope: bool = NO_OWNER_SCOPE) -> str:
    """Which mode is in force for a *declared* ``senses.mode``. Pure.

    ``act`` is in force only when *owner_scope* is True: the owner authority
    verified a scope (module docstring, THE ACT LOCK). Nothing passes one yet
    and nothing here verifies one, so ``act`` is ``propose``. A value that is
    not a mode is ``observe``, the strictest."""
    found = declared.strip().lower() if isinstance(declared, str) else ""
    if found not in MODES:
        return OBSERVE
    if found == ACT and owner_scope is not True:
        return PROPOSE
    return found


def declared_mode() -> Optional[str]:
    """``senses.mode`` as the policy says it (trimmed, lower case; "" when it
    is not there). None when the policy cannot be read, said once. NEVER raises."""
    try:
        from backend.core import policy_file
        return str((policy_file.section("senses") or {}).get("mode") or "").strip().lower()
    except Exception as exc:  # noqa: BLE001
        _say_once(f"senses.mode could not be read ({type(exc).__name__}): observing only")
        return None


def _is_capped(declared: Optional[str], found: str) -> bool:
    """Was ``act`` declared, and is *found* -- the mode in force -- less?"""
    return declared == ACT and found != ACT


def capped() -> str:
    """Why the declared mode is not the one in force (:data:`ACT_CAPPED`), for
    whatever shows the mode; "" when nothing caps it. NEVER raises."""
    declared = declared_mode()
    return ACT_CAPPED if _is_capped(declared, mode_in_force(declared)) else ""


def mode() -> str:
    """The mode in force (:func:`mode_in_force` of ``senses.mode``): what a
    sense sensor may do with what it finds. Not in the policy, unreadable or
    not a mode: ``observe``; a capped ``act``: ``propose``. Each is said once.
    NEVER raises."""
    declared = declared_mode()
    found = mode_in_force(declared)
    if declared is not None and declared not in MODES:
        _say_once(f"senses.mode is {declared!r}, not one of {', '.join(MODES)}: observing only")
    elif _is_capped(declared, found):
        _say_once(f"senses.mode: {ACT_CAPPED}")
    return found


def settle_s() -> float:
    """``senses.settle_s``: how long a ledger must be quiet after a change
    before it is read. Not in the policy, unreadable or not a number above
    zero: no settling (a change is read at once). NEVER raises."""
    try:
        from backend.core import policy_file
        declared = float((policy_file.section("senses") or {}).get("settle_s") or 0.0)
    except Exception:  # noqa: BLE001
        return 0.0
    return declared if declared > 0 else 0.0


def proposes(found_mode: str) -> bool:
    """May proposals be routed in *found_mode*?"""
    return found_mode in (PROPOSE, ACT)


@dataclass
class SenseCluster:
    """One systematic finding of a sense: its structural key and the evidence for it."""

    key: Tuple[Any, ...]
    sessions: set = field(default_factory=set)
    recurrence: int = 0
    weight: float = 0.0
    records: List[Mapping[str, Any]] = field(default_factory=list)

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(list(self.key)).encode("utf-8")).hexdigest()[:12]

    @property
    def rank(self) -> float:
        return self.weight

    def carry(self, carried: Any) -> None:
        """Keep what an entry carried beside its key (a sense's own evidence)."""


@dataclass
class PlacedCluster(SenseCluster):
    """A finding with every place its records name (``path in function``: the
    code a fix would go in, as the ledger's own records say it)."""

    places: "Counter[str]" = field(default_factory=Counter)

    def carry(self, carried: Any) -> None:
        if carried:
            self.places[str(carried)] += 1

    @property
    def place(self) -> str:
        """The place its records name most ("" when none does); ties by name."""
        if not self.places:
            return ""
        return sorted(self.places.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def split_place(place: str) -> Tuple[str, str]:
    """``path in function`` -> (path, function)."""
    path, _, function = str(place or "").partition(" in ")
    return path.strip(), function.strip()


def fix_target(cluster: SenseCluster, repo: Path) -> Tuple[str, str]:
    """``(repo-relative file, "")`` a proposal for *cluster* may target --
    the place its records name most -- or ``("", why not)``: no place, a
    place that is not a Python file of *repo*, a file that is not there, or
    one in a protected zone (refused here and again at the gates)."""
    place = getattr(cluster, "place", "")
    if not place:
        return "", "no record names the code (kept before stages named their opener)"
    path, _function = split_place(place)
    if not path or path.startswith(("/", "..")) or not path.endswith(".py"):
        return "", f"{place} is not a file of this repository"
    try:
        resolved = (repo / path).resolve()
        resolved.relative_to(repo.resolve())
    except (OSError, ValueError):
        return "", f"{place} is not a file of this repository"
    if not resolved.is_file():
        return "", f"{path} is not there"
    from backend.core.ouroboros.governance import protected_zones
    zone = protected_zones.zone_of(path, repo)
    if zone is not None:
        return "", f"{path} is in the protected zone {zone.zone}"
    return path, ""


_C = TypeVar("_C", bound=SenseCluster)

#: What a record contributes: ``(key, weight, carried)`` -- none for a record
#: that says nothing.
Entries = Callable[[Mapping[str, Any]], Iterable[Tuple[Tuple[Any, ...], float, Any]]]


def clustered(records: Sequence[Any], entries: Entries, *, min_sessions: int, min_recurrence: int,
              make: Callable[[Tuple[Any, ...]], _C] = SenseCluster,  # type: ignore[assignment]
              session_of: Callable[[Mapping[str, Any]], str] = lambda r: str(r.get("session") or "")) -> List[_C]:
    """*records*, clustered by the keys *entries* gives them and weighed, best
    first -- only the clusters seen in at least *min_sessions* separate runs
    and at least *min_recurrence* times. A record that is not a mapping, or an
    entry without positive weight, counts for nothing."""
    held: Dict[Tuple[Any, ...], _C] = {}
    for record in records:
        if not isinstance(record, Mapping):
            continue
        for key, weight, carried in entries(record):
            if not (weight and weight > 0):
                continue
            cluster = held.get(key)
            if cluster is None:
                cluster = held[key] = make(key)
            cluster.sessions.add(session_of(record))
            cluster.recurrence += 1
            cluster.weight += float(weight)
            cluster.records.append(record)
            cluster.carry(carried)
    out = [c for c in held.values() if len(c.sessions) >= min_sessions and c.recurrence >= min_recurrence]
    return sorted(out, key=lambda c: (-c.rank, c.fingerprint))


def saturating_score(rank: float, floor: float) -> float:
    """A proposal's score from a cluster's rank: half at *floor* (the sense's
    least evidence), nearer one with more; one when there is no floor."""
    return rank / (rank + floor) if floor > 0 else 1.0


class Sense:
    """What a sense declares to the engine. Subclass and fill in; every
    method but :meth:`policy` and :meth:`read` runs only with a policy that holds."""

    #: The sense's name (``senses.<name>`` in reports and ``/senses``).
    name: str = ""
    #: The envelope source its proposals carry.
    source: str = ""
    #: False for a sense that reports findings and proposes nothing yet
    #: (its ``proposal`` is None for every cluster): said so by ``/senses``.
    proposes: bool = True

    def policy(self) -> Optional[Dict[str, Any]]:
        """The sense's policy, validated (with ``enabled``, ``poll_interval_s``
        and ``max_proposals``); None when it does not hold -- said by the sense."""
        raise NotImplementedError

    def read(self) -> Sequence[Any]:
        """The ledger's records, by the runtime's own reader. Blocking: the engine runs it off the loop."""
        raise NotImplementedError

    def clusters(self, records: Sequence[Any], found: Mapping[str, Any]) -> List[SenseCluster]:
        """What is systematic in *records* (:func:`clustered`), best first."""
        raise NotImplementedError

    def describe(self, cluster: SenseCluster) -> str:
        """One line a person can read, for the report of a finding (no words of the user's that are not public)."""
        return f"{self.name}: {cluster.recurrence} times in {len(cluster.sessions)} runs"

    def proposal(self, cluster: SenseCluster, found: Mapping[str, Any]) -> Any:
        """The ``proposal_inbox.Proposal`` for *cluster*, or None when it may
        not become one (private evidence, a guard). Blocking: run off the loop."""
        raise NotImplementedError

    def envelope(self, proposal: Any, repo: str) -> Any:
        """The intent envelope for a routed *proposal* (always with target files)."""
        raise NotImplementedError

    def after(self, records: Sequence[Any]) -> None:
        """Anything else a pass owes its ledger (a replay, a report). Blocking; a failure is logged, never raised."""

    def watch(self) -> Sequence[Any]:
        """The files of this sense's ledger: a change to one starts the next
        pass early (module docstring, WAKING). None: the interval alone."""
        return ()


class SenseSensor:
    """Polls one sense's ledger; reports what is systematic and, when the mode lets it, proposes it."""

    def __init__(self, sense: Sense, *, router: Any, repo: str, project_root: Any) -> None:
        self.sense = sense
        self._router = router
        self._repo = repo
        self._root = Path(str(project_root)) if project_root is not None else None
        self._task: Optional["asyncio.Task[None]"] = None
        self._running = False
        self._interval: Optional[float] = None
        #: fingerprint -> the routed result of its proposal (``inboxed``, ``duplicate``, ...).
        self.proposed: Dict[str, str] = {}
        #: The last pass's clusters, described (mode ``observe`` reports these and routes nothing).
        self.findings: List[Dict[str, Any]] = []
        self.last_mode: str = ""
        #: Wall-clock time of the last pass that read the ledger (None: none yet).
        self.last_pass: Optional[float] = None
        #: What started the last wait's pass: "change" (the ledger) or "interval" ("" before any).
        self.woken_by: str = ""
        _LIVE.add(self)

    def status(self) -> Dict[str, Any]:
        """What ``/senses`` says of this sensor. NEVER raises."""
        try:
            found = self.sense.policy()
        except Exception:  # noqa: BLE001
            found = None
        return {"sense": self.sense.name, "declared": found is not None,
                "enabled": bool(found and found.get("enabled")), "mode": self.last_mode or mode(),
                "last_pass": self.last_pass, "woken_by": self.woken_by, "findings": list(self.findings), "proposed": dict(self.proposed)}

    async def _found(self, clusters: Sequence[SenseCluster], records: Sequence[Any], found: Mapping[str, Any]) -> None:
        """What a pass found, reported, and said on the event spine under each
        finding's ``f-N`` (``sense_findings``), whatever the mode."""
        sense = self.sense
        self.findings = [{"sense": sense.name, "fingerprint": c.fingerprint, "rank": round(c.rank, 3),
                          "recurrence": c.recurrence, "sessions": len(c.sessions),
                          "said": sense.describe(c)} for c in clusters]
        from backend.core.ouroboros.governance import sense_findings
        await asyncio.to_thread(sense_findings.note, sense, clusters, records, found)

    async def _observed(self, clusters: Sequence[SenseCluster], records: Sequence[Any], found: Mapping[str, Any]) -> None:
        """An observing pass: each finding is reported, and what it would have
        proposed is written down (``sense_shadow``). Nothing is routed."""
        for finding in self.findings:
            logger.info("[SenseSensor] observed (%s, not proposed): %s", self.last_mode, finding["said"])
        from backend.core.ouroboros.governance import sense_shadow
        await asyncio.to_thread(sense_shadow.note, self.sense, clusters, records, found, root=self._root, repo=self._repo)

    async def scan_once(self) -> List[str]:
        """One pass: the routed results (``inboxed``, ``duplicate``, ...). NEVER
        raises, but for a cancellation (a ``BaseException``: no handler here holds it)."""
        sense = self.sense
        found = sense.policy()
        if found is None or not found["enabled"]:
            return []
        try:
            records = await asyncio.to_thread(sense.read)
        except Exception:  # noqa: BLE001 -- an unreadable ledger: nothing to learn from this pass
            logger.debug("[SenseSensor] %s: ledger unreadable", sense.name, exc_info=True)
            return []
        results: List[str] = []
        try:
            found_clusters = sense.clusters(records, found)
            self.last_mode, self.last_pass = mode(), time.time()
            await self._found(found_clusters, records, found)
            if not proposes(self.last_mode):
                await self._observed(found_clusters, records, found)
            else:
                from backend.core.ouroboros.governance import sense_provenance
                from backend.core.ouroboros.governance.autonomy.proposal_inbox import DUPLICATE, route_proposal
                for cluster in found_clusters:
                    # One already in the inbox takes no place: the next finding has its turn.
                    if sum(r != DUPLICATE for r in results) >= found["max_proposals"]:
                        break
                    proposal = await asyncio.to_thread(sense.proposal, cluster, found)
                    if proposal is None:
                        continue
                    # What the sense saw goes with the work, to its commit and its
                    # landing, so proof of effect can judge it (sense_provenance).
                    proposal = await asyncio.to_thread(
                        sense_provenance.stamp, proposal, sense_id=sense.name, cluster=cluster,
                        records=records, envelope=sense.envelope(proposal, self._repo))
                    result = await route_proposal(
                        router=self._router, repo_root=self._root, proposal=proposal,
                        envelope_factory=lambda p=proposal: sense.envelope(p, self._repo))
                    self.proposed[cluster.fingerprint] = str(result)
                    results.append(str(result))
        except Exception:  # noqa: BLE001 -- a proposal that fails is no reason to skip what the pass owes its ledger
            logger.debug("[SenseSensor] %s: proposals failed", sense.name, exc_info=True)
        try:
            await asyncio.to_thread(sense.after, records)
        except Exception:  # noqa: BLE001
            logger.debug("[SenseSensor] %s: after-pass failed", sense.name, exc_info=True)
        try:
            from backend.core.ouroboros.governance import proof_of_effect as poe
            # Judged against the code that made the records: the running kernel's
            # boot commit. Its sense-born landings' cohorts open first (once per boot).
            running = await asyncio.to_thread(poe.running_code, self._root) if self._root is not None else None
            if running is not None:
                await asyncio.to_thread(poe.open_running_cohorts, self._root, running=lambda _root: running)
            transitioned = await asyncio.to_thread(
                poe.observe_sense_pass,
                sense.name,
                records,
                found_clusters if "found_clusters" in locals() else (),
                repo_root=self._root,
                runtime_commit=running[0] if running is not None else "",
            )
            if transitioned and proposes(self.last_mode or mode()):
                for cohort in transitioned:
                    if cohort.state == poe.REGRESSION_DETECTED:
                        await poe.route_regression_remediation(
                            cohort=cohort,
                            router=self._router,
                            repo_root=self._root,
                            repo_name=self._repo,
                        )
        except Exception:  # noqa: BLE001 -- proof-of-effect observation never breaks a sense pass
            logger.debug("[SenseSensor] %s: proof-of-effect pass failed", sense.name, exc_info=True)
        return results

    async def start(self) -> None:
        self._running = True
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name=f"sense_sensor.{self.sense.name}")

    async def stop(self) -> None:
        self._running = False
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    async def _loop(self) -> None:
        """Poll at the sense's interval -- the last one that held, when it
        stops holding; with none ever, the sensor stops (said by the sense's ``policy``)."""
        while self._running:
            await self.scan_once()
            found = self.sense.policy()
            if found is not None:
                self._interval = found["poll_interval_s"]
            if self._interval is None:
                self._running = False
                return
            self.woken_by = await self._until_next_pass(self._interval)

    async def _until_next_pass(self, interval: float) -> str:
        """Wait for the next pass: ``"change"`` when the sense's ledger
        changed (and then went quiet for the settle time), ``"interval"`` at
        the backstop. NEVER raises (but for a cancellation); what cannot be
        watched is waited for by the interval."""
        watch: Any = None
        loop = asyncio.get_running_loop()
        try:
            from backend.core import file_watch
            paths = [Path(str(p)) for p in self.sense.watch()]
            if paths and file_watch.available():
                watch = await loop.run_in_executor(None, file_watch.FileWatch, paths)
        except Exception:  # noqa: BLE001 -- not watched: the interval still polls
            logger.debug("[SenseSensor] %s: ledger not watched", self.sense.name, exc_info=True)
            watch = None
        if watch is None:
            await asyncio.sleep(interval)
            return "interval"
        changed = asyncio.Event()

        def ready() -> None:
            try:
                if watch.drain():
                    changed.set()
            except Exception:  # noqa: BLE001 -- a watch that broke: the interval still polls
                pass
        loop.add_reader(watch.fileno(), ready)
        try:
            deadline = loop.time() + interval
            try:
                await asyncio.wait_for(changed.wait(), timeout=interval)
            except asyncio.TimeoutError:
                return "interval"
            quiet = settle_s()
            while quiet > 0:
                # Read as ONE pass: wait until the ledger has been quiet for
                # the settle time, and never past the backstop.
                changed.clear()
                left = deadline - loop.time()
                if left <= 0:
                    break
                try:
                    await asyncio.wait_for(changed.wait(), timeout=min(quiet, left))
                except asyncio.TimeoutError:
                    break
            return "change"
        finally:
            try:
                loop.remove_reader(watch.fileno())
            except Exception:  # noqa: BLE001
                pass
            watch.close()


def live() -> List[SenseSensor]:
    """The sense sensors of this process, by sense name."""
    return sorted(_LIVE, key=lambda s: s.sense.name)


__all__ = ["ACT", "ACT_CAPPED", "MODES", "NO_OWNER_SCOPE", "OBSERVE", "PROPOSE", "PlacedCluster", "Sense",
           "SenseCluster", "SenseSensor", "capped", "clustered", "declared_mode", "fix_target", "live", "mode",
           "mode_in_force", "proposes", "saturating_score", "settle_s", "split_place"]

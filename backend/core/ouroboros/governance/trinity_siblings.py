"""Trinity sibling bring-up -- the organism starts the Mind and the Nerves it needs.

## Why this exists

O+V (the Body) depends on two sibling repos running as services:

* **J-Prime (Mind)** serves the generation model. Without it the local lane
  has nothing to dispatch to and the boot preflight dies.
* **Reactor-Core (Nerves)** ingests O+V's experience stream and owns
  training. Without it the organism still works; it just stops learning.

Both used to be started by hand, so "run ``ov``" silently meant "run ``ov``
after remembering two other commands in two other shells". This module makes
the organism's boot ensure them, at ONE seam that every launcher shares:
``ouroboros_battle_test.py`` -- the entry point of the cockpit daemon AND of
every soak, so the two cannot drift.

## Contract

* Each sibling is DATA (a :class:`Sibling` row), not a code path: its health
  URL, how to start it, and whether the organism can live without it.
* A sibling that already answers is adopted -- the operator (or another
  session) owns it -- unless it runs code its checkout no longer has: then
  it is handed over (stopped and started again from the checkout), the same
  judgment a launch applies to a kernel running older code
  (``daemon_handover``). A handover never interrupts work: a sibling lent to
  training, or still serving a request when its drain window ends, is
  adopted as it is and the boot says so. Policy
  ``JARVIS_STALE_SIBLING_POLICY`` (``replace`` | ``attach``), defaulting to
  the kernel's ``JARVIS_STALE_DAEMON_POLICY``.
* How to start one is the operator's declaration in ``.env``
  (``JARVIS_JPRIME_START_CMD``, ``JARVIS_REACTOR_START_CMD``), never a path
  hardcoded here. Templates may use ``{model}``, ``{port}`` and ``{ctx}``,
  filled from the organism's own config, so the model pin has one source.
* What a launcher STARTS, it owns: the spawned process is recorded (its pid
  and start time, so a recycled pid is never taken for it) whether or not it
  came up in time, and :func:`stop_started` stops exactly those at the
  launcher's shutdown. Adopted siblings were never started here and are never
  touched. 2026-11-15: the started J-Prime was discarded with its handle,
  reported "externally owned", and outlived every shutdown (reparented to
  launchd) until the next boot's takeover ended it.
* Bounded and fail-soft: every probe and wait is time-boxed; NEVER raises.
  A required sibling that does not come up is REPORTED, and the existing
  fatal lane gate (which runs next) decides -- one owner for that verdict.

Master switch ``JARVIS_TRINITY_AUTOSTART`` (default on).
"""
from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import json
import logging
import os
import shlex
import subprocess
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

logger = logging.getLogger("Ouroboros.TrinitySiblings")

__all__ = ["Sibling", "SiblingStatus", "siblings", "ensure_siblings", "ensure_sibling", "autostart_enabled",
           "probe_timeout_s", "jprime_ready_budget_s", "sibling_runtime_state", "sibling_key_for", "unanswering",
           "declared_at", "Started", "launching", "started_here", "stop_started"]

_TRUTHY = ("1", "true", "yes", "on")


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name, default) or "").strip()


def autostart_enabled() -> bool:
    return _env("JARVIS_TRINITY_AUTOSTART", "true").lower() in _TRUTHY


def _float_env(name: str, default: float) -> float:
    try:
        return float(_env(name) or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Sibling:
    key: str
    title: str
    base_url: Callable[[], str]
    probe_path: str
    start_env: str
    required: Callable[[], bool]
    ready_budget_s: Callable[[], float]
    #: The Trinity repository it runs from (trinity_repos name).
    repo: str = ""
    #: Where it reports its code identity in JSON ("code"), if it does.
    identity_path: str = ""
    #: Where it reports in-flight work (a "resident" list of {"inflight": n}).
    work_path: str = ""


@dataclass(frozen=True)
class SiblingStatus:
    key: str
    title: str
    url: str
    state: str        # serving | started | lent | unanswering | failed | not_configured | skipped
    detail: str = ""
    #: This process started it (and owns stopping it): its pid, else None.
    pid: Optional[int] = None


@dataclass(frozen=True)
class Started:
    """A sibling process THIS process started: what :func:`stop_started` may stop."""
    key: str
    pid: int
    #: The OS's creation time of that pid (process_identity.process_started_at):
    #: a pid reused by another process after it exited is not it.
    started_at: Optional[float]


_STARTED: Dict[str, Started] = {}
_STARTED_GUARD = threading.Lock()


def _own(key: str, proc: object) -> Optional[int]:
    """Record *proc* (what ``spawn`` returned) as started here. Its pid, or
    None when the spawn gave no process (a test double)."""
    pid = getattr(proc, "pid", None)
    if not isinstance(pid, int) or pid <= 0:
        return None
    from backend.core.process_identity import process_started_at
    with _STARTED_GUARD:
        _STARTED[key] = Started(key, pid, process_started_at(pid))
    return pid


def started_here(key: Optional[str] = None) -> List[Started]:
    """The siblings this process started and has not stopped (one key, or all)."""
    with _STARTED_GUARD:
        return [st for k, st in _STARTED.items() if key is None or k == key]


#: A bring-up in flight: base URL -> (key, when its ready budget ends, the
#: clock that budget is on). Set from the moment this process decides to
#: start a sibling until it answers or its budget is spent.
_LAUNCHING: Dict[str, Tuple[str, float, Callable[[], float]]] = {}


def _endpoint(url: str) -> Tuple[str, Optional[int]]:
    parsed = urlparse(url if "://" in url else f"http://{url}")
    host = (parsed.hostname or "").lower()
    return ("127.0.0.1" if host in ("localhost", "::1") else host), parsed.port


def launching(url: str) -> str:
    """Why the sibling serving *url* is starting under this process now ('' when
    none is): this process is bringing it up and its ready budget is not
    spent. Evidence for a health authority that would otherwise read a
    service not answering YET as one that is down (2026-11-18 12:45: J-Prime
    was declared terminal in the second it was started). NEVER raises."""
    try:
        want = _endpoint(url)
        with _STARTED_GUARD:
            flights = list(_LAUNCHING.items())
        for base, (key, ready_by, clock) in flights:
            if _endpoint(base) == want and clock() < ready_by:
                return f"{key} is being started by this process (ready budget {ready_by - clock():.0f}s left)"
        # ...or by another launcher (its lease: backend/core/sibling_lease).
        from backend.core import sibling_lease
        for sib in siblings():
            lease = sibling_lease.read(sib.key)
            if lease is not None and _endpoint(lease.url) == want and sibling_lease.in_flight(lease):
                return (f"{sib.key} is being started by PID {lease.owner_pid} "
                        f"(ready budget {lease.ready_by - time.time():.0f}s left)")
    except Exception:  # noqa: BLE001 -- no evidence of a launch
        logger.debug("[TrinitySiblings] launching(%s) unreadable", url, exc_info=True)
    return ""


def stop_started(key: Optional[str] = None, *, grace_s: Optional[float] = None) -> Dict[str, str]:
    """Stop what this process started (one key, or all): key -> outcome
    ("stopped" | "gone" | "not ours any more" | "could not be stopped").
    Only a recorded process that is still the same process (pid AND start
    time) is signalled, its whole tree (``process_identity.kill_process_tree``,
    within ``daemon_handover.kill_grace_s`` unless *grace_s*). Blocking: call
    it off the event loop. NEVER raises."""
    outcomes: Dict[str, str] = {}
    for st in started_here(key):
        try:
            from backend.core.process_identity import is_same_process, kill_process_tree, pid_alive
            if not pid_alive(st.pid):
                outcome = "gone"
            elif is_same_process(st.pid, st.started_at) is False:
                outcome = "not ours any more"
            else:
                if grace_s is None:
                    from backend.core.daemon_handover import kill_grace_s
                    grace = kill_grace_s()
                else:
                    grace = grace_s
                outcome = "stopped" if kill_process_tree(st.pid, grace) else "could not be stopped"
        except Exception as exc:  # noqa: BLE001
            outcome = f"could not be stopped: {type(exc).__name__}: {exc}"
        if not outcome.startswith("could not"):         # kept only while it may still be stopped
            with _STARTED_GUARD:
                if _STARTED.get(st.key) == st:
                    del _STARTED[st.key]
        outcomes[st.key] = outcome
        logger.info("[TrinitySiblings] %s (PID %s, started by this process): %s", st.key, st.pid, outcome)
    return outcomes


def probe_timeout_s() -> float:
    """How long one readiness probe of a sibling may take."""
    return _float_env("JARVIS_TRINITY_PROBE_TIMEOUT_S", 2.0)


def jprime_ready_budget_s() -> float:
    """How long a boot waits for the Mind to become able to serve."""
    return _float_env("JARVIS_JPRIME_START_BUDGET_S", 120.0)


def _jprime_url() -> str:
    # The same precedence as candidate_generator.local_lane_endpoint (the
    # failover-wired JARVIS_PRIME_URL first, else the local lane's base URL),
    # read from env directly so this boot step does not import the generator.
    return _env("JARVIS_PRIME_URL") or _env("JARVIS_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")


def _local_lane_on() -> bool:
    return _env("JARVIS_LOCAL_PRIME_ENABLED").lower() in _TRUTHY


def siblings() -> List[Sibling]:
    return [
        Sibling(
            key="jprime", title="J-Prime (Mind)", base_url=_jprime_url,
            # /api/version answers on J-Prime and on any Ollama-compatible
            # engine, and is cheap (no model load, no store scan).
            probe_path="/api/version", start_env="JARVIS_JPRIME_START_CMD",
            required=_local_lane_on,
            ready_budget_s=jprime_ready_budget_s,
            repo="prime", identity_path="/api/version", work_path="/health",
        ),
        Sibling(
            key="reactor", title="Reactor-Core (Nerves)",
            base_url=lambda: _env("REACTOR_CORE_API_URL", "http://127.0.0.1:8090"),
            probe_path="/health", start_env="JARVIS_REACTOR_START_CMD",
            required=lambda: False,
            ready_budget_s=lambda: _float_env("JARVIS_REACTOR_START_BUDGET_S", 120.0),
            # Its code identity (reactor_core.utils.code_identity): judged by
            # the sources it LOADED, also across a host boundary, instead of
            # the checkout's tracked files.
            repo="reactor", identity_path="/identity",
        ),
    ]


def _answers(url: str, timeout: float) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return 200 <= getattr(r, "status", 200) < 300
    except Exception:  # noqa: BLE001 -- unreachable/refused/timeout all mean "no"
        return False


def serving_siblings(probe: Callable[[str, float], bool] = _answers) -> List[str]:
    """Base URLs of the siblings answering their readiness probe right now.

    A serving sibling is adopted by ``ensure_sibling``, so boot-time orphan
    cleanup must leave it (and the engines under it) alone: killing it throws
    away a loaded model only for the same boot to start it again.
    """
    timeout = probe_timeout_s()
    urls: List[str] = []
    for sib in siblings():
        base = (sib.base_url() or "").rstrip("/")
        if base and probe(base + sib.probe_path, timeout):
            urls.append(base)
    return urls


def sibling_runtime_state(key: str, *, probe: Callable[[str, float], bool] = _answers,
                          lent: Optional[Callable[[Sibling, str], str]] = None) -> str:
    """What an adopted sibling is doing RIGHT NOW, judged by the same declared
    probe that adopted it -- so the boot's verdict and the runtime monitor's
    can never disagree about one process. Starts and stops nothing.

    ``"serving"`` -- it answers its readiness probe (busy or idle; a model
    loading on demand is still a serving engine). ``"lent"`` -- it answers but
    is lent out (training holds the GPU): up, not ours to restart.
    ``"unanswering"`` -- it does not answer, but it is the running start that
    has served (:func:`unanswering`): busy or swapping, waited for, never
    restarted. ``"down"`` -- it does not answer, and nothing shows it running.
    ``"unknown"`` -- no such sibling is declared, so the caller keeps its own
    judgement. NEVER raises.
    """
    try:
        for sib in siblings():
            if sib.key != key:
                continue
            base = (sib.base_url() or "").rstrip("/")
            if not base:
                return "unknown"
            if not probe(base + sib.probe_path, probe_timeout_s()):
                return "unanswering" if unanswering(sib.key) else "down"
            return "lent" if (lent or _lent_detail)(sib, base) else "serving"
    except Exception as exc:  # noqa: BLE001 -- a health probe never takes anything down
        logger.debug("[TrinitySiblings] %s runtime state unavailable: %s", key, exc)
    return "unknown"


#: The kernel's names for each declared sibling: its process component
#: ("jarvis-prime") and its contract target ("jarvis_prime") are one thing.
_COMPONENT_NAMES = {"jprime": "jarvis_prime", "reactor": "reactor_core"}


def sibling_key_for(component: str) -> str:
    """The declaration key for a kernel component name, either spelling
    (``jarvis-prime`` / ``jarvis_prime`` -> ``jprime``); "" when none."""
    name = str(component or "").strip().lower().replace("-", "_")
    return next((key for key, comp in _COMPONENT_NAMES.items() if comp == name), "")


_LOOPBACK = {"localhost", "127.0.0.1", "::1", "[::1]"}


def _where(url: str) -> tuple:
    from urllib.parse import urlsplit

    parts = urlsplit(str(url or "").strip())
    host = (parts.hostname or "").lower()
    default = 443 if parts.scheme == "https" else 80
    return ("loopback" if host in _LOOPBACK else host, parts.port or default)


def declared_at(key: str, endpoint: str) -> bool:
    """Is *endpoint* the declared sibling *key*'s own address? (Loopback
    spellings are one host.) Only then can the declaration answer for it."""
    try:
        for sib in siblings():
            if sib.key == key:
                base = sib.base_url() or ""
                return bool(base) and _where(base) == _where(endpoint)
    except Exception:  # noqa: BLE001
        pass
    return False


def _get_json(url: str, timeout: float) -> Optional[dict]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            body = json.loads(r.read().decode("utf-8", "replace"))
            return body if isinstance(body, dict) else None
    except Exception:  # noqa: BLE001 -- unreachable/refused/not JSON: no answer
        return None


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0", "::"}


def reserved_ports() -> Set[int]:
    """Ports on this host that belong to a configured sibling, serving or not.

    The port is the sibling's by configuration, so no other component of the
    Body may choose it (the backend's fallback ports once listed J-Prime's
    8000, and the boot then judged the serving Mind a stuck process).
    """
    ports: Set[int] = set()
    for sib in siblings():
        parsed = urlparse(sib.base_url() or "")
        if parsed.port and (parsed.hostname or "") in _LOOPBACK_HOSTS:
            ports.add(parsed.port)
    return ports


def serving_sibling_pids(probe: Callable[[str, float], bool] = _answers) -> Set[int]:
    """PIDs every cleanup must spare: each serving sibling's process and its
    descendants (J-Prime's llama-server engines).

    Boot has two process sweeps (takeover orphans, heuristic zombies); both
    pattern-match ``jarvis.*prime`` and both killed a serving J-Prime with its
    loaded model. One answer, consulted by both. The sibling is found by what
    it says of itself (its code identity: pid + checkout), confirmed on this
    host, else by its port's listener. A sibling that answers but cannot be
    tied to a process FAILS CLOSED: every process running from its checkout
    is spared, never none (on the Mac the listener table was refused, the set
    came back empty, and the takeover ended a serving J-Prime)."""
    import psutil

    from backend.core.process_identity import listener_pids

    timeout = probe_timeout_s()
    pids: Set[int] = set()
    for sib in siblings():
        base = (sib.base_url() or "").rstrip("/")
        if not base or not probe(base + sib.probe_path, timeout):
            continue
        if (urlparse(base).hostname or "") not in _LOOPBACK_HOSTS:
            continue                     # served from another host: nothing here is it
        found = _serving_pids_of(sib, base, listener_pids)
        if not found:
            found = _checkout_pids(sib)
            logger.warning("[TrinitySiblings] %s answers at %s but no process could be tied to it: "
                           "sparing every process run from its checkout (%d)", sib.title, base, len(found))
        pids |= found
    for pid in list(pids):
        try:
            pids.update(child.pid for child in psutil.Process(pid).children(recursive=True))
        except psutil.Error:
            pass
    return pids


def _serving_pids_of(sib: "Sibling", base: str, listener_pids) -> Set[int]:
    """The answering sibling's own process: the PID its code identity reports
    when that process demonstrably runs from the reported checkout on this
    host and listens on the sibling's port; else its port's listeners."""
    from backend.core.process_identity import listens_on

    port = urlparse(base).port
    if port is None or (urlparse(base).hostname or "") not in _LOOPBACK_HOSTS:
        return set()                     # served from another host: nothing here is it
    if sib.identity_path:
        code = (_get_json(base + sib.identity_path, probe_timeout_s()) or {}).get("code")
        if isinstance(code, dict) and code.get("pid") and code.get("root"):
            pid = int(code["pid"])
            if _runs_from(pid, Path(code["root"])) and listens_on(pid, {port}):
                return {pid}
    return listener_pids({port})


def runs_from_sibling_checkout(pid: int) -> bool:
    """Does *pid* run from a declared sibling's checkout (cwd or a path on
    its command line)? Cheap, local; NEVER raises."""
    from backend.core.trinity_repos import repo_path

    try:
        roots = [repo_path(sib.repo) for sib in siblings() if sib.repo]
    except Exception:  # noqa: BLE001
        return False
    return any(root is not None and _runs_from(pid, root) for root in roots)


def _checkout_pids(sib: "Sibling") -> Set[int]:
    """Every process this user runs from *sib*'s checkout (the fail-closed
    answer when the serving process itself cannot be named)."""
    import psutil

    from backend.core.trinity_repos import repo_path

    root = repo_path(sib.repo) if sib.repo else None
    if root is None:
        return set()
    out: Set[int] = set()
    for proc in psutil.process_iter():
        if _runs_from(proc.pid, root):
            out.add(proc.pid)
    return out


def serving_siblings_resident_bytes(probe: Callable[[str, float], bool] = _answers) -> int:
    """Memory held on this host by the serving siblings' process trees --
    J-Prime with its pinned model above all. Trinity commits it on purpose,
    so memory-pressure policy treats it as planned (PressurePolicy.for_host)
    rather than as load to relieve. 0 when no sibling serves from this host."""
    import psutil

    total = 0
    for pid in serving_sibling_pids(probe):
        try:
            total += psutil.Process(pid).memory_info().rss
        except psutil.Error:
            continue
    return total


_planned_lock = threading.Lock()
_planned: tuple = (float("-inf"), 0.0)


def planned_resident_gb() -> float:
    """:func:`serving_siblings_resident_bytes` in GB, re-measured at most every
    ``JARVIS_MEMORY_PLANNED_TTL_S`` (it changes when a model loads) -- one
    reading shared by every memory-pressure consumer. NEVER raises.

    A ZERO reading is held only ``JARVIS_MEMORY_PLANNED_ZERO_TTL_S``: at boot
    it is usually "J-Prime not serving yet", and held for the full TTL it made
    every consumer judge a host with a freshly loaded 17 GB model as an idle
    64 GB server for a minute (2026-10-15: quantizer optimal -> elevated at
    08:56:02, cleanup "MODERATE relief" at 66.7%)."""
    global _planned
    with _planned_lock:
        taken, gb = _planned
        ttl = (_float_env("JARVIS_MEMORY_PLANNED_TTL_S", 60.0) if gb > 0.0
               else _float_env("JARVIS_MEMORY_PLANNED_ZERO_TTL_S", 10.0))
        if time.monotonic() - taken < ttl:
            return gb
        try:
            gb = serving_siblings_resident_bytes() / (1024 ** 3)
        except Exception as exc:  # noqa: BLE001 -- unknown: nothing counted as planned
            logger.debug("[TrinitySiblings] planned residency unavailable: %s", exc)
            gb = 0.0
        _planned = (time.monotonic(), gb)
        return gb


def _template_values(base_url: str) -> Dict[str, str]:
    port = urlparse(base_url).port
    return {
        "model": _env("JARVIS_LOCAL_MODEL_NAME"),
        "port": str(port or ""),
        "ctx": _env("JARVIS_LOCAL_NUM_CTX") or _env("JARVIS_NUM_CTX_CEILING") or "32768",
        # The vision model J-Prime must keep room for beside {model}
        # (its --coresident declaration); the same name the vision client asks for.
        "vision_model": _env("JARVIS_VISION_MODEL_NAME"),
    }


def _launch_log() -> Path:
    root = Path(_env("JARVIS_TRINITY_LOG_DIR") or (_state_dirs().data_dir / "logs"))
    root.mkdir(parents=True, exist_ok=True)
    return root / "trinity-siblings.log"


def _spawn(cmd: str, values: Dict[str, str]) -> subprocess.Popen:
    """Start a sibling in its own session, tethered to this process
    (``backend.core.tethered_run``): :func:`stop_started` stops it at a
    shutdown, and an exit with no teardown (2026-11-18 12:52: the kernel's
    log stops mid-run and J-Prime ran on) ends it too. Its pid is the
    tether's, whose process tree is the sibling."""
    from backend.core.owned_process import bound_to
    from backend.core.tethered_run import command as tethered

    argv = [part.format(**values) for part in shlex.split(cmd)]
    log = open(_launch_log(), "ab")  # noqa: SIM115 -- handed to the child
    try:
        return subprocess.Popen(tethered(argv), stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True, env=bound_to())
    finally:
        log.close()


def _lent_detail(sib: Sibling, base: str) -> str:
    """Why an answering J-Prime will not serve this organism, else ""."""
    if sib.key != "jprime":
        return ""
    try:
        from backend.core.ouroboros.governance.lane_admission import _who, read_admission
        adm = read_admission(base)
        return _who(adm) if adm.admitting is False else ""
    except Exception:  # noqa: BLE001 -- a status line never takes the boot down
        return ""


# -- a sibling running older code is handed over ----------------------------------
def stale_sibling_policy() -> str:
    policy = _env("JARVIS_STALE_SIBLING_POLICY").lower()
    if policy in ("replace", "attach"):
        return policy
    from backend.core.daemon_handover import stale_policy
    return stale_policy()


def _drain_s() -> float:
    """How long a handover waits for a sibling's in-flight work to finish."""
    return max(0.0, _float_env("JARVIS_SIBLING_HANDOVER_DRAIN_S", 30.0))


def _runs_from(pid: int, root: Path) -> bool:
    """Does process *pid* run from checkout *root* (its working directory, or
    a path on its command line)? A listener that cannot be tied to the
    sibling's checkout -- a port relay, another program -- is never judged."""
    import psutil

    try:
        proc = psutil.Process(pid)
        candidates = [proc.cwd()] + [a for a in proc.cmdline() if os.sep in a or "/" in a]
    except (psutil.Error, OSError):
        return False
    for raw in candidates:
        try:
            Path(raw).resolve().relative_to(root.resolve())
            return True
        except (ValueError, OSError):
            continue
    return False


def sibling_staleness(sib: Sibling, base: str):
    """The answering sibling's :class:`~backend.core.daemon_handover.Staleness`,
    or None when it runs its checkout's code or cannot be judged."""
    from backend.core.daemon_handover import judge_staleness
    from backend.core.trinity_repos import repo_path

    reported = None
    if sib.identity_path:
        reported = (_get_json(base + sib.identity_path, probe_timeout_s()) or {}).get("code")
    if isinstance(reported, dict) and reported.get("pid") and reported.get("root"):
        # Judged only from the sibling's own host: across a WSL/Windows
        # loopback its PID and checkout path name nothing on this side.
        pid, root = int(reported["pid"]), Path(reported["root"])
        if not _runs_from(pid, root):
            return None
        return judge_staleness(pid, reported, root, what=sib.title)
    # From before the code-identity protocol: the process listening on its
    # port, judged against its checkout's tracked sources -- only when that
    # process demonstrably runs from the checkout.
    root = repo_path(sib.repo) if sib.repo else None
    port = urlparse(base).port
    if root is None or port is None:
        return None
    from backend.core.process_identity import listener_pids

    pids = [pid for pid in listener_pids({port}) if _runs_from(pid, root)]
    if len(pids) != 1:
        return None
    return judge_staleness(pids[0], {}, root, what=sib.title)


def _in_flight(sib: Sibling, base: str) -> Optional[int]:
    """Requests the sibling is serving right now; None when it cannot say."""
    if not sib.work_path:
        return 0
    report = _get_json(base + sib.work_path, probe_timeout_s())
    if report is None:
        return None
    return sum(int(r.get("inflight") or 0)
               for r in report.get("resident") or [] if isinstance(r, dict))


def _hand_over(sib: Sibling, base: str, stale, *, say: Callable[[str], None],
               probe: Callable[[str, float], bool], sleep: Callable[[float], None],
               clock: Callable[[], float]) -> str:
    """Stop the stale sibling once it is idle: "" when it is gone, else why
    it was kept."""
    from backend.core.daemon_handover import kill_grace_s
    from backend.core.process_identity import kill_process_tree

    deadline = clock() + _drain_s()
    busy = _in_flight(sib, base)
    while busy and clock() < deadline:
        sleep(1.0)
        busy = _in_flight(sib, base)
    if busy is None:
        return "it did not report its in-flight work"
    if busy:
        return f"it was still serving {busy} request(s) after {_drain_s():.0f}s"
    say(f"  {sib.title}: {stale.describe()} -- restarting it")
    grace = kill_grace_s()
    if not kill_process_tree(stale.pid, grace):
        return f"PID {stale.pid} could not be stopped"
    url = base + sib.probe_path
    deadline = clock() + grace
    while probe(url, probe_timeout_s()) and clock() < deadline:
        sleep(0.25)
    if probe(url, probe_timeout_s()):
        return f"{base} still answers after PID {stale.pid} stopped"
    return ""


def _replace_if_stale(sib: Sibling, base: str, *, say: Callable[[str], None],
                      probe: Callable[[str, float], bool], sleep: Callable[[float], None],
                      clock: Callable[[], float]) -> bool:
    """True when the answering sibling ran older code and is now stopped, so
    the caller starts it again from its checkout."""
    if stale_sibling_policy() != "replace" or not _env(sib.start_env):
        return False                 # nothing here could start it again
    try:
        stale = sibling_staleness(sib, base)
    except Exception as exc:  # noqa: BLE001 -- a judgment that fails adopts
        logger.debug("[TrinitySiblings] %s staleness unavailable: %s", sib.key, exc)
        return False
    if stale is None:
        return False
    kept = _hand_over(sib, base, stale, say=say, probe=probe, sleep=sleep, clock=clock)
    if kept:
        say(f"  {sib.title}: {stale.describe()}; kept running because {kept}")
        return False
    return True


def _running_unanswered(lease: object) -> str:
    """What is said of a lease whose start has served and still runs ('' when
    it has not served, or no longer runs)."""
    from backend.core import sibling_lease
    if not sibling_lease.running_after_serving(lease):        # type: ignore[arg-type]
        return ""
    return f"{lease.said()} has served at {lease.url} but does not answer now"  # type: ignore[attr-defined]


def unanswering(key: str) -> str:
    """What is said of *key*'s sibling when it is the running start that has
    served, whether or not it answers now ('' otherwise). Such a sibling is
    busy or swapping, not gone: it is never ended or started over for that
    (:func:`_start_held`), and the kernel waits for it to answer again instead
    of spending restarts on it. Reads its lease; starts and stops nothing.
    NEVER raises."""
    try:
        from backend.core import sibling_lease
        return _running_unanswered(sibling_lease.read(key))
    except Exception as exc:  # noqa: BLE001 -- unreadable: not shown to be running
        logger.debug("[TrinitySiblings] %s lease unavailable: %s", key, exc)
        return ""


def _lease_said(key: str) -> str:
    from backend.core import sibling_lease
    lease = sibling_lease.read(key)
    return lease.said() if lease is not None else "no lease written"


def _tree(pid: int) -> Set[int]:
    """*pid* and its descendants (the tether and the sibling it runs)."""
    import psutil
    try:
        root = psutil.Process(pid)
        return {pid} | {c.pid for c in root.children(recursive=True)}
    except psutil.Error:
        return set()


def _holders(base: str) -> List[str]:
    """Who listens on *base*'s port on this host -- named -- when it is a
    loopback address (another host's listeners cannot be seen from here)."""
    host, port = _where(base)
    if host != "loopback" or not port:
        return []
    from backend.core.owned_process import listeners
    return [h.said() for h in listeners([port])]


def _serving_pids(base: str) -> Set[int]:
    """The processes listening on *base*'s port on this host (loopback only)."""
    host, port = _where(base)
    if host != "loopback" or not port:
        return set()
    from backend.core.process_identity import listener_pids
    return listener_pids([port])


def _start_held(sib: Sibling, base: str, url: str, cmd: str, *, say: Callable[[str], None],
                probe: Callable[[str, float], bool], spawn: Callable[[str, Dict[str, str]], object],
                sleep: Callable[[float], None], clock: Callable[[], float],
                lent: Callable[[Sibling, str], str]) -> SiblingStatus:
    """The start of *sib*, holding its cross-process mutex (``sibling_lease``)."""
    from backend.core import sibling_lease
    from backend.core.process_identity import kill_process_tree

    probe_timeout = probe_timeout_s()
    if probe(url, probe_timeout):              # another launcher brought it up while this one waited
        say(f"  {sib.title}: serving at {base}")
        return SiblingStatus(sib.key, sib.title, base, "serving")
    lease = sibling_lease.read(sib.key)
    running = _running_unanswered(lease)
    if running:
        # It has served: a running sibling that is not answering now
        # (busy, swapping) is never ended for that, nor joined by another.
        detail = f"{running}; not started again"
        say(f"  {sib.title}: {detail}")
        return SiblingStatus(sib.key, sib.title, base, "unanswering", detail)
    if lease is not None and sibling_lease.is_live(lease):
        if sibling_lease.in_flight(lease):
            # Its starter is gone (this process holds the mutex): it is still
            # within its ready budget, so it is waited for, not doubled.
            say(f"  {sib.title}: {lease.said()} is starting -- waiting for it")
            budget_end = clock() + max(lease.ready_by - time.time(), 0.0)
            while clock() < budget_end and not probe(url, probe_timeout):
                sleep(1.0)
            if probe(url, probe_timeout):
                sibling_lease.mark_served(lease)
                say(f"  {sib.title}: serving at {base}")
                return SiblingStatus(sib.key, sib.title, base, "serving")
        # A start that never served, past its budget: nobody will end it.
        ended = kill_process_tree(lease.pid, _kill_grace())
        say(f"  {sib.title}: {lease.said()} never served -- {'ended it' if ended else 'could not end it'}")
        if not ended:
            return SiblingStatus(sib.key, sib.title, base, "failed",
                                 f"{lease.said()} never served and could not be ended")
    if lease is not None:
        sibling_lease.clear(sib.key, lease.nonce)
    holders = _holders(base)
    if holders:
        # Something else holds the port: a start could not serve there (and a
        # Mind that moved to another port is one nothing reaches).
        detail = f"its port is held by {'; '.join(holders)}, which does not serve {sib.probe_path}; not started"
        say(f"  {sib.title}: {detail}")
        return SiblingStatus(sib.key, sib.title, base, "failed", detail)

    say(f"  {sib.title}: not serving at {base} -- starting it")
    budget = sib.ready_budget_s()
    deadline = clock() + budget
    with _STARTED_GUARD:
        _LAUNCHING[base] = (sib.key, deadline, clock)
    lease = None
    try:
        # Owned from the spawn on, and leased: one that misses its ready budget is ended.
        proc = spawn(cmd, _template_values(base))
        pid = _own(sib.key, proc)
        if pid is not None:
            lease = sibling_lease.new_lease(sib.key, pid=pid, url=base, port=_where(base)[1],
                                            ready_budget_s=budget)
            if lease is not None:
                sibling_lease.write(lease)
        exited = getattr(proc, "poll", lambda: None)
        while clock() < deadline:
            if probe(url, probe_timeout) or exited() is not None:
                break
            sleep(1.0)
    finally:
        with _STARTED_GUARD:
            _LAUNCHING.pop(base, None)
    if probe(url, probe_timeout):
        if pid is not None:
            serving = _serving_pids(base)
            if serving and not (serving & _tree(pid)):
                # Something else came up on the port; this start is not it.
                stop_started(sib.key)
                if lease is not None:
                    sibling_lease.clear(sib.key, lease.nonce)
                detail = f"{base} is served by PID {sorted(serving)}, not the start PID {pid} (ended)"
                say(f"  {sib.title}: {detail}")
                return SiblingStatus(sib.key, sib.title, base, "serving", detail)
        if lease is not None:
            sibling_lease.mark_served(lease)
        say(f"  {sib.title}: started, serving at {base}")
        return SiblingStatus(sib.key, sib.title, base, "started", pid=pid)
    code = getattr(proc, "poll", lambda: None)()
    why = (f"exited ({code}) before it answered" if code is not None
           else f"did not answer at {url} within {budget:.0f}s")
    ended = stop_started(sib.key).get(sib.key, "") if pid is not None else ""
    if lease is not None:
        sibling_lease.clear(sib.key, lease.nonce)
    detail = f"{why}; {('it was ' + ended) if ended else 'nothing left running'}; see {_launch_log()}"
    say(f"  {sib.title}: {detail}")
    return SiblingStatus(sib.key, sib.title, base, "failed", detail, pid=pid)


def _kill_grace() -> float:
    from backend.core.daemon_handover import kill_grace_s
    return kill_grace_s()



#: One bring-up per sibling at a time: the early pre-warm and the Trinity
#: layer both ensure J-Prime, and the second must find the replacement the
#: first started -- not judge it, or stop it, mid-start.
_BRING_UP_LOCKS: Dict[str, threading.Lock] = {}
_BRING_UP_LOCKS_GUARD = threading.Lock()


def _bring_up_lock(key: str) -> threading.Lock:
    with _BRING_UP_LOCKS_GUARD:
        return _BRING_UP_LOCKS.setdefault(key, threading.Lock())


def ensure_siblings(*, say: Callable[[str], None] = print,
                    probe: Callable[[str, float], bool] = _answers,
                    spawn: Callable[[str, Dict[str, str]], object] = _spawn,
                    sleep: Callable[[float], None] = time.sleep,
                    clock: Callable[[], float] = time.monotonic,
                    lent: Callable[[Sibling, str], str] = _lent_detail) -> List[SiblingStatus]:
    """Bring up every configured sibling that is not already serving. NEVER raises."""
    if not autostart_enabled():
        return []
    return [
        _ensure_one(sib, say=say, probe=probe, spawn=spawn, sleep=sleep, clock=clock, lent=lent)
        for sib in siblings()
    ]


def ensure_sibling(key: str, *, say: Callable[[str], None] = print,
                   probe: Callable[[str, float], bool] = _answers,
                   spawn: Callable[[str, Dict[str, str]], object] = _spawn,
                   sleep: Callable[[float], None] = time.sleep,
                   clock: Callable[[], float] = time.monotonic,
                   lent: Callable[[Sibling, str], str] = _lent_detail) -> SiblingStatus:
    """Bring up ONE sibling by key ("jprime" | "reactor"). NEVER raises.

    The same contract as :func:`ensure_siblings`, for a caller that owns one
    sibling's lifecycle (the unified supervisor's Trinity layer), so both
    launchers honour one declaration of how a sibling starts.
    """
    for sib in siblings():
        if sib.key == key:
            if not autostart_enabled():
                return SiblingStatus(sib.key, sib.title, "", "skipped", "JARVIS_TRINITY_AUTOSTART off")
            return _ensure_one(sib, say=say, probe=probe, spawn=spawn, sleep=sleep,
                               clock=clock, lent=lent)
    return SiblingStatus(key, key, "", "not_configured", f"unknown sibling {key!r}")


def _ensure_one(sib: Sibling, *, say: Callable[[str], None],
                probe: Callable[[str, float], bool],
                spawn: Callable[[str, Dict[str, str]], object],
                sleep: Callable[[float], None],
                clock: Callable[[], float],
                lent: Callable[[Sibling, str], str]) -> SiblingStatus:
    with _bring_up_lock(sib.key):
        return _ensure_one_locked(sib, say=say, probe=probe, spawn=spawn, sleep=sleep,
                                  clock=clock, lent=lent)


def _ensure_one_locked(sib: Sibling, *, say: Callable[[str], None],
                       probe: Callable[[str, float], bool],
                       spawn: Callable[[str, Dict[str, str]], object],
                       sleep: Callable[[float], None],
                       clock: Callable[[], float],
                       lent: Callable[[Sibling, str], str]) -> SiblingStatus:
    probe_timeout = probe_timeout_s()
    try:
        base = sib.base_url().rstrip("/")
        url = base + sib.probe_path
        if sib.key == "jprime" and not sib.required():
            return SiblingStatus(sib.key, sib.title, base, "skipped", "local lane off")
        if probe(url, probe_timeout):
            why = lent(sib, base)
            if why:
                # Up, but lent out: not started over (it is not down),
                # not called "serving" (it will refuse us). The lane
                # gate owns what that means for this boot.
                say(f"  {sib.title}: up at {base}, lent -- {why}")
                return SiblingStatus(sib.key, sib.title, base, "lent", why)
            if not _replace_if_stale(sib, base, say=say, probe=probe, sleep=sleep, clock=clock):
                say(f"  {sib.title}: serving at {base}")
                return SiblingStatus(sib.key, sib.title, base, "serving")
        cmd = _env(sib.start_env)
        if not cmd:
            detail = f"not serving at {base} and {sib.start_env} is unset"
            say(f"  {sib.title}: {detail}" + (" (required)" if sib.required() else ""))
            return SiblingStatus(sib.key, sib.title, base, "not_configured", detail)
        from backend.core import sibling_lease
        # One start at a time across every launcher (the kernel, the cockpit,
        # a soak): the second waits for the first, then finds it serving.
        with sibling_lease.held(sib.key, wait_s=sib.ready_budget_s()) as got:
            if not got:
                detail = (f"another launcher held its start past {sib.ready_budget_s():.0f}s "
                          f"({_lease_said(sib.key)}); not started again")
                say(f"  {sib.title}: {detail}")
                return SiblingStatus(sib.key, sib.title, base, "failed", detail)
            return _start_held(sib, base, url, cmd, say=say, probe=probe, spawn=spawn, sleep=sleep,
                               clock=clock, lent=lent)
    except Exception as exc:  # noqa: BLE001 -- bring-up must never take the boot down
        logger.warning("[TrinitySiblings] %s bring-up error: %s", sib.key, exc, exc_info=True)
        return SiblingStatus(sib.key, sib.title, "", "failed", str(exc))

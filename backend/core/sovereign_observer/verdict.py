"""verdict -- the one memory verdict every process reads (``sovereign_state.v1``).

WHY
---
Four judges each read memory their own way and disagreed: the budget broker,
the quantizer (its own pressure enum), the model lifecycle manager (38
"Critical RAM pressure" warnings with nothing loaded, 2026-12-06) and the
pool's gate. Memory Sovereign lock (2026-12-03): one truth file, written by
one writer, that each judge reads instead of reading the machine itself.

The writer is this observer (it already reads the machine at an adaptive
cadence, in its own process, so a stalled kernel cannot stall the verdict);
later the Swift governor. The contract lives here because the observer
imports nothing outside the standard library; the kernel's readers
(``backend.core.sovereign_state``) import it from here, so it exists once.
The Swift twin is ``JARVISKit/State/SovereignState.swift``; both are tested
against ``tests/fixtures/sovereign_state/v1.json``.

THE FIVE LOCKS (operator, 2026-12-12)
--------------------------------------
1. one schema, versioned, every threshold in ``memory_sovereign.state``;
2. published whole (:func:`publish`): a hidden sibling made 0600, fsync
   (F_FULLFSYNC where the system has it), rename, fsync of the folder; never
   through a symlink;
3. fail closed (:func:`judge`): a missing, unreadable, expired, other-clock,
   other-boot or older verdict is the policy's stale posture, never the last
   good tier;
4. a Schmitt trigger (:class:`TierGate`): attack at once (one rung early
   on the EWMA of the falling rate), release one rung at a time after the exit band held
   for the dwell;
5. readers are woken by the kernel and re-read only when the file moved
   (``backend.core.sovereign_state.watch``).

Times are nanoseconds of one named clock that counts through sleep
(:func:`clock`), so a lease written before the Mac slept is old when it
wakes, never fresh.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

SCHEMA_VERSION = 1
SCHEMA = f"sovereign_state.v{SCHEMA_VERSION}"


class ContractError(ValueError):
    """Bytes that are not a ``sovereign_state.v1`` file."""


_CLOCK: Dict[str, Any] = {}


def _windows_clock() -> Callable[[], int]:
    """``QueryInterruptTime`` (100 ns units, counting through sleep), in ns."""
    import ctypes
    query = ctypes.WinDLL("kernelbase").QueryInterruptTime  # pyright: ignore[reportAttributeAccessIssue]
    query.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    value = ctypes.c_uint64()

    def read() -> int:
        query(ctypes.byref(value))
        return value.value * 100
    return read


def _found_clock() -> Tuple[str, Callable[[], int]]:
    """This system's clock that counts through sleep, and how to read it:
    ``CLOCK_BOOTTIME`` (Linux), ``CLOCK_MONOTONIC`` (macOS's counts through
    sleep; Swift reads it as ``clock_gettime_nsec_np(CLOCK_MONOTONIC)``), or
    Windows's interrupt time (``QueryInterruptTime``)."""
    for name in ("CLOCK_BOOTTIME", "CLOCK_MONOTONIC"):
        if hasattr(time, name):
            ident = getattr(time, name)
            return name, lambda: time.clock_gettime_ns(ident)
    if sys.platform == "win32":
        return "QueryInterruptTime", _windows_clock()
    raise OSError("no monotonic clock that counts through sleep on this system")


def clock() -> str:
    """The name of the clock every time in a verdict is on (see :func:`_found_clock`)."""
    if not _CLOCK:
        _CLOCK["name"], _CLOCK["read"] = _found_clock()
    return _CLOCK["name"]


def now_ns() -> int:
    clock()
    return _CLOCK["read"]()


@dataclass(frozen=True)
class SovereignState:
    """The file, field for field (JSON keys are these names).
    ``pressure_velocity_mb_s`` is the EWMA of how fast headroom is being
    taken: positive while memory is being used up, negative while it frees."""
    schema_version: int
    clock: str
    generation_seq: int
    writer_pid: int
    writer_boot_session_uuid: str
    published_mono_ns: int
    lease_ttl_ns: int
    pressure_tier: str
    pressure_velocity_mb_s: float
    wired_gpu_mb: Optional[float]     # None: this OS's backend cannot measure GPU memory
    swap_used_mb: float
    available_headroom_mb: float
    reclaim_directives: List[Dict[str, Any]] = field(default_factory=list)


_KINDS = {"schema_version": int, "clock": str, "generation_seq": int, "writer_pid": int,
          "writer_boot_session_uuid": str, "published_mono_ns": int, "lease_ttl_ns": int,
          "pressure_tier": str, "pressure_velocity_mb_s": (int, float), "wired_gpu_mb": (int, float),
          "swap_used_mb": (int, float), "available_headroom_mb": (int, float), "reclaim_directives": list}
#: Fields a writer may leave null: a reading its OS does not offer.
_NULLABLE = frozenset({"wired_gpu_mb"})


#: A directive's ``action``: work not yet begun waits while it stands (``swap_watch``; the design's tier 2).
HOLD_NEW_WORK = "hold_new_work"


def held(state: Optional[SovereignState]) -> str:
    """Why *state* asks that no new work starts; "" when it does not, or there is no verdict."""
    found = [d for d in (state.reclaim_directives if state is not None else ())
             if isinstance(d, dict) and d.get("action") == HOLD_NEW_WORK]
    return str(found[0].get("why") or HOLD_NEW_WORK) if found else ""


def encode(state: SovereignState) -> str:
    return json.dumps(asdict(state), sort_keys=True, separators=(",", ":"))


def decode(text: str) -> SovereignState:
    """The state *text* holds. Raises :class:`ContractError` on anything else:
    another schema, a missing or extra field, a value of the wrong kind."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ContractError(f"not JSON: {exc}") from None
    if not isinstance(data, dict) or set(data) != {f.name for f in fields(SovereignState)}:
        raise ContractError("not the sovereign_state.v1 fields")
    for name, kind in _KINDS.items():
        value = data[name]
        if value is None and name in _NULLABLE:
            continue
        if isinstance(value, bool) or not isinstance(value, kind):
            raise ContractError(f"{name} is not a {kind}")
    if data["schema_version"] != SCHEMA_VERSION:
        raise ContractError(f"schema_version {data['schema_version']}, not {SCHEMA_VERSION}")
    return SovereignState(**data)


# -- the policy -------------------------------------------------------------------------------

@dataclass(frozen=True)
class Tier:
    """One rung: entered when headroom falls below ``enter_below_mb``, left
    (to the rung below it) only after headroom held above ``exit_above_mb``."""
    name: str
    enter_below_mb: float
    exit_above_mb: float


@dataclass(frozen=True)
class Settings:
    """``memory_sovereign.state`` in the policy. ``lease_ttl_s`` is derived:
    ``lease_missed_samples`` of the observer's longest sampling interval."""
    file_name: str
    stale_posture: str
    calm_tier: str
    tiers: Tuple[Tier, ...]           # mildest first
    headroom_terms: Tuple[str, ...]   # the backend's memory() fields that sum to headroom
    lease_missed_samples: int
    lease_ttl_s: float
    min_dwell_s: float
    ewma_alpha: float
    attack_mb_s: float
    busy_wait_s: float                # how long a read or a rename waits for another process's open file


def _positive(section: Mapping[str, Any], name: str) -> float:
    value = section.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"memory_sovereign.state.{name} is not a positive number in the policy")
    return float(value)


def _tiers(raw: Any) -> Tuple[Tier, ...]:
    """The rungs, mildest first, each with an exit band above its entry."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("memory_sovereign.state.tiers is not a non-empty list in the policy")
    out = []
    for row in raw:
        try:
            tier = Tier(str(row["name"]), float(row["enter_below_mb"]), float(row["exit_above_mb"]))
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"memory_sovereign.state.tiers: {row!r} is not a rung") from None
        if tier.exit_above_mb <= tier.enter_below_mb:
            raise ValueError(f"memory_sovereign.state.tiers: {tier.name} exits at or below its entry")
        out.append(tier)
    if [t.enter_below_mb for t in out] != sorted((t.enter_below_mb for t in out), reverse=True):
        raise ValueError("memory_sovereign.state.tiers are not mildest first")
    return tuple(out)


def _terms(section: Mapping[str, Any], platform: str) -> Tuple[str, ...]:
    """The memory fields this OS's backend reports that sum to headroom: what
    each OS can give back without swapping is named differently (macOS's page
    lists; Linux's and Windows's own "available" estimate)."""
    by_os = section.get("headroom_terms")
    if not isinstance(by_os, Mapping):
        raise ValueError("memory_sovereign.state.headroom_terms is not a mapping of OS to memory fields")
    terms = by_os.get(platform)
    if not isinstance(terms, list) or not terms or not all(isinstance(t, str) and t for t in terms):
        raise ValueError(f"memory_sovereign.state.headroom_terms.{platform} is not a list of memory fields")
    return tuple(terms)


def _names(section: Mapping[str, Any]) -> Dict[str, Any]:
    names: Dict[str, Any] = {}
    for key in ("file_name", "stale_posture", "calm_tier"):
        value = section.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError(f"memory_sovereign.state.{key} is not a non-empty string in the policy")
        names[key] = value
    return names


def parse(section: Any, sample_interval_s: float, platform: str = "") -> Settings:
    """*section* (``memory_sovereign.state``) checked for *platform* (this
    one's ``sys.platform`` by default); *sample_interval_s* is the observer's
    longest interval (``calm_interval_s``). Raises ValueError naming the key
    that is wrong."""
    if not isinstance(section, Mapping):
        raise ValueError("memory_sovereign.state is not in the policy")
    missed = section.get("lease_missed_samples")
    if isinstance(missed, bool) or not isinstance(missed, int) or missed < 1:
        raise ValueError("memory_sovereign.state.lease_missed_samples is not a whole number of at least 1")
    alpha = _positive(section, "ewma_alpha")
    if alpha > 1:
        raise ValueError("memory_sovereign.state.ewma_alpha is above 1")
    return Settings(tiers=_tiers(section.get("tiers")), lease_missed_samples=missed,
                    lease_ttl_s=missed * sample_interval_s, min_dwell_s=_positive(section, "min_dwell_s"),
                    ewma_alpha=alpha, attack_mb_s=_positive(section, "attack_mb_s"),
                    busy_wait_s=_positive(section, "busy_wait_ms") / 1000,
                    headroom_terms=_terms(section, platform or sys.platform), **_names(section))


# -- the Schmitt trigger ------------------------------------------------------------------------

class TierGate:
    """Headroom readings in, a tier out. Fast attack: a reading below a
    rung's entry takes that rung at once, and a fall faster than
    ``attack_mb_s`` (its EWMA) takes the next rung, at most one
    past the reading's own. (Without that bound each reading of one fall took
    another: in 29 captures, 334 minutes, it read CRITICAL 79 times and
    headroom was never under 1.5 GB.) Slow release: one rung down, only after
    headroom stayed above the current rung's exit band, and not falling fast,
    for ``min_dwell_s``. Pure: the caller gives the time."""

    def __init__(self, s: Settings) -> None:
        self._s = s
        self.level = 0                       # 0: calm; n: tiers[n - 1]
        self.velocity_mb_s = 0.0             # EWMA of headroom's change; negative: falling
        self._last: Optional[Tuple[float, int]] = None
        self._clear_since: Optional[int] = None

    @property
    def tier(self) -> str:
        return self._s.calm_tier if self.level == 0 else self._s.tiers[self.level - 1].name

    def observe(self, headroom_mb: float, at_ns: int) -> str:
        self._track(headroom_mb, at_ns)
        entered = sum(1 for t in self._s.tiers if headroom_mb < t.enter_below_mb)
        if -self.velocity_mb_s > self._s.attack_mb_s:
            entered = max(entered, min(self.level + 1, entered + 1, len(self._s.tiers)))
        if entered > self.level:
            self.level, self._clear_since = entered, None
        elif entered < self.level and headroom_mb > self._s.tiers[self.level - 1].exit_above_mb:
            self._release(at_ns)
        else:
            self._clear_since = None
        return self.tier

    def _track(self, headroom_mb: float, at_ns: int) -> None:
        if self._last is not None and at_ns > self._last[1]:
            rate = (headroom_mb - self._last[0]) / ((at_ns - self._last[1]) / 1e9)
            a = self._s.ewma_alpha
            self.velocity_mb_s = a * rate + (1 - a) * self.velocity_mb_s
        self._last = (headroom_mb, at_ns)

    def _release(self, at_ns: int) -> None:
        if self._clear_since is None:
            self._clear_since = at_ns
        elif at_ns - self._clear_since >= self._s.min_dwell_s * 1e9:
            self.level, self._clear_since = self.level - 1, at_ns


# -- publishing -----------------------------------------------------------------------------------

def _sync(fd: int) -> None:
    """Data on the disk itself: F_FULLFSYNC where the system has it (macOS's
    fsync only reaches the drive's cache), else fsync."""
    try:
        import fcntl
        if hasattr(fcntl, "F_FULLFSYNC"):
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            return
    except (ImportError, OSError):
        pass
    os.fsync(fd)


def _busy(exc: OSError) -> bool:
    """Another process has the file open: Windows alone refuses a rename over
    it, and refuses to open it while a rename is under way. It says "access
    denied" for both, and for a file that is truly not ours."""
    return sys.platform == "win32" and isinstance(exc, PermissionError)


def when_free(act: Callable[[], Any], wait_s: float) -> Any:
    """What *act* returns, tried again while the file is :func:`_busy`, for at
    most *wait_s*; then its error. Each pause is twice the last, up to a
    sixteenth of the wait: holders let go in milliseconds."""
    until, pause = time.monotonic() + wait_s, wait_s / 256
    while True:
        try:
            return act()
        except OSError as exc:
            if not _busy(exc) or time.monotonic() >= until:
                raise
        time.sleep(pause)
        pause = min(2 * pause, wait_s / 16)


def text_at(path: "str | os.PathLike[str]", wait_s: float) -> str:
    """The verdict file's text; OSError when it cannot be read within *wait_s*."""
    def whole() -> str:
        with open(path, encoding="utf-8") as found:
            return found.read()
    return when_free(whole, wait_s)


#: MoveFileExW flags: replace the target; return only once the move is on the disk.
_MOVEFILE_REPLACE_EXISTING, _MOVEFILE_WRITE_THROUGH = 0x1, 0x8


def _replace(temp: str, path: str) -> None:
    """Rename *temp* over *path* and make the rename itself durable: on
    POSIX, rename then fsync the folder; on Windows (a folder cannot be
    opened to fsync) one ``MoveFileExW`` that returns only once written
    through."""
    if sys.platform != "win32":
        os.replace(temp, path)
        fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return
    import ctypes
    move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW  # pyright: ignore[reportAttributeAccessIssue]
    move.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    if not move(os.fspath(temp), os.fspath(path), _MOVEFILE_REPLACE_EXISTING | _MOVEFILE_WRITE_THROUGH):
        raise ctypes.WinError(ctypes.get_last_error())  # pyright: ignore[reportAttributeAccessIssue]


def publish(state: SovereignState, path: str, busy_wait_s: float = 0.0) -> None:
    """Write *state* whole to *path* (lock 2): readers see the old verdict or
    the new one, never part of one. The same steps as
    ``durable_io.atomic_write_text``, which this standard-library process
    cannot import. Refuses a symlink at *path*. A reader that has the old
    verdict open is waited for (Windows), at most *busy_wait_s*."""
    if os.path.islink(path):
        raise PermissionError(f"{path} is a symlink; the memory verdict is not written through one")
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=folder, prefix=f".{os.path.basename(path)}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:       # mkstemp makes it 0600
            out.write(encode(state))
            out.flush()
            _sync(out.fileno())
        when_free(lambda: _replace(temp, path), busy_wait_s)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def _last_seq(path: str, boot: str, busy_wait_s: float) -> int:
    """The generation of the verdict at *path* if this boot wrote it, else 0:
    a restarted writer carries on counting instead of starting over."""
    try:
        state = decode(text_at(path, busy_wait_s))
    except (OSError, UnicodeDecodeError, ContractError):
        return 0
    return state.generation_seq if state.writer_boot_session_uuid == boot else 0


def _mb_or_none(value: Any) -> Optional[float]:
    return None if value is None else float(value)


class Publisher:
    """The writer's side: each memory reading in, one verdict published."""

    def __init__(self, s: Settings, path: str, boot: str) -> None:
        if not boot:
            raise ValueError("no boot session id: a verdict that cannot be tied to this boot is not written")
        self._s, self._path, self._boot = s, path, boot
        self._gate = TierGate(s)
        self._seq = _last_seq(path, boot, s.busy_wait_s)

    def offer(self, memory: Mapping[str, Any], at_ns: int,
              directives: Sequence[Dict[str, Any]] = ()) -> SovereignState:
        """Publish the verdict for *memory*: the observer's ``system`` reading
        (the backend's ``memory()`` and ``gpu_memory()``)."""
        headroom = round(sum(float(memory[term]) for term in self._s.headroom_terms), 1)
        tier = self._gate.observe(headroom, at_ns)
        self._seq += 1
        state = SovereignState(
            schema_version=SCHEMA_VERSION, clock=clock(), generation_seq=self._seq,
            writer_pid=os.getpid(), writer_boot_session_uuid=self._boot, published_mono_ns=now_ns(),
            lease_ttl_ns=int(self._s.lease_ttl_s * 1e9), pressure_tier=tier,
            pressure_velocity_mb_s=round(-self._gate.velocity_mb_s, 2), wired_gpu_mb=_mb_or_none(memory.get("gpu_in_use_mb")),
            swap_used_mb=float(memory["swap_used_mb"]), available_headroom_mb=headroom,
            reclaim_directives=list(directives))
        publish(state, self._path, self._s.busy_wait_s)
        return state


# -- judging, for every reader ----------------------------------------------------------------------

@dataclass(frozen=True)
class Reading:
    """What a reader may act on: the state, or ``None`` and why it is stale."""
    state: Optional[SovereignState]
    posture: str
    why: str = ""


def judge(text: Optional[str], *, now: int, boot: str, clock_name: str, stale_posture: str,
          after_ns: int = -1) -> Reading:
    """Lock 3 on bytes already read: the posture a reader takes. *after_ns*
    is the publish time of a verdict already taken: one published at or
    before it is old (a writer restarted in this boot carries on, by time)."""
    stale = lambda why: Reading(None, stale_posture, why)  # noqa: E731
    if text is None:
        return stale("no verdict file")
    try:
        state = decode(text)
    except ContractError as exc:
        return stale(f"unreadable: {exc}")
    if state.clock != clock_name:
        return stale(f"written on {state.clock}, read on {clock_name}")
    if not boot or state.writer_boot_session_uuid != boot:
        return stale("not written in this boot")
    if now - state.published_mono_ns > state.lease_ttl_ns:
        return stale("lease expired")
    if state.published_mono_ns <= after_ns:
        return stale("older than a verdict already read")
    return Reading(state, state.pressure_tier)


__all__ = ["ContractError", "HOLD_NEW_WORK", "Publisher", "Reading", "SCHEMA", "SCHEMA_VERSION", "Settings", "SovereignState",
           "Tier", "TierGate", "clock", "decode", "encode", "held", "judge", "now_ns", "parse", "publish"]

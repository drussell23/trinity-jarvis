"""What JARVIS has spent today on each paid provider, and what it may still spend.

One file for every JARVIS process on the machine (``<data>/spend/ledger.db``
in StateDirs), one worker thread per process for it (the memory store's
pattern), and every change in a ``BEGIN IMMEDIATE`` transaction -- so two
processes, or two calls in one, reserving at the same instant are put in
order by SQLite itself and cannot both pass a cap only one of them fits.

The two phases of a paid call
-----------------------------
1. :func:`reserve` before it leaves: the most it can cost
   (``paid_prices.Price.upper_bound``) is held against today's cap. If the
   day's settled spend + what is held + this would pass the cap, the call is
   refused (:class:`BudgetExhausted`, reason ``provider_budget_exhausted``)
   and nothing is sent.
2. :func:`settle` when it has answered: the hold becomes what the provider's
   usage report says it cost. :func:`release` instead when it was never sent
   (its spend is zero).

A hold nobody settles -- its process crashed, or its call never returned --
**lapses**: when its owner (``owner_pid`` + ``owner_started_at``, the test
of ``process_identity.lock_holder_alive``) is gone, or its TTL has passed. A
lapsed hold stops being held and is counted at what it reserved: whether the
provider billed a request whose client died is unknowable here, and the cap
is the promise. A late :func:`settle` still replaces that with the real cost.

Holds that outlive their process
--------------------------------
A batch is billed by the provider when it finishes, hours later, perhaps
after the process that sent it has gone. Its hold is reserved with a TTL of
the batch's own window (``reserve(ttl_s=...)``) and, once the provider has
named it, carries that name (:func:`name_hold`). A named hold lapses only
when its TTL passes -- not when its owner exits, since the work it holds for
is the provider's now -- and any process settles or releases it by that name
(:func:`hold_named`). Its day is the day it was reserved: a batch that ends
after midnight is that day's spend, and the next day's cap is untouched.

The day
-------
The policy's ``allowance.day_zone`` (an IANA zone; ``JARVIS_BUDGET_TZ`` beats it;
UTC when neither says) decides where one day ends, whatever zone the Mac is in:
travelling never resets a day twice or skips one.

Caps
----
``JARVIS_<SWITCH>_DAILY_CAP_USD`` per provider (``JARVIS_CLAUDE_DAILY_CAP_USD``,
``JARVIS_DW_DAILY_CAP_USD``; ``paid_lanes.PaidLane.daily_cap_env``), default
$5.00. Read at each reservation: a changed cap applies to the next call.
Over them all stands the operator's allowance (``spend_allowance``): one day,
one hour and one month for every provider together, checked in the same
transaction (:class:`AllowanceExhausted`).

Free answers
------------
:func:`note_local` records a call that was NOT made because something local
answered (``local_jprime``, ``local_memory``, ``local_tool``), with what the
paid call would have cost if known -- in its own table, never in a cap.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

logger = logging.getLogger("JARVIS.SpendLedger")

DEFAULT_CAP_USD = 5.0
BUDGET_TZ_ENV = "JARVIS_BUDGET_TZ"
EXHAUSTED = "provider_budget_exhausted"
LOCAL_KINDS = ("local_jprime", "local_memory", "local_tool")
#: The key of :func:`cache_use` under which every job is counted together.
ALL_JOBS = "*"

HELD, SETTLED, RELEASED, LAPSED = "held", "settled", "released", "lapsed"


def _num(name: str, default: float, least: float) -> float:
    try:
        return max(least, float(os.environ.get(name, "") or default))
    except ValueError:
        return default


def hold_ttl_s() -> float:
    """How long a hold may wait for its call (``JARVIS_SPEND_HOLD_TTL_S``): past
    it the hold lapses even if its process lives (a call that never returns)."""
    return _num("JARVIS_SPEND_HOLD_TTL_S", 900.0, 1.0)


def busy_timeout_s() -> float:
    return _num("JARVIS_SPEND_BUSY_TIMEOUT_S", 10.0, 0.1)


def ledger_path() -> Path:
    try:
        from backend.core.state_dirs import get as state_dirs
    except ModuleNotFoundError:  # imported with only backend/ on sys.path
        from core.state_dirs import get as state_dirs  # type: ignore[no-redef]
    return state_dirs().data_dir / "spend" / "ledger.db"


def _policy_zone() -> str:
    try:
        from backend.core import policy_file
        return str((policy_file.section("allowance") or {}).get("day_zone") or "")
    except Exception:  # noqa: BLE001 -- unread: UTC, and spend_allowance says what is wrong with the section
        return ""


def budget_zone() -> Any:
    """The zone budget days end in: ``JARVIS_BUDGET_TZ``, else the policy's
    ``allowance.day_zone``, else UTC. An unknown one is UTC, said once."""
    zone_name = (os.environ.get(BUDGET_TZ_ENV, "") or _policy_zone() or "UTC").strip()
    zone: Any = timezone.utc
    if zone_name.upper() != "UTC":
        try:
            from zoneinfo import ZoneInfo
            zone = ZoneInfo(zone_name)
        except Exception:  # noqa: BLE001
            _warn_once(f"[SpendLedger] {zone_name!r} ({BUDGET_TZ_ENV} or allowance.day_zone) is not a time zone: "
                       "days end at UTC midnight")
    return zone


def budget_day(at: Optional[float] = None) -> str:
    """The budget day *at* (default now) falls in, in :func:`budget_zone`."""
    return datetime.fromtimestamp(time.time() if at is None else at, budget_zone()).strftime("%Y-%m-%d")


def next_day_at(now: float) -> float:
    """When the budget day after *now*'s begins, on :func:`budget_zone`'s clock."""
    today = datetime.fromtimestamp(now, budget_zone())
    return (today.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp()


def next_month_at(now: float) -> float:
    """When the month after *now*'s begins, on the same clock."""
    first = datetime.fromtimestamp(now, budget_zone()).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return (first + timedelta(days=32)).replace(day=1).timestamp()


def pool_spent(db: sqlite3.Connection, jobs: Any, day: str) -> float:
    """What *jobs* (a pool's claims) have spent and hold on *day*, over every provider."""
    mine, params = _Ledger._of_jobs(jobs)
    return float(db.execute(
        "SELECT COALESCE(SUM(CASE WHEN state = ? THEN reserved_usd WHEN state IN (?, ?) THEN actual_usd END), 0) "
        f"FROM holds WHERE day = ? AND {mine}", (HELD, SETTLED, LAPSED, day, *params)).fetchone()[0])


_warned: set = set()


def _warn_once(text: str) -> None:
    if text not in _warned:
        _warned.add(text)
        logger.warning(text)


def daily_cap_usd(provider: str) -> float:
    """*provider*'s cap for today: its ``JARVIS_<PROVIDER>_DAILY_CAP_USD``,
    else the policy's ``spend_pools`` provider cap, else
    :data:`DEFAULT_CAP_USD`. A value that is not a number is ignored -- the
    cap is then what applies without it (the policy's, not the constant)."""
    from backend.core.ouroboros.governance.paid_lanes import lane_for
    from backend.core import spend_pools

    lane = lane_for(provider)
    if lane is None:
        return 0.0
    cap = _env_cap_usd(lane.daily_cap_env)
    if cap is None:
        cap = spend_pools.policy_provider_cap_usd(lane.name)
    return cap if cap is not None else DEFAULT_CAP_USD


def _env_cap_usd(name: str) -> Optional[float]:
    """The cap the environment sets under *name* (never below 0); None when
    it sets none, or sets something that is not a number (said once)."""
    raw = (os.environ.get(name, "") or "").strip()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        _warn_once(f"[SpendLedger] {name}={raw!r} is not a number: ignored, the policy's cap applies")
        return None


#: The ledger file's schema, as ``PRAGMA user_version``. Another process that
#: writes this file (J-Prime, Step 0b-2c) checks it and refuses on a mismatch.
#: 4: ``hold_frames`` -- each frame of a task a hold counts against.
#: 6: ``grants`` -- the owner's yes to one job.
#: 7: ``asks`` -- the question that yes answers.
SCHEMA_VERSION = 7
TASK_EXHAUSTED = "task_budget_exhausted"


class BudgetExhausted(RuntimeError):
    """The call would pass its provider's cap for today. Nothing was sent."""

    reason = EXHAUSTED

    def __init__(self, provider: str, spent: float, held: float, wanted: float, cap: float) -> None:
        super().__init__(f"{EXHAUSTED}: {provider} has ${spent:.4f} spent + ${held:.4f} held today; "
                         f"this call could cost ${wanted:.4f}; the cap is ${cap:.2f}")
        self.provider, self.spent, self.held, self.wanted, self.cap = provider, spent, held, wanted, cap


class TaskBudgetExhausted(BudgetExhausted):
    """The call would pass a task frame's own cap (spend or cloud calls) --
    the frame named, with ITS limit. Nothing was sent."""

    reason = TASK_EXHAUSTED

    def __init__(self, task_id: str, why: str, *, scope: str = "", limit: Any = None) -> None:
        RuntimeError.__init__(self, f"{TASK_EXHAUSTED}: {_frame_name(task_id, scope)} {why}")
        self.provider, self.spent, self.held, self.wanted, self.cap = "", 0.0, 0.0, 0.0, 0.0
        #: The frame whose limit the call would pass (``TaskCaps.task_id``),
        #: its profile ("" for the task itself), and that limit.
        self.task_id, self.scope, self.limit = task_id, scope, limit


class PoolExhausted(BudgetExhausted):
    """The call would pass its pool's share of the day (``spend_pools``): the
    pool's own cap, the runway it must leave for live use, or a live session
    it yields to. Nothing was sent."""

    def __init__(self, pool: str, why: str, *, waits_s: float = 0.0) -> None:
        RuntimeError.__init__(self, f"{EXHAUSTED}: the {pool} pool {why}")
        self.provider, self.spent, self.held, self.wanted, self.cap = "", 0.0, 0.0, 0.0, 0.0
        self.pool = pool
        #: > 0: nothing is wrong but timing -- the pool yields to the user being
        #: served, for about this long; the call may be made after it.
        self.waits_s = max(0.0, float(waits_s))


class AllowanceExhausted(BudgetExhausted):
    """The call would pass the operator's allowance (``spend_allowance``): what
    may be spent in a day, an hour or a month, over every provider. Nothing was sent."""

    def __init__(self, envelope: str, used: float, wanted: float, limit: float) -> None:
        RuntimeError.__init__(self, f"{EXHAUSTED}: ${used:.4f} is spent or held this {envelope} over every provider; "
                                    f"this call could cost ${wanted:.4f}; the allowance is ${limit:.2f} per {envelope}")
        self.provider, self.spent, self.held, self.wanted, self.cap = "", used, 0.0, wanted, limit
        self.envelope = envelope


class AllowanceUnreadable(BudgetExhausted):
    """The policy names no allowance that holds, and none was read before in this
    process: what may be spent is not known, so nothing is. Nothing was sent."""

    def __init__(self) -> None:
        RuntimeError.__init__(self, f"{EXHAUSTED}: the policy's allowance does not hold; nothing is paid for until it does")
        self.provider, self.spent, self.held, self.wanted, self.cap = "", 0.0, 0.0, 0.0, 0.0


def _frame_name(task_id: str, scope: str) -> str:
    return f"the {scope} job of task {task_id.split('/', 1)[0]}" if "/" in task_id and scope else f"task {task_id}"


@dataclass(frozen=True)
class TaskCaps:
    """A task frame's own limits (``task_budget``): from the policy, held by
    its scope (``backend.core.task_budget``). *parent*: the frame it runs
    inside -- a call made in it counts against every frame of the chain."""

    task_id: str
    soft_usd: float
    hard_usd: float
    max_calls: int
    #: The profile the frame was opened with ("" for a task's defaults).
    scope: str = ""
    parent: Optional["TaskCaps"] = None
    #: Its work is getting closer: it may draw on the finishing money (``spend_finish``).
    finishing: bool = False

    def chain(self) -> Iterator["TaskCaps"]:
        """This frame, then each frame it runs inside."""
        frame: Optional[TaskCaps] = self
        while frame is not None:
            yield frame
            frame = frame.parent

    def describe(self) -> str:
        return _frame_name(self.task_id, self.scope)


@dataclass(frozen=True)
class Hold:
    id: str
    provider: str
    model: str
    day: str
    reserved_usd: float
    #: The task is past its soft cap, or this is its last cloud call allowed: conserve.
    conserve: bool = False
    #: Which frames of the task's chain that is true of (``TaskCaps.task_id``).
    conserve_scopes: Tuple[str, ...] = ()
    #: > 0: this call opened its job's finishing money, of so much (``spend_finish``).
    extra_opened_usd: float = 0.0


@dataclass(frozen=True)
class Standing:
    provider: str
    day: str
    spent_usd: float
    held_usd: float
    cap_usd: float

    @property
    def fraction(self) -> float:
        """How much of the cap is spent or held (0..; 1.0 = at the cap)."""
        if self.cap_usd <= 0:
            return 1.0
        return (self.spent_usd + self.held_usd) / self.cap_usd


# ---------------------------------------------------------------------------
# The store (one worker thread per process)
# ---------------------------------------------------------------------------

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS holds (
    id TEXT PRIMARY KEY, provider TEXT NOT NULL, model TEXT NOT NULL, job TEXT NOT NULL,
    mode TEXT NOT NULL, day TEXT NOT NULL, reserved_usd REAL NOT NULL, actual_usd REAL,
    state TEXT NOT NULL, owner_pid INTEGER NOT NULL, owner_started_at REAL,
    created_at REAL NOT NULL, expires_at REAL NOT NULL, closed_at REAL, detail TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS holds_day ON holds(provider, day, state);
CREATE INDEX IF NOT EXISTS holds_when ON holds(day);
CREATE INDEX IF NOT EXISTS holds_created ON holds(created_at);
CREATE TABLE IF NOT EXISTS local_answers (
    id INTEGER PRIMARY KEY, day TEXT NOT NULL, kind TEXT NOT NULL, job TEXT NOT NULL,
    avoided_usd REAL, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS local_day ON local_answers(day, kind);
COMMIT;
"""


_IMAGE_SENDS = """CREATE TABLE IF NOT EXISTS image_sends (
    id TEXT PRIMARY KEY, at REAL NOT NULL, day TEXT NOT NULL, caller TEXT NOT NULL, provenance TEXT NOT NULL,
    gate_profile TEXT NOT NULL, destination TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
    hold_id TEXT NOT NULL, crop_count INTEGER NOT NULL, crops TEXT NOT NULL, filter_epoch INTEGER,
    outcome TEXT NOT NULL, refusal_reason TEXT NOT NULL, bytes_sent INTEGER NOT NULL, settled_at REAL)"""

#: The columns a picture send is written with (``image_egress`` builds the row).
IMAGE_COLUMNS = ("id", "at", "day", "caller", "provenance", "gate_profile", "destination", "provider", "model",
                 "hold_id", "crop_count", "crops", "filter_epoch", "outcome", "refusal_reason", "bytes_sent",
                 "settled_at")


def _migrate(db: sqlite3.Connection) -> None:
    """Bring an older file to SCHEMA_VERSION in one immediate transaction."""
    db.execute("BEGIN IMMEDIATE")
    try:
        columns = {row[1] for row in db.execute("PRAGMA table_info(holds)").fetchall()}
        if "task_id" not in columns:
            db.execute("ALTER TABLE holds ADD COLUMN task_id TEXT NOT NULL DEFAULT ''")
        db.execute("CREATE INDEX IF NOT EXISTS holds_task ON holds(task_id, state)")
        if "ref" not in columns:
            db.execute("ALTER TABLE holds ADD COLUMN ref TEXT NOT NULL DEFAULT ''")
        db.execute("CREATE INDEX IF NOT EXISTS holds_ref ON holds(ref)")
        # Every frame of a task a hold counts against (task_budget: a job's
        # frame inside its task): one row per (hold, frame).
        db.execute("CREATE TABLE IF NOT EXISTS hold_frames (hold_id TEXT NOT NULL, frame_id TEXT NOT NULL, "
                   "PRIMARY KEY (hold_id, frame_id))")
        db.execute("CREATE INDEX IF NOT EXISTS hold_frames_frame ON hold_frames(frame_id)")
        # Every picture send (backend.core.image_egress): written before it leaves, settled after.
        # Structure only. Its cost is its hold's (hold_id), never a second figure.
        db.execute(_IMAGE_SENDS)
        db.execute("CREATE INDEX IF NOT EXISTS image_sends_day ON image_sends(day, caller)")
        # The owner's yes to one job (backend.core.spend_grant); its calls are counted in hold_frames.
        from backend.core import spend_ask, spend_grant
        db.execute(spend_grant.SCHEMA)
        db.execute(spend_ask.SCHEMA)
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


class _Ledger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._db: Optional[sqlite3.Connection] = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="spend-ledger")
        self._owner: Dict[str, Any] = {}

    async def run(self, fn: Any, *args: Any) -> Any:
        return await asyncio.get_running_loop().run_in_executor(self._executor, fn, *args)

    def owner(self) -> Dict[str, Any]:
        if not self._owner:
            from backend.core.process_identity import process_started_at
            self._owner = {"pid": os.getpid(), "started_at": process_started_at(os.getpid())}
        return self._owner

    def conn(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(self.path.parent, 0o700)
            db = sqlite3.connect(str(self.path), timeout=busy_timeout_s(), isolation_level=None)
            try:
                os.chmod(self.path, 0o600)
                from backend.core.adaptive_poll import until_sync

                def into_wal() -> Optional[str]:
                    try:
                        return str(db.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower()
                    except sqlite3.OperationalError as exc:
                        if "locked" not in str(exc) and "busy" not in str(exc):
                            raise
                        return None
                if until_sync(into_wal, budget_s=busy_timeout_s(), first_pause_s=0.01) is None:
                    raise sqlite3.OperationalError("the ledger stayed locked")
                db.execute("PRAGMA synchronous=FULL")      # a reservation that returned is on disk
                db.executescript(_SCHEMA)
                _migrate(db)
            except BaseException:
                db.close()
                raise
            self._db = db
            try:
                from backend.core.process_stores import close_at_exit
                close_at_exit()
            except Exception:  # noqa: BLE001
                pass
        return self._db

    # -- in one immediate transaction each ----------------------------------------
    def _lapse(self, db: sqlite3.Connection, now: float) -> None:
        """Holds whose owner is gone, or whose TTL passed, stop being held. A
        named hold (the provider's work now: a batch) only by its TTL."""
        from backend.core.process_identity import lock_holder_alive

        for hold_id, pid, started, expires, ref in db.execute(
                "SELECT id, owner_pid, owner_started_at, expires_at, ref FROM holds WHERE state = ?",
                (HELD,)).fetchall():
            if expires <= now or (not ref and not lock_holder_alive({"pid": pid, "started_at": started})):
                db.execute("UPDATE holds SET state = ?, actual_usd = reserved_usd, closed_at = ? "
                           "WHERE id = ? AND state = ?", (LAPSED, now, hold_id, HELD))

    @staticmethod
    def _totals(db: sqlite3.Connection, provider: str, day: str):
        spent, held = db.execute(
            "SELECT COALESCE(SUM(CASE WHEN state IN (?, ?) THEN actual_usd END), 0), "
            "COALESCE(SUM(CASE WHEN state = ? THEN reserved_usd END), 0) "
            "FROM holds WHERE provider = ? AND day = ?", (SETTLED, LAPSED, HELD, provider, day)).fetchone()
        return float(spent), float(held)

    @staticmethod
    def _of_jobs(jobs: Any) -> Tuple[str, list]:
        """SQL for "the row's job is one of *jobs*, or begins with one and a colon", and its parameters."""
        clauses, params = [], []
        for job in jobs:
            clauses.append("(job = ? OR substr(job, 1, ?) = ?)")
            params += [job, len(job) + 1, job + ":"]
        return ("(" + " OR ".join(clauses) + ")") if clauses else "0", params

    def _share_refusal(self, db: sqlite3.Connection, caps: Any, day: str, usd: float, used: float, cap: float) -> str:
        """Why this call may not spend from its pool's share of the day ("": it
        may). *used*: spent and held of the provider's *cap*. In the reserve's
        own transaction, so two calls cannot both take the last of it."""
        pool = caps.pool
        if pool.daily_cap_usd is not None:
            mine = self._pool_used(db, caps, day)
            if mine + usd > pool.daily_cap_usd:
                return (f"has ${mine:.4f} spent or held today; this call could cost ${usd:.4f}; "
                        f"its share is ${pool.daily_cap_usd:.2f}")
        left = cap - (used + usd)
        if pool.keeps_for_live_usd > 0 and left < pool.keeps_for_live_usd:
            return (f"would leave ${max(0.0, left):.2f} of today's ${cap:.2f} for live use; "
                    f"it must leave ${pool.keeps_for_live_usd:.2f}")
        return ""

    def _pool_used(self, db: sqlite3.Connection, caps: Any, day: str) -> float:
        """What *caps*' pool has spent and holds on *day*, over every provider."""
        if not caps.pool.default:
            return pool_spent(db, caps.pool.jobs, day)
        others, params = self._of_jobs(caps.claimed)     # every row no other pool claims
        return float(db.execute(
            "SELECT COALESCE(SUM(CASE WHEN state = ? THEN reserved_usd WHEN state IN (?, ?) THEN actual_usd END), 0) "
            f"FROM holds WHERE day = ? AND NOT {others}", (HELD, SETTLED, LAPSED, day, *params)).fetchone()[0])

    def _yield_to_live(self, db: sqlite3.Connection, caps: Any, now: float) -> None:
        """Raise when the pool waits for the user being served, with for how long."""
        waits, (others, params) = caps.pool.yields_to_live_s, self._of_jobs(caps.claimed)
        if waits <= 0:
            return
        last = db.execute(f"SELECT MAX(created_at) FROM holds WHERE state != ? AND NOT {others}",
                          (RELEASED, *params)).fetchone()[0]
        if last is not None and now - float(last) < waits:
            raise PoolExhausted(caps.pool.name, f"waits: the user was served {max(0.0, now - float(last)):.0f}s ago "
                                                f"(it yields for {waits:.0f}s)", waits_s=waits - (now - float(last)))

    def last_served(self, claimed: Any) -> Optional[float]:
        """When the default pool -- the user's own turns -- last made a call
        that left (any day), or None."""
        others, other_params = self._of_jobs(claimed)
        last = self.conn().execute(f"SELECT MAX(created_at) FROM holds WHERE state != ? AND NOT {others}",
                                   (RELEASED, *other_params)).fetchone()[0]
        return float(last) if last is not None else None

    def pool_use(self, day: str, pools: Any) -> Dict[str, Dict[str, Any]]:
        claimed = tuple(sorted({j for p in pools.values() if not p.default for j in p.jobs}))
        others, other_params = self._of_jobs(claimed)
        use: Dict[str, Dict[str, Any]] = {}
        for pool in pools.values():
            mine, params = (f"NOT {others}", other_params) if pool.default else self._of_jobs(pool.jobs)
            spent, held, calls = self.conn().execute(
                "SELECT COALESCE(SUM(CASE WHEN state IN (?, ?) THEN actual_usd END), 0), "
                "COALESCE(SUM(CASE WHEN state = ? THEN reserved_usd END), 0), "
                "COALESCE(SUM(CASE WHEN state != ? THEN 1 END), 0) "
                f"FROM holds WHERE day = ? AND {mine}", (SETTLED, LAPSED, HELD, RELEASED, day, *params)).fetchone()
            use[pool.name] = {"spent_usd": round(float(spent), 6), "held_usd": round(float(held), 6),
                              "calls": int(calls), "daily_cap_usd": pool.daily_cap_usd}
        return use

    def job_spend(self, jobs: Any, since: float) -> float:
        """Every hold of *jobs* made since *since*: what settled or lapsed at what it cost, and
        what is still held at what it holds (a call in flight counts now, not when it ends)."""
        mine, params = self._of_jobs(jobs)
        total = self.conn().execute(
            "SELECT COALESCE(SUM(CASE WHEN state IN (?, ?) THEN actual_usd WHEN state = ? THEN reserved_usd "
            f"ELSE 0 END), 0) FROM holds WHERE created_at >= ? AND {mine}",
            (SETTLED, LAPSED, HELD, since, *params)).fetchone()[0]
        return float(total)

    def name_hold(self, hold_id: str, ref: str) -> bool:
        db = self.conn()
        db.execute("BEGIN IMMEDIATE")
        try:
            changed = db.execute("UPDATE holds SET ref = ? WHERE id = ? AND state = ?", (ref, hold_id, HELD)).rowcount
            db.execute("COMMIT")
            return bool(changed)
        except BaseException:
            db.execute("ROLLBACK")
            raise

    def hold_named(self, ref: str, now: float) -> Optional["Hold"]:
        db = self.conn()
        db.execute("BEGIN IMMEDIATE")
        try:
            self._lapse(db, now)
            row = db.execute("SELECT id, provider, model, day, reserved_usd FROM holds WHERE ref = ? AND state IN (?, ?) "
                             "ORDER BY created_at DESC LIMIT 1", (ref, HELD, LAPSED)).fetchone()
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        return Hold(row[0], row[1], row[2], row[3], float(row[4])) if row else None

    def _within_allowance(self, db: sqlite3.Connection, allowed: Any, pool: Any, day: str, now: float, usd: float) -> str:
        """Raise when a call of *usd* would pass the operator's allowance
        (``spend_allowance``); why it may not touch the part of its day *pool* must leave ("": it does not)."""
        from backend.core import spend_allowance as sa
        so_far = sa.used(db, day, now, held=HELD, counted=(SETTLED, LAPSED))
        envelope, spent, limit = sa.refusal(allowed, so_far, usd)
        if envelope:
            raise AllowanceExhausted(envelope, spent, usd, limit)
        sa.tell_soft(allowed, so_far, day)
        left = allowed.per_day_usd - so_far.day_usd - usd
        if pool is None or left >= pool.pool.keeps_for_live_usd:
            return ""
        return (f"would leave ${left:.2f} of the ${allowed.per_day_usd:.2f} a day for live use; "
                f"it must leave ${pool.pool.keeps_for_live_usd:.2f}")

    @staticmethod
    def _beyond_its_share(db: sqlite3.Connection, allowed: Any, frames: List[TaskCaps], day: str, now: float, usd: float) -> str:
        """The frame that pays for a call its share will not: the owner's yes, else the job's finishing money, or ""."""
        from backend.core import spend_finish, spend_grant
        return (spend_grant.covering(db, [frame.task_id for frame in frames], usd, now)
                or spend_finish.covering(db, allowed, frames, usd, day, now))

    def _admit(self, db: sqlite3.Connection, allowed: Any, pool: Any, frames: List[TaskCaps], day: str, now: float, usd: float,
               used: float, cap: float) -> str:
        """Raise unless the call may spend: from its own share, else from what
        pays beyond it for one of *frames*, whose own frame is returned.
        Neither passes the allowance itself, or the wait for the user."""
        granted, why = "", self._share_refusal(db, pool, day, usd, used, cap) if pool is not None else ""
        if why:
            granted = self._beyond_its_share(db, allowed, frames, day, now, usd)
            if not granted:
                raise PoolExhausted(pool.pool.name, why)
        if pool is not None:
            self._yield_to_live(db, pool, now)
        why = self._within_allowance(db, allowed, pool, day, now, usd)
        if why:                                          # (the same yes, when one was already found)
            granted = self._beyond_its_share(db, allowed, frames, day, now, usd)
            if not granted:
                raise PoolExhausted(pool.pool.name, why)
        return granted

    def _within_frames(self, db: sqlite3.Connection, allowed: Any, pool: Any, frames: List[TaskCaps], usd: float, day: str,
                       now: float) -> Tuple[List[str], str]:
        """Raise when a call would pass one of its task's *frames*: which of them must now conserve, and
        the frame of the finishing money when only that lets the operation pass its own ceiling."""
        from backend.core import spend_finish, spend_grant
        one_op, conserving, extra = pool.pool.task_profile if pool is not None else "", [], ""
        for frame in frames:
            hard = frame.hard_usd
            if one_op and frame.scope == one_op:
                hard = min(hard, allowed.per_op_usd)
                if spend_grant.spent(db, frame.task_id) + usd > hard:
                    extra = spend_finish.covering(db, allowed, [frame], usd, day, now)
                    hard += spend_finish.extra_usd(allowed) if extra else 0.0
            if self._within_frame(db, frame, usd, hard):
                conserving.append(frame.task_id)
        return conserving, extra

    @staticmethod
    def _opened_extra(db: sqlite3.Connection, allowed: Any, frames: List[TaskCaps], beyond: Any, usd: float, day: str,
                      now: float) -> float:
        """What finishing money the call's job is given with this call (0: none, or it has it already)."""
        from backend.core import spend_finish, spend_grant
        if not any(name.startswith(spend_grant.frame_of(spend_finish.PREFIX)) for name in beyond):
            return 0.0
        return spend_finish.take(db, allowed, frames, usd, day=day, now=now, ends=next_day_at(now))

    def _left(self, db: sqlite3.Connection, allowed: Any, job_id: str, now: float) -> Dict[str, float]:
        """What is left under each hard limit a yes to *job_id* is held to."""
        from backend.core import spend_allowance as sa, spend_grant as sg
        day = budget_day(now)
        self._lapse(db, now)
        so_far = sa.used(db, day, now, held=HELD, counted=(SETTLED, LAPSED))
        return {"operation's ceiling": allowed.per_op_usd - sg.spent(db, job_id),
                "owner's reserve": allowed.owner_direct_reserve_usd - sg.promised(db, day, now),
                "hour": allowed.per_hour_usd - so_far.hour_usd, "day": allowed.per_day_usd - so_far.day_usd,
                "month": allowed.month_hard_usd - so_far.month_usd}

    def _give(self, db: sqlite3.Connection, grant_id: str, job_id: str, quoted: float, now: float) -> Any:
        from backend.core import spend_allowance as sa, spend_grant as sg
        allowed = sa.current()
        if allowed is None:
            raise sg.GrantRefused("the policy's allowance does not hold")
        return sg.give(db, grant_id, job_id, quoted, self._left(db, allowed, job_id, now), how=sg.rule(),
                       day=budget_day(now), now=now)

    def give_grant(self, grant_id: str, job_id: str, quoted: float, now: float) -> Any:
        """The owner's yes to *job_id* (``spend_grant.give``), capped by what every hard limit has left now."""
        with self._transaction() as db:
            return self._give(db, grant_id, job_id, quoted, now)

    def _yes_would_pay(self, db: sqlite3.Connection, job_id: str, usd: float, now: float) -> bool:
        """Whether the owner can be asked about *job_id* and a yes would pay for its call of *usd* now."""
        from backend.core import spend_allowance as sa, spend_ask, spend_grant as sg
        allowed = sa.current()
        if allowed is None or not job_id or usd <= 0 or sg.rule() is None or not spend_ask.max_pending():
            return False
        return min(self._left(db, allowed, job_id, now).values()) >= usd

    def yes_would_pay(self, job_id: str, usd: float, now: float) -> bool:
        with self._transaction() as db:
            return self._yes_would_pay(db, job_id, usd, now)

    def put_ask(self, ask: Any, now: float) -> Any:
        """Ask the owner about a job, when a yes would help and none is given yet (``spend_ask.put``)."""
        from backend.core import spend_ask, spend_grant
        with self._transaction() as db:
            if spend_grant.covering(db, [ask.job_id], ask.quoted_usd, now) or not self._yes_would_pay(
                    db, ask.job_id, ask.quoted_usd, now):
                return None
            return spend_ask.put(db, ask, now, spend_ask.max_pending())

    def answer_ask(self, ask_id: int, to: str, now: float) -> Any:
        """``spend_ask.answer``; a yes makes its grant in the same transaction, or changes nothing."""
        from backend.core import spend_ask
        with self._transaction() as db:
            ask, moved = spend_ask.answer(db, ask_id, to, now)
            grant = self._give(db, ask.grant_id, ask.job_id, ask.quoted_usd, now) if moved and to == spend_ask.APPROVED else None
            return ask, moved, grant

    def expire_ask(self, job_id: str, now: float) -> int:
        from backend.core import spend_ask
        with self._transaction() as db:
            return spend_ask.expire(db, job_id, now)

    def standing_asks(self, states: Any) -> Any:
        from backend.core import spend_ask
        return spend_ask.standing(self.conn(), tuple(states))

    def end_grants(self, job_id: str, now: float) -> int:
        from backend.core import spend_grant
        with self._transaction() as db:
            return spend_grant.end(db, job_id, now)

    def granted_spend(self, grant_id: str) -> float:
        from backend.core import spend_grant
        return spend_grant.spent(self.conn(), spend_grant.frame_of(grant_id))

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        db = self.conn()
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")

    def opening(self, provider: str, usd: float, now: float, task: Optional[TaskCaps], pool: Any) -> Any:
        """When a call of *usd* could be paid for (``spend_window.Opening``), as things are held now."""
        from backend.core import spend_allowance as sa, spend_window as sw
        allowed = sa.current()
        if allowed is None:
            return sw.Opening(None, "policy")
        with self._transaction() as db:
            self._lapse(db, now)
            return sw.latest(self._limits(db, allowed, provider, usd, now, task, pool), now)

    def _limits(self, db: sqlite3.Connection, allowed: Any, provider: str, usd: float, now: float,
                task: Optional[TaskCaps], pool: Any) -> Iterator[Tuple[str, Optional[float]]]:
        """Each limit the call is held to, and when it would let it pass."""
        from backend.core import spend_allowance as sa, spend_grant, spend_window as sw
        day, tomorrow, cap = budget_day(now), next_day_at(now), daily_cap_usd(provider)
        so_far, theirs = sa.used(db, day, now, held=HELD, counted=(SETTLED, LAPSED)), sum(self._totals(db, provider, day))
        yield "hour", sw.hour_opens_at(sa.hour_rows(db, now, held=HELD, counted=(SETTLED, LAPSED)), usd,
                                       allowed.per_hour_usd, now)
        yield "day", sw.window_opens_at(so_far.day_usd, usd, allowed.per_day_usd, now, tomorrow)
        yield "day", sw.window_opens_at(theirs, usd, cap, now, tomorrow)
        yield "month", sw.window_opens_at(so_far.month_usd, usd, allowed.month_hard_usd, now, next_month_at(now))
        if pool is not None:
            frames = [frame.task_id for frame in task.chain()] if task is not None else []
            granted = bool(frames) and bool(spend_grant.covering(db, frames, usd, now))      # its yes pays, not its share
            shares = [] if granted else [(theirs, cap - pool.pool.keeps_for_live_usd), (so_far.day_usd, allowed.per_day_usd - pool.pool.keeps_for_live_usd)]
            if pool.pool.daily_cap_usd is not None and not granted:
                shares.append((self._pool_used(db, pool, day), pool.pool.daily_cap_usd))
            for used, limit in shares:
                yield "share", sw.window_opens_at(used, usd, limit, now, tomorrow)
            for frame in task.chain() if task is not None and pool.pool.task_profile else ():
                if frame.scope == pool.pool.task_profile:
                    yield "op", now if spend_grant.spent(db, frame.task_id) + usd <= allowed.per_op_usd else None

    @staticmethod
    def _within_frame(db: sqlite3.Connection, frame: TaskCaps, usd: float, hard: float) -> bool:
        """Raise when a call of *usd* would pass *frame*'s own limits (*hard*: its
        spend limit); whether the frame must now conserve. Every call made in it or
        in any frame inside it (and every fork of them) counts, on any provider."""
        spent, calls = db.execute(
            "SELECT COALESCE(SUM(CASE WHEN h.state = ? THEN h.reserved_usd ELSE h.actual_usd END), 0), "
            "COUNT(*) FROM holds h JOIN hold_frames f ON f.hold_id = h.id "
            "WHERE f.frame_id = ? AND h.state != ?", (HELD, frame.task_id, RELEASED)).fetchone()
        if spent + usd > hard:
            raise TaskBudgetExhausted(frame.task_id, f"has ${spent:.4f} spent or held; this call could cost ${usd:.4f}; "
                                                     f"its cap is ${hard:.2f}", scope=frame.scope, limit=hard)
        if calls + 1 > frame.max_calls:
            raise TaskBudgetExhausted(frame.task_id, f"has made {calls} of its {frame.max_calls} cloud calls",
                                      scope=frame.scope, limit=frame.max_calls)
        return spent + usd > frame.soft_usd or calls + 1 >= frame.max_calls

    def _write_hold(self, db: sqlite3.Connection, hold: Hold, job: str, mode: str, now: float, ends: float, task_id: str,
                    frames: Any) -> None:
        """The row of *hold*, and one for each of *frames* it counts against."""
        owner = self.owner()
        db.execute("INSERT INTO holds (id, provider, model, job, mode, day, reserved_usd, state, owner_pid, "
                   "owner_started_at, created_at, expires_at, task_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (hold.id, hold.provider, hold.model, job, mode, hold.day, hold.reserved_usd, HELD, owner["pid"],
                    owner["started_at"], now, ends, task_id))
        db.executemany("INSERT INTO hold_frames (hold_id, frame_id) VALUES (?, ?)",
                       [(hold.id, name) for name in frames if name])

    def reserve(self, provider: str, model: str, job: str, mode: str, usd: float, now: float,
                task: Optional[TaskCaps] = None, pool: Any = None, ttl_s: Optional[float] = None) -> Hold:
        db = self.conn()
        day = budget_day(now)
        cap = daily_cap_usd(provider)
        self.owner()                                     # known before the ledger is locked
        from backend.core import spend_allowance
        allowed = spend_allowance.current()
        if allowed is None:
            raise AllowanceUnreadable()
        db.execute("BEGIN IMMEDIATE")
        try:
            self._lapse(db, now)
            spent, held = self._totals(db, provider, day)
            if spent + held + usd > cap:
                raise BudgetExhausted(provider, spent, held, usd, cap)
            frames = list(task.chain()) if task is not None else []
            granted = self._admit(db, allowed, pool, frames, day, now, usd, spent + held, cap)
            conserving, extra = self._within_frames(db, allowed, pool, frames, usd, day, now)
            beyond = {name for name in (granted, extra) if name}
            hold = Hold(uuid.uuid4().hex, provider, model, day, usd, bool(conserving), tuple(conserving),
                        self._opened_extra(db, allowed, frames, beyond, usd, day, now))
            self._write_hold(db, hold, job, mode, now, now + (ttl_s if ttl_s and ttl_s > 0 else hold_ttl_s()),
                             task.task_id if task is not None else "", {frame.task_id for frame in frames} | beyond)
            db.execute("COMMIT")
            return hold
        except BudgetExhausted:
            db.execute("COMMIT")                          # refused: the lapses stand
            raise
        except BaseException:
            db.execute("ROLLBACK")
            raise

    def close_hold(self, hold_id: str, state: str, actual: float, detail: str, now: float) -> bool:
        db = self.conn()
        db.execute("BEGIN IMMEDIATE")
        try:
            # A lapsed hold that is settled late takes its real cost.
            changed = db.execute(
                "UPDATE holds SET state = ?, actual_usd = ?, detail = ?, closed_at = ? "
                "WHERE id = ? AND state IN (?, ?)",
                (state, actual, detail, now, hold_id, HELD, LAPSED if state == SETTLED else HELD)).rowcount
            db.execute("COMMIT")
            return bool(changed)
        except BaseException:
            db.execute("ROLLBACK")
            raise

    def settled_usage(self, job: str, since: float, limit: int) -> List[Tuple[str, str, int, int]]:
        rows = self.conn().execute(
            "SELECT model, detail FROM holds WHERE job = ? AND state = ? AND closed_at >= ? "
            "ORDER BY closed_at DESC LIMIT ?", (job, SETTLED, since, max(0, int(limit)))).fetchall()
        found: List[Tuple[str, str, int, int]] = []
        for model, detail in rows:
            try:
                kept = json.loads(detail) if detail else {}
            except ValueError:
                continue
            usage = kept.get("usage") if isinstance(kept, dict) else None
            if not isinstance(usage, dict) or kept.get("settled_at"):
                continue                                 # no report of its own: an estimate teaches nothing
            written = sum(int(n or 0) for _ttl, n in (usage.get("cache_write") or ()))
            prompt = int(usage.get("input") or 0) + int(usage.get("cache_read") or 0) + written
            found.append((str(model or ""), str(kept.get("class") or job), prompt, int(usage.get("output") or 0)))
        return found

    def owner_spend(self) -> Dict[str, float]:
        owner = self.owner()
        rows = self.conn().execute(
            "SELECT provider, COALESCE(SUM(actual_usd), 0) FROM holds "
            "WHERE owner_pid = ? AND owner_started_at IS ? AND state IN (?, ?) GROUP BY provider",
            (owner["pid"], owner["started_at"], SETTLED, LAPSED)).fetchall()
        return {str(provider): float(usd) for provider, usd in rows}

    def standing(self, provider: str, now: float) -> Standing:
        db = self.conn()
        day = budget_day(now)
        db.execute("BEGIN IMMEDIATE")
        try:
            self._lapse(db, now)
            spent, held = self._totals(db, provider, day)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        return Standing(provider, day, spent, held, daily_cap_usd(provider))

    def note_local(self, kind: str, job: str, avoided: Optional[float], now: float) -> None:
        db = self.conn()
        db.execute("INSERT INTO local_answers (day, kind, job, avoided_usd, at) VALUES (?, ?, ?, ?, ?)",
                   (budget_day(now), kind, job, avoided, now))

    def image_write(self, row: Dict[str, Any]) -> None:
        values = [json.dumps(row[c], sort_keys=True) if c == "crops" else row[c] for c in IMAGE_COLUMNS]
        self.conn().execute(f"INSERT INTO image_sends ({', '.join(IMAGE_COLUMNS)}) "
                            f"VALUES ({', '.join('?' * len(IMAGE_COLUMNS))})", values)

    def image_settle(self, attempt: str, outcome: str, now: float) -> bool:
        done = self.conn().execute("UPDATE image_sends SET outcome = ?, settled_at = ? "
                                   "WHERE id = ? AND outcome = 'dispatched'", (outcome, now, attempt))
        return done.rowcount == 1

    def image_rows(self, limit: int) -> List[Dict[str, Any]]:
        names = ", ".join(f"i.{c}" for c in IMAGE_COLUMNS)
        rows = self.conn().execute(
            f"SELECT {names}, h.actual_usd, h.state FROM image_sends i LEFT JOIN holds h ON h.id = i.hold_id "
            "ORDER BY i.at DESC LIMIT ?", (int(limit),)).fetchall()
        return [_image_row(row) for row in rows]

    def local_counts(self, day: str) -> Dict[str, Dict[str, float]]:
        rows = self.conn().execute("SELECT kind, COUNT(*), COALESCE(SUM(avoided_usd), 0) FROM local_answers "
                                   "WHERE day = ? GROUP BY kind", (day,)).fetchall()
        return {kind: {"count": int(n), "avoided_usd": float(usd)} for kind, n, usd in rows}

    def cache_use(self, day: str) -> Dict[str, Dict[str, float]]:
        rows = self.conn().execute("SELECT job, detail FROM holds WHERE day = ? AND state = ?", (day, SETTLED)).fetchall()
        use: Dict[str, Dict[str, float]] = {}
        for job, detail in rows:
            try:
                kept = json.loads(detail) if detail else {}
            except ValueError:
                continue
            usage = kept.get("usage") if isinstance(kept, dict) else None
            if not isinstance(usage, dict) or kept.get("settled_at"):
                continue                                 # no report of its own: an estimate says nothing of the cache
            read = int(usage.get("cache_read") or 0)
            written = sum(int(n or 0) for _ttl, n in (usage.get("cache_write") or ()))
            prompt = int(usage.get("input") or 0) + read + written
            for name in (str(job or ""), ALL_JOBS):
                at = use.setdefault(name, {"calls": 0, "prompt_tokens": 0, "cache_read_tokens": 0,
                                           "cache_written_tokens": 0})
                at["calls"] += 1
                at["prompt_tokens"] += prompt
                at["cache_read_tokens"] += read
                at["cache_written_tokens"] += written
        for at in use.values():
            at["cache_read_ratio"] = round(at["cache_read_tokens"] / at["prompt_tokens"], 4) if at["prompt_tokens"] else 0.0
        return use

    def close(self) -> None:
        db, self._db = self._db, None
        if db is not None:
            db.close()


def _image_row(row: Sequence[Any]) -> Dict[str, Any]:
    """A stored picture send, with its cost: its hold's settled cost in micro-dollars (0 with no
    hold, a local send), None while that hold is unsettled."""
    found = dict(zip(IMAGE_COLUMNS, row[:len(IMAGE_COLUMNS)]))
    found["crops"] = json.loads(found["crops"])
    actual, state = row[len(IMAGE_COLUMNS)], row[len(IMAGE_COLUMNS) + 1]
    if not found["hold_id"] or state == RELEASED:
        found["cost_micros"] = 0
    elif state in (SETTLED, LAPSED) and actual is not None:
        found["cost_micros"] = int(round(float(actual) * 1_000_000))
    else:
        found["cost_micros"] = None
    return found


_ledger: Optional[_Ledger] = None
_ledger_lock = threading.Lock()


def _get() -> _Ledger:
    """The ledger for this process, at the path StateDirs gives NOW (a test
    session's own folder; a new path is a new file)."""
    global _ledger
    path = ledger_path()
    with _ledger_lock:
        if _ledger is None or _ledger.path != path:
            old, _ledger = _ledger, _Ledger(path)
            if old is not None:
                old._executor.submit(old.close)
                old._executor.shutdown(wait=False)
        return _ledger


# ---------------------------------------------------------------------------
# The API (async; nothing here runs on the event loop)
# ---------------------------------------------------------------------------

async def reserve(provider: str, model: str, *, job: str, usd: float, mode: str = "realtime",
                  task: Optional[TaskCaps] = None, ttl_s: Optional[float] = None) -> Hold:
    """Hold *usd* of *provider*'s cap for today -- and of *task*'s own, when
    given -- or raise :class:`BudgetExhausted` / :class:`TaskBudgetExhausted`.
    *ttl_s*: how long it may wait for its call (default :func:`hold_ttl_s`; a
    batch's window for a batch)."""
    from backend.core.ouroboros.governance.paid_lanes import lane_for

    from backend.core import spend_pools

    lane = lane_for(provider)
    name = lane.name if lane is not None else provider
    # Whose money this is (spend_pools): a pool that yields to live use does
    # not spend while a session in this process says it is under way; the
    # rest of its limits are checked in the ledger's own transaction.
    pool = spend_pools.caps_for(job)
    if pool is not None and pool.pool.yields_to_live_s > 0:
        live = spend_pools.live_now()
        if live:
            raise PoolExhausted(pool.pool.name, f"waits: {live}", waits_s=pool.pool.yields_to_live_s)
    ledger = _get()
    return await ledger.run(ledger.reserve, name, model, job, mode, max(0.0, float(usd)), time.time(), task, pool,
                            ttl_s)


async def grant(grant_id: str, job_id: str, quoted_usd: float) -> Any:
    """The owner said yes to *job_id* (a task's id), quoted *quoted_usd*: the
    ``spend_grant.Grant`` it made, or raises ``GrantRefused``. *grant_id* is the
    question's: the same answer twice is one grant."""
    ledger = _get()
    return await asyncio.shield(ledger.run(ledger.give_grant, str(grant_id), str(job_id), float(quoted_usd), time.time()))


async def yes_would_pay(job_id: str, usd: float) -> bool:
    """Whether the owner can be asked about *job_id*, and a yes would pay for a call of *usd* now."""
    ledger = _get()
    return await ledger.run(ledger.yes_would_pay, str(job_id), float(usd), time.time())


async def ask(question: Any) -> Any:
    """Ask the owner ``spend_ask.Ask`` *question*: it with its number, or None when nothing new is asked."""
    ledger = _get()
    return await asyncio.shield(ledger.run(ledger.put_ask, question, time.time()))


async def answer(ask_id: int, to: str) -> Any:
    """The owner's answer: ``(the question as it stood, whether this moved it,
    the grant a yes made or None)``. Raises ``NoSuchAsk``, or ``GrantRefused``
    -- then the question stands as it was."""
    ledger = _get()
    return await asyncio.shield(ledger.run(ledger.answer_ask, int(ask_id), str(to), time.time()))


async def unask(job_id: str) -> int:
    """*job_id* went on or ended: its open question expires; how many it was."""
    ledger = _get()
    return await asyncio.shield(ledger.run(ledger.expire_ask, str(job_id), time.time()))


async def asks(*states: str) -> Any:
    """The questions in one of *states*, oldest first."""
    ledger = _get()
    return await ledger.run(ledger.standing_asks, states)


async def withdraw(job_id: str) -> int:
    """End *job_id*'s open grants (it was dropped, or is done); how many there were."""
    ledger = _get()
    return await asyncio.shield(ledger.run(ledger.end_grants, str(job_id), time.time()))


async def granted_spend(grant_id: str) -> float:
    """What the calls paid from the grant have spent and hold."""
    ledger = _get()
    return await ledger.run(ledger.granted_spend, str(grant_id))


async def opening(provider: str, *, job: str, usd: float, task: Optional[TaskCaps] = None) -> Any:
    """When a call of *usd* could be paid for: ``spend_window.Opening``. It is
    computed from what is spent and held now; a call that ends cheaper than it
    was held only makes it sooner."""
    from backend.core import spend_pools
    from backend.core.ouroboros.governance.paid_lanes import lane_for
    lane, ledger = lane_for(provider), _get()
    return await ledger.run(ledger.opening, lane.name if lane is not None else provider, max(0.0, float(usd)),
                            time.time(), task, spend_pools.caps_for(job))


async def job_spend(job: str, since: float) -> float:
    """What calls of *job* (or ``job:<anything>``) have spent and hold since *since* (wall
    time): settled, lapsed and in-flight alike -- a hedge's losing leg and a cancelled look
    included, as every paid call is held here before it leaves."""
    ledger = _get()
    return await ledger.run(ledger.job_spend, (job,), float(since))


async def name_hold(hold: Hold, ref: str) -> bool:
    """Give *hold* the provider's name for its work (a batch id): from now on it
    lapses only by its TTL, and any process finds it by :func:`hold_named`.
    False when it is no longer held."""
    ledger = _get()
    return await asyncio.shield(ledger.run(ledger.name_hold, hold.id, str(ref)))


async def hold_named(ref: str) -> Optional[Hold]:
    """The hold named *ref* that is still to be settled (held, or lapsed and
    counted at what it reserved), or None."""
    ledger = _get()
    return await ledger.run(ledger.hold_named, str(ref), time.time())


async def last_served(claimed: Any) -> Optional[float]:
    """When the user was last served (the default pool's last call that left), or None."""
    ledger = _get()
    return await ledger.run(ledger.last_served, tuple(claimed))


async def pool_use(day: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """What each declared pool (``spend_pools``) has spent and holds on
    *day* (today), over every provider, with its share: ``{pool: {"spent_usd",
    "held_usd", "calls", "daily_cap_usd"}}``. ``{}`` when no pool is declared."""
    from backend.core import spend_pools

    declared = spend_pools.pools()
    if not declared:
        return {}
    ledger = _get()
    return await ledger.run(ledger.pool_use, day or budget_day(), declared)


async def _close(hold: Hold, state: str, actual: float, detail: Dict[str, Any]) -> bool:
    ledger = _get()
    text = json.dumps(detail, sort_keys=True, default=str) if detail else ""
    # Shielded: a call cancelled as it ends still has its spend written.
    return await asyncio.shield(ledger.run(ledger.close_hold, hold.id, state, max(0.0, float(actual)), text,
                                           time.time()))


async def settle(hold: Hold, usd: float, detail: Optional[Dict[str, Any]] = None) -> bool:
    """The call answered and cost *usd* (from its usage report)."""
    return await _close(hold, SETTLED, usd, detail or {})


async def release(hold: Hold, why: str = "") -> bool:
    """The call was never sent: it cost nothing."""
    return await _close(hold, RELEASED, 0.0, {"why": why} if why else {})


async def settled_usage(job: str, *, limit: int, max_age_s: float) -> List[Tuple[str, str, int, int]]:
    """``(model, class, prompt_tokens, output_tokens)`` of *job*'s settled
    calls that carry their provider's own usage report, newest first, at most
    *limit* rows no older than *max_age_s*: what the next call of that job is
    predicted from (``spend_estimate``). A read: nothing is lapsed or written."""
    ledger = _get()
    return await ledger.run(ledger.settled_usage, str(job or ""), time.time() - max(0.0, float(max_age_s)), limit)


async def owner_spend() -> Dict[str, float]:
    """``{provider: usd}`` -- what THIS process has spent since it started,
    on any day: every call it reserved that is settled (at what the provider
    reported) or lapsed (at what it reserved). What is still held is not
    spent and not here. The one number a process may show as its own spend
    (a session's footer): it is the ledger's, so it is the caps'. A read:
    nothing is lapsed or written; a late settle of a lapsed hold can lower it."""
    ledger = _get()
    return await ledger.run(ledger.owner_spend)


async def standing(provider: str) -> Standing:
    """Today's spend and holds against *provider*'s cap (lapsing what has lapsed first)."""
    from backend.core.ouroboros.governance.paid_lanes import lane_for

    lane = lane_for(provider)
    ledger = _get()
    return await ledger.run(ledger.standing, lane.name if lane is not None else provider, time.time())


async def note_local(kind: str, job: str, *, avoided_usd: Optional[float] = None) -> None:
    """A paid call not made: something local answered. Telemetry only; NEVER raises."""
    if kind not in LOCAL_KINDS:
        logger.debug("[SpendLedger] unknown local kind %r", kind)
        return
    try:
        ledger = _get()
        await ledger.run(ledger.note_local, kind, job, avoided_usd, time.time())
    except Exception:  # noqa: BLE001 -- a lost count never costs an answer
        logger.debug("[SpendLedger] local answer not recorded", exc_info=True)


async def image_write(row: Dict[str, Any]) -> None:
    """One picture send (:data:`IMAGE_COLUMNS`), written before it leaves or as refused. Raises:
    the caller does not send what could not be written."""
    ledger = _get()
    await ledger.run(ledger.image_write, dict(row))


async def image_settle(attempt: str, outcome: str) -> bool:
    """The send *attempt* ended (``completed``, ``cancelled``, ``failed``); False when it was not
    open."""
    ledger = _get()
    return await ledger.run(ledger.image_settle, str(attempt), str(outcome), time.time())


async def image_sends(limit: int = 100) -> List[Dict[str, Any]]:
    """The newest *limit* picture sends, newest first, each with its ``cost_micros``."""
    ledger = _get()
    return await ledger.run(ledger.image_rows, limit)


async def local_counts(day: Optional[str] = None) -> Dict[str, Dict[str, float]]:
    ledger = _get()
    return await ledger.run(ledger.local_counts, day or budget_day())


async def cache_use(day: Optional[str] = None) -> Dict[str, Dict[str, float]]:
    """How much of what was sent on *day* (today) was read from the
    providers' prompt caches, for each job (``voice_fast:turn``,
    ``voice_fast:hands``, ...) and for all of them (:data:`ALL_JOBS`):
    ``{"calls", "prompt_tokens", "cache_read_tokens", "cache_written_tokens",
    "cache_read_ratio"}``. From each call's own usage report, as it was
    settled; a call cut before its report is not counted."""
    ledger = _get()
    return await ledger.run(ledger.cache_use, day or budget_day())


async def close_ledger() -> None:
    """Close this process's connection (process_stores)."""
    global _ledger
    with _ledger_lock:
        ledger, _ledger = _ledger, None
    if ledger is not None:
        try:
            await ledger.run(ledger.close)
        finally:
            ledger._executor.shutdown(wait=False)


__all__ = ["BUDGET_TZ_ENV", "BudgetExhausted", "DEFAULT_CAP_USD", "EXHAUSTED", "Hold", "LOCAL_KINDS", "SCHEMA_VERSION",
           "AllowanceExhausted", "AllowanceUnreadable", "Standing", "grant", "granted_spend", "next_day_at", "next_month_at",
           "answer", "ask", "asks", "opening", "unask", "withdraw", "yes_would_pay", "TASK_EXHAUSTED", "TaskBudgetExhausted", "TaskCaps",
           "ALL_JOBS", "PoolExhausted", "budget_day", "budget_zone", "pool_spent", "cache_use", "close_ledger", "pool_use", "daily_cap_usd", "hold_ttl_s", "ledger_path", "local_counts", "note_local",
           "hold_named", "job_spend", "name_hold", "owner_spend", "release", "reserve", "settle", "settled_usage", "standing",
           "IMAGE_COLUMNS", "image_sends", "image_settle", "image_write"]

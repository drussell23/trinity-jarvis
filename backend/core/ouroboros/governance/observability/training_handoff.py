"""Training Lifecycle Handoff -- one exclusive cycle from corpus to a served fine-tune.

## What a cycle is

The served model ``qwen3-coder-ov:30b`` is the qwen3-coder 30B base (frozen,
4-bit) plus a LoRA adapter. A cycle fine-tunes a NEW adapter for the SAME base
on O+V's own landed/judged trajectories (GRPO), and puts it in front of O+V
only if it serves correctly:

    LABELING    git-truth labels for every landed candidate (landing_provenance)
    PREFLIGHT   the trainer's own corpus gate (exit 2 = nothing to learn)
    LEASING     J-Prime drains, stops every engine and VERIFIES the VRAM is free
    TRAINING    reactor's GRPO runner; the lease is renewed while it runs
    CONVERTING  PEFT adapter -> GGUF adapter (reactor's converter)
    PUBLISHING  uploaded to J-Prime's adapter registry, new version active
    RESTORING   lease released; J-Prime reloads the model WITH the new adapter
    VERIFYING   O+V's own client must get schema-valid answers on real tasks
    COMMITTED   ... or ROLLED_BACK to the previous adapter, verified again

## Exclusivity is structural, not polite

* One cycle at a time: a non-blocking ``flock`` on the state directory.
* Never beside a live organism: the organism's own single-flight lock is
  consulted; a cycle refuses while O+V runs, and O+V's boot sees the lease.
* The card is handed over by the process that owns inference (J-Prime's
  lease), so nothing can reload a model mid-training -- the failure observed
  live on 2026-10-07 when "evict then train" let O+V reload the 30B on top of
  a trainer.
* Every exit path -- success, refusal, error, cancellation -- releases the
  lease. If this process itself dies, J-Prime's lease expires and restores
  service only once measured VRAM admits it.

## Why its own process

A 30B GRPO cycle is hours. It used to run INSIDE the organism's shutdown,
which stretched one watchdog's deadline while an independent one killed the
organism mid-teardown (SIGKILL, 2026-10-07). The organism now only REQUESTS
a cycle (:func:`request_cycle`), which starts this module detached under
Task Scheduler so it survives the organism, the terminal and the WSL client
that launched it.

Every transition is appended to ``history.jsonl`` and mirrored to
``state.json``; ``status`` reads them. NEVER raises out of :func:`run_cycle`.
"""
from __future__ import annotations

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
import asyncio
import contextlib
import hashlib
import json
import logging
import os
import shlex
import socket
import stat
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.core.ouroboros.governance.observability import training_trigger as tt

logger = logging.getLogger("Ouroboros.TrainingHandoff")

# --- env keys ---------------------------------------------------------------
_ENV_STATE_DIR = "JARVIS_TRAINING_HANDOFF_DIR"
_ENV_RUNS_DIR = "JARVIS_TRAINING_HANDOFF_RUNS_DIR"
_ENV_BASE_MODEL = "TRINITY_GRPO_BASE_MODEL"
_ENV_TRAIN_ARGS = "TRINITY_GRPO_TRAIN_ARGS"
_ENV_LEASE_TTL = "JARVIS_TRAINING_LEASE_TTL_S"
_ENV_CONVERT_TIMEOUT = "JARVIS_TRAINING_CONVERT_TIMEOUT_S"
_ENV_SMOKE_N = "JARVIS_TRAINING_SMOKE_PROMPTS"
_ENV_SMOKE_TIMEOUT = "JARVIS_TRAINING_SMOKE_TIMEOUT_S"
_ENV_HTTP_TIMEOUT = "JARVIS_TRAINING_JPRIME_TIMEOUT_S"
_ENV_LAUNCHER = "JARVIS_TRAINING_HANDOFF_LAUNCH_CMD"
_ENV_TIME_RESERVE = "JARVIS_TRAINING_TIME_RESERVE_S"

STATES = ("IDLE", "AWAITING_REQUESTER", "LABELING", "PREFLIGHT", "BASELINE", "LEASING", "TRAINING", "CONVERTING", "PUBLISHING",
          "RESTORING", "VERIFYING", "COMMITTED", "ROLLED_BACK", "REFUSED", "FAILED", "ABORTED",
          "EXCLUSIVE", "COMPLETED", "REQUESTED", "DEFERRED", "PRODUCTIVITY")


def state_dir() -> Path:
    raw = os.environ.get(_ENV_STATE_DIR, "").strip()
    return Path(raw).expanduser() if raw else _state_dirs().data_dir / "training_handoff"


def runs_dir() -> Path:
    raw = os.environ.get(_ENV_RUNS_DIR, "").strip()
    return Path(raw).expanduser() if raw else Path.home() / "grpo-runs"


def _jprime() -> str:
    from backend.core.ouroboros.governance.trinity_siblings import _jprime_url
    return _jprime_url().rstrip("/")


def _model() -> str:
    return (os.environ.get("JARVIS_LOCAL_MODEL_NAME", "") or "").strip()


# ---------------------------------------------------------------------------
# J-Prime over HTTP (stdlib; off the loop)
# ---------------------------------------------------------------------------

class JPrimeError(RuntimeError):
    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"J-Prime HTTP {status}: {body[:300]}")
        self.status = status


class JPrimeControlAuthError(JPrimeError):
    """A control request could not carry J-Prime's control credential.

    Raised BEFORE anything is sent, so a cycle fails as infrastructure (the
    same path as J-Prime being down) instead of sending an unauthenticated
    change and reading the refusal as a verdict. ``status`` is 0: no request
    reached the engine."""

    def __init__(self, reason: str) -> None:
        RuntimeError.__init__(self, f"J-Prime control credential unavailable: {reason}")
        self.status = 0


# --- J-Prime's control credential ------------------------------------------
# J-Prime's control routes (lease, adapters, evaluation scopes, unload) take a
# bearer token -- jarvis_prime/engine/control_auth.py. The token comes from the
# same two variables J-Prime reads; failing both, J-Prime is asked where its
# token FILE is (``GET /v1/control``) instead of this side re-deriving the
# engine's path rules. Only the path travels; the token is read from disk.
_ENV_CONTROL_TOKEN = "JPRIME_CONTROL_TOKEN"
_ENV_CONTROL_TOKEN_FILE = "JPRIME_CONTROL_TOKEN_FILE"
#: J-Prime's default token file name. A path the engine advertises is used
#: only if it names this file, is a regular file this user owns and nobody
#: else can read: a process squatting on J-Prime's port must not be able to
#: point this side at some other secret and receive it as a bearer token.
_CONTROL_TOKEN_FILE_NAME = "control_token"
_advertised_token_file: Dict[str, str] = {}


def _read_token_file(path: Path, *, advertised: bool) -> str:
    try:
        st = path.stat()
        if advertised:
            if path.name != _CONTROL_TOKEN_FILE_NAME:
                raise JPrimeControlAuthError(
                    f"J-Prime advertised {path}, not a {_CONTROL_TOKEN_FILE_NAME} file; set "
                    f"{_ENV_CONTROL_TOKEN_FILE} to use it deliberately")
            if not stat.S_ISREG(st.st_mode):
                raise JPrimeControlAuthError(f"{path} is not a regular file")
            if os.name != "nt" and (st.st_uid != os.getuid()
                                    or st.st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
                raise JPrimeControlAuthError(
                    f"{path} is not private to this user; J-Prime creates it 0600")
        token = path.read_text(encoding="utf-8").strip()
    except JPrimeControlAuthError:
        raise
    except OSError as exc:
        raise JPrimeControlAuthError(
            f"cannot read {path} ({type(exc).__name__}); set {_ENV_CONTROL_TOKEN} or "
            f"{_ENV_CONTROL_TOKEN_FILE} for this process") from None
    if not token:
        raise JPrimeControlAuthError(f"{path} is empty")
    return token


def _discover_token_file(base: str, timeout: float) -> Path:
    cached = _advertised_token_file.get(base)
    if cached:
        return Path(cached)
    try:
        with urllib.request.urlopen(base + "/v1/control", timeout=timeout) as r:
            desc = json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        raise JPrimeControlAuthError(
            f"J-Prime at {base} answered /v1/control with HTTP {e.code}"
            + ("; it predates control authentication -- update jarvis-prime" if e.code == 404 else "")
        ) from None
    except (OSError, ValueError) as exc:
        raise JPrimeControlAuthError(
            f"could not ask J-Prime at {base} for its control token ({type(exc).__name__})") from None
    if not isinstance(desc, dict) or not desc.get("available"):
        reason = desc.get("reason") if isinstance(desc, dict) else None
        raise JPrimeControlAuthError(f"J-Prime cannot authenticate control requests: {reason or desc!r}")
    if desc.get("source") == "env":
        raise JPrimeControlAuthError(
            f"J-Prime takes its control token from {desc.get('token_env') or _ENV_CONTROL_TOKEN}; "
            f"give this process the same value")
    raw = str(desc.get("token_file") or "").strip()
    if not raw:
        raise JPrimeControlAuthError(f"J-Prime published no token file: {desc!r}")
    _advertised_token_file[base] = raw
    return Path(raw)


def control_token(base: Optional[str] = None, *, timeout: float = 30.0, refresh: bool = False) -> str:
    """The bearer token for J-Prime's control routes. Blocking (stdlib HTTP
    and a file read). Raises :class:`JPrimeControlAuthError` -- never returns
    an empty token."""
    base = (base or _jprime()).rstrip("/")
    token = (os.environ.get(_ENV_CONTROL_TOKEN) or "").strip()
    if token:
        return token
    raw = (os.environ.get(_ENV_CONTROL_TOKEN_FILE) or "").strip()
    if raw:
        return _read_token_file(Path(raw).expanduser(), advertised=False)
    if refresh:
        _advertised_token_file.pop(base, None)
    return _read_token_file(_discover_token_file(base, timeout), advertised=True)


async def _http(method: str, path: str, *, body: Any = None, data: Optional[bytes] = None,
                headers: Optional[Dict[str, str]] = None, timeout: Optional[float] = None) -> Any:
    """The one client for J-Prime's HTTP surface. Anything but a GET changes
    J-Prime's state and carries the control token (see :func:`control_token`)."""
    base = _jprime()
    url = base + path
    hdrs = dict(headers or {})
    payload = data
    if body is not None:
        payload = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    t = timeout or tt._num(_ENV_HTTP_TIMEOUT, 900.0, 5.0, 86400.0)
    controls = method.upper() != "GET"

    def send(h: Dict[str, str]) -> Any:
        req = urllib.request.Request(url, data=payload, method=method, headers=h)
        with urllib.request.urlopen(req, timeout=t) as r:
            raw = r.read().decode("utf-8", "replace")
        return json.loads(raw) if raw.strip() else {}

    def call() -> Any:
        # A 401 after discovery can mean J-Prime restarted onto a new token
        # file: look again once, then report the refusal as it is. A refused
        # request changed nothing, so sending it again is safe.
        for attempt in (0, 1):
            h = dict(hdrs)
            if controls:
                h["Authorization"] = "Bearer " + control_token(base, timeout=min(t, 30.0),
                                                               refresh=attempt > 0)
            try:
                return send(h)
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")
                if not (controls and e.code == 401 and attempt == 0):
                    raise JPrimeError(e.code, detail) from None
    return await asyncio.to_thread(call)


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

@dataclass
class Cycle:
    run_id: str
    trigger: str
    state: str = "IDLE"
    started_at: float = field(default_factory=time.time)
    model: str = ""
    base_model: str = ""
    run_dir: str = ""
    lease_token: str = ""
    adapter_version: str = ""
    previous_version: str = ""
    detail: Dict[str, Any] = field(default_factory=dict)
    outcome: str = ""
    #: Who started this cycle and whether it reached its verdict untouched.
    #: See :func:`_origin` / :func:`_attest`.
    origin: Dict[str, Any] = field(default_factory=dict)

    def public(self) -> Dict[str, Any]:
        d = dict(self.__dict__)
        d.pop("lease_token", None)
        return d


def _append_history(row: Dict[str, Any]) -> None:
    """The append-only ledger every transition and decision goes to."""
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    with (d / "history.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": time.time(), **row}, default=str) + "\n")


def _record(cycle: Cycle, state: str, **detail: Any) -> None:
    cycle.state = state
    if detail:
        cycle.detail[state.lower()] = detail
    d = state_dir()
    _append_history({"run_id": cycle.run_id, "state": state, **detail})
    tmp = d / "state.json.tmp"
    tmp.write_text(json.dumps(cycle.public(), indent=2, default=str), encoding="utf-8")
    os.replace(tmp, d / "state.json")
    logger.warning("[TrainingHandoff] %s %s %s", cycle.run_id, state,
                   json.dumps(detail, default=str)[:300] if detail else "")


def status() -> Dict[str, Any]:
    try:
        return json.loads((state_dir() / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"state": "IDLE"}


# ---------------------------------------------------------------------------
# The session-end decision: requested, or deferred -- never silent
# ---------------------------------------------------------------------------
#
# A session that ends below the batch threshold starts nothing, and until now
# said so only in its own debug log: from the outside a deferred cycle and a
# broken trigger looked the same. Every ending now leaves one row in THIS
# ledger -- beside the cycles it did or did not start -- naming the session,
# how it ended, the evidence count against the threshold, and why.

def record_session_decision(verdict: Dict[str, Any], *, elapsed_s: Optional[float] = None) -> Dict[str, Any]:
    """Append the organism's end-of-session training decision. Returns the
    row written. NEVER raises -- a ledger that cannot be written is logged,
    and the session still ends."""
    y = verdict.get("yield") or {}
    row: Dict[str, Any] = {
        "run_id": f"session-{verdict.get('session_id') or '?'}",
        "state": "REQUESTED" if verdict.get("fired") else "DEFERRED",
        "session_id": verdict.get("session_id"),
        "stop_reason": verdict.get("stop_reason"),
        "elapsed_s": None if elapsed_s is None else round(float(elapsed_s), 1),
        "reason": verdict.get("reason"),
        "unlearned": y.get("unlearned"),
        "threshold": y.get("threshold"),
        "yield_error": y.get("error"),
    }
    try:
        _append_history(row)
    except Exception:  # noqa: BLE001
        logger.warning("[TrainingHandoff] session decision not recorded: %s", row, exc_info=True)
    logger.warning("[TrainingHandoff] session %s: training %s (%s; landed evidence %s/%s)",
                   row["session_id"], row["state"].lower(), row["reason"],
                   row["unlearned"] if row["unlearned"] is not None else "?",
                   row["threshold"] if row["threshold"] is not None else "?")
    return row


def record_productivity(report: Dict[str, Any], *, session_id: str = "") -> Dict[str, Any]:
    """Append the served adapter's productivity against its incumbent, as of
    this session's end (``adapter_productivity.measure``): the longitudinal
    record of whether training made the organism land more. Returns the row.
    NEVER raises."""
    matched = report.get("matched") or {}
    row: Dict[str, Any] = {
        "run_id": f"session-{session_id or '?'}", "state": "PRODUCTIVITY", "session_id": session_id,
        **{k: report.get(k) for k in ("model", "active", "incumbent", "verdict", "detail",
                                      "rate_ratio", "p_better", "error")},
        "active_window": matched.get("active"), "incumbent_window": matched.get("incumbent"),
    }
    try:
        _append_history(row)
    except Exception:  # noqa: BLE001
        logger.warning("[TrainingHandoff] productivity not recorded: %s", row, exc_info=True)
    logger.warning("[TrainingHandoff] adapter %s vs %s: %s (rate ratio %s, p=%s)", row["active"],
                   row["incumbent"], row["verdict"], row["rate_ratio"], row["p_better"])
    return row


def last_session_decision() -> Optional[Dict[str, Any]]:
    """The most recent REQUESTED / DEFERRED row, or None. NEVER raises."""
    try:
        with (state_dir() / "history.jsonl").open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - (1 << 16)))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("state") in ("REQUESTED", "DEFERRED"):
            return row
    return None


@contextlib.contextmanager
def _single_flight():
    """Non-blocking exclusive lock; yields False when another cycle holds it."""
    from backend.core import portable_fcntl as fcntl
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    fh = open(d / "cycle.lock", "w")  # noqa: SIM115
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        fh.write(str(os.getpid()))
        fh.flush()
        yield True
    finally:
        fh.close()


def cycle_alive() -> bool:
    """Is a cycle running right now? The kernel lock is the truth, never
    state.json: a cycle that crashed leaves a stale state file, but its lock
    dies with it."""
    try:
        with _single_flight() as free:
            return not free
    except Exception:  # noqa: BLE001 -- cannot probe: say "not proven alive"
        return False


# The phases, in order, from taking the card to the last use of the served
# model. Each is bounded by its OWN knob (the one the phase spends), so the
# latest moment a cycle can still hold the lane is derived, never guessed.
_HOLDING = ("LEASING", "TRAINING", "CONVERTING", "PUBLISHING", "RESTORING", "VERIFYING")
#: A job run under :func:`run_exclusive`: it holds the card for its own
#: budget, then the lease is released -- no phases follow it.
_EXCLUSIVE = "EXCLUSIVE"


def _phase_budget_s(state: str, detail: Dict[str, Any]) -> float:
    http = tt._num(_ENV_HTTP_TIMEOUT, 900.0, 5.0, 86400.0)
    if state == _EXCLUSIVE:
        # The job's own budget, then the release that follows it.
        return float(((detail or {}).get("exclusive") or {}).get("timeout_s") or 0.0) + http
    if state == "TRAINING":
        return tt._num(tt._ENV_TRAIN_TIMEOUT, 43200.0, 60.0, 172800.0)
    if state == "CONVERTING":
        return tt._num(_ENV_CONVERT_TIMEOUT, 900.0, 30.0, 7200.0)
    if state == "VERIFYING":
        tasks = int(((detail or {}).get("verifying") or {}).get("tasks")
                    or tt._num(_ENV_SMOKE_N, 6.0, 1.0, 50.0))
        # The candidate's measurement, and -- on rejection -- the restored
        # incumbent's, plus the reject call between them.
        return 2 * tasks * tt._num(_ENV_SMOKE_TIMEOUT, 600.0, 10.0, 7200.0) + http
    return http       # LEASING / PUBLISHING / RESTORING: one J-Prime call each


def _state_entered_at(run_id: str, state: str) -> Optional[float]:
    """When ``run_id`` entered ``state``, from the append-only history."""
    try:
        with (state_dir() / "history.jsonl").open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - (1 << 16)))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("run_id") == run_id and row.get("state") == state:
            return float(row["ts"])
    return None


def occupancy() -> Optional[Dict[str, Any]]:
    """What a live cycle is doing to the served model, for anyone about to
    depend on it. None when no cycle runs. NEVER raises.

    ``holds_lane`` is True from taking the card until the last verification
    request: the lease covers LEASING..PUBLISHING, and RESTORING/VERIFYING
    still use the served model exclusively (and may swap its adapter on a
    rejection). ``release_by`` is the latest moment that can last, summed
    from each remaining phase's own budget -- an upper bound, not a forecast.
    """
    try:
        if not cycle_alive():
            return None
        st = status()
        state = str(st.get("state") or "")
        out: Dict[str, Any] = {"run_id": st.get("run_id"), "state": state,
                               "trigger": st.get("trigger"), "model": st.get("model"),
                               "holds_lane": state in _HOLDING or state == _EXCLUSIVE,
                               "since": None, "release_by": None, "log": _live_log(st),
                               "purpose": ((st.get("detail") or {}).get("exclusive") or {}).get("purpose")}
        if out["holds_lane"]:
            since = _state_entered_at(str(st.get("run_id")), state)
            out["since"] = since
            if since is not None:
                rest = (state,) if state == _EXCLUSIVE else _HOLDING[_HOLDING.index(state):]
                out["release_by"] = since + sum(_phase_budget_s(s, st.get("detail") or {}) for s in rest)
        return out
    except Exception:  # noqa: BLE001
        logger.debug("[TrainingHandoff] occupancy unreadable", exc_info=True)
        return None


def _live_log(st: Dict[str, Any]) -> Optional[str]:
    """The file a live cycle is writing to: the trainer's ``train.log`` in
    its run directory, or an exclusive job's own ``log``. None: no log."""
    excl = ((st.get("detail") or {}).get("exclusive") or {}).get("log")
    if excl:
        return str(excl)
    if st.get("run_dir"):
        p = Path(str(st["run_dir"])) / "train.log"
        return str(p) if p.exists() else None
    return None


def _organism_live() -> Optional[int]:
    try:
        from backend.core.ouroboros.battle_test.singleton_lock import live_incumbent_pid
        from backend.core.ouroboros.cli.thin_client import repo_root
        return live_incumbent_pid(repo_root(), exclude_pid=os.getpid())
    except Exception:  # noqa: BLE001 -- unknown is not "live"; the lease still guards the card
        return None


# ---------------------------------------------------------------------------
# The requester: the organism that asked for this cycle is still ending
# ---------------------------------------------------------------------------
#
# A session asks for a cycle from inside its own teardown, so for the first
# seconds of the cycle the requester still holds the organism lock. The
# exclusivity gate cannot tell "the organism that is handing over the card"
# from "an organism that is using it", and refused every automatic request
# (2026-10-07: handoff-20261007-075127 refused pid 76605 -- its own caller).
#
# So the request is a durable record naming the requester by (pid, kernel
# start time) -- a pid alone can be reused -- and the latest moment its own
# teardown budget lets it live. The cycle waits for exactly that process
# to exit, on its pidfd (an event, not a poll), until that moment. Any OTHER
# live organism is still a refusal, and so is a requester outliving its own
# deadline: a wedged teardown is not a card handed over.

_REQUEST_FILE = "request.json"


def _proc_start_ticks(pid: int) -> Optional[int]:
    """The kernel's start time for ``pid`` (clock ticks since boot), or None
    when no such process is RUNNING. Together with the pid it names ONE process.

    A zombie (exited, not yet reaped by its parent) still has a /proc entry
    with its old start time, but it holds no lock, no card and no lane: it is
    gone in every sense this module asks about."""
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="replace")
        # comm (field 2) may contain spaces and parentheses; fields resume
        # after the LAST ')'. state is field 3 -> index 0; starttime is
        # field 22 -> index 19.
        fields = raw[raw.rindex(")") + 2:].split()
        if fields[0] in ("Z", "X"):
            return None
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def _write_request(trigger: str, requester_pid: int, release_within_s: float) -> Dict[str, Any]:
    rec = {"trigger": trigger, "requester_pid": int(requester_pid),
           "requester_start": _proc_start_ticks(requester_pid),
           "requested_at": time.time(), "release_by": time.time() + max(0.0, float(release_within_s))}
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / (_REQUEST_FILE + ".tmp")
    tmp.write_text(json.dumps(rec), encoding="utf-8")
    os.replace(tmp, d / _REQUEST_FILE)
    return rec


def _request_record() -> Optional[Dict[str, Any]]:
    """The request file as written, whatever its age; None when absent or unreadable."""
    try:
        rec = json.loads((state_dir() / _REQUEST_FILE).read_text(encoding="utf-8"))
        return rec if isinstance(rec, dict) else None
    except (OSError, ValueError):
        return None


def _read_request() -> Optional[Dict[str, Any]]:
    """The pending request, when it is still within its requester's deadline."""
    rec = _request_record()
    try:
        if rec and float(rec["release_by"]) >= time.time() and rec.get("requester_start") is not None:
            return rec
    except (ValueError, KeyError, TypeError):
        pass
    return None


# ---------------------------------------------------------------------------
# Attestation: did this cycle run with no human in it?
# ---------------------------------------------------------------------------
#
# "The loop ran unattended" is a claim about a specific cycle, so the cycle
# states it itself instead of leaving it to be reconstructed from logs
# afterwards. (2026-10-07: the first committed adapter came from a cycle an
# operator relaunched -- trigger "restart:budget-overflow" -- after aborting
# the organism's own request. Only the history file said so.)
#
# The evidence is what started the cycle and what happened on the way:
#   * by "organism": the organism's request record names THIS trigger. It is
#     written by request_cycle() inside the organism, before the launcher
#     runs, so a cycle started from a shell has no such record (or one for a
#     different trigger). The deadline does not matter here -- a requester
#     that already exited still asked.
#   * force: an operator bypassed a gate.
#   * the verdict: only a cycle that reached COMMITTED or ROLLED_BACK on its
#     own decided anything. ABORTED (a signal), REFUSED and FAILED did not.

#: The terminal states in which a cycle decided the served adapter by itself.
VERDICTS = ("COMMITTED", "ROLLED_BACK")


def _origin(trigger: str, *, force: bool) -> Dict[str, Any]:
    rec = _request_record()
    if rec and rec.get("trigger") == trigger:
        return {"by": "organism", "trigger": trigger, "force": force,
                "requester_pid": rec.get("requester_pid"), "requested_at": rec.get("requested_at")}
    return {"by": "operator", "trigger": trigger, "force": force}


def _attest(origin: Dict[str, Any], state: str) -> Dict[str, Any]:
    """``origin`` plus the one derived fact: did this cycle run unattended."""
    out = dict(origin)
    out["unattended"] = bool(origin.get("by") == "organism" and not origin.get("force")
                             and state in VERDICTS)
    return out


def _consume_request() -> None:
    with contextlib.suppress(OSError):
        (state_dir() / _REQUEST_FILE).unlink()


async def _await_exit(pid: int, start: int, timeout_s: float) -> bool:
    """True once the process (pid, start) no longer exists; False at timeout."""
    if _proc_start_ticks(pid) != start:
        return True
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return True
    except (AttributeError, OSError):
        fd = None
    if fd is None:
        # No pidfd on this kernel/interpreter: re-check on the lease's own
        # renewal cadence fraction, never longer than what remains.
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            await asyncio.sleep(min(deadline - time.monotonic(), max(0.05, timeout_s / 100.0)))
            if _proc_start_ticks(pid) != start:
                return True
        return _proc_start_ticks(pid) != start
    try:
        # The pid may have been reused between the check and the open.
        if _proc_start_ticks(pid) != start:
            return True
        loop = asyncio.get_running_loop()
        exited = loop.create_future()
        loop.add_reader(fd, lambda: exited.done() or exited.set_result(True))
        try:
            await asyncio.wait_for(exited, timeout=max(0.0, timeout_s))
            return True
        except asyncio.TimeoutError:
            return _proc_start_ticks(pid) != start
        finally:
            loop.remove_reader(fd)
    finally:
        os.close(fd)


async def _blocking_organism(cycle: Cycle) -> Optional[int]:
    """The pid of a live organism this cycle must not take the card from,
    else None. The requester-in-teardown is waited out, not refused."""
    live = _organism_live()
    req = _read_request()
    if live and req and live == req["requester_pid"] and _proc_start_ticks(live) == req["requester_start"]:
        remaining = float(req["release_by"]) - time.time()
        _record(cycle, "AWAITING_REQUESTER", pid=live, trigger=req.get("trigger"),
                within_s=round(max(0.0, remaining), 1))
        if not await _await_exit(live, int(req["requester_start"]), remaining):
            return live
        live = _organism_live()
    return live


# ---------------------------------------------------------------------------
# Stages
# ---------------------------------------------------------------------------

#: Reactor's contract filter (grpo_pipeline.accepted_output_schemas reads it).
_ENV_OUTPUT_SCHEMAS = "REACTOR_GRPO_OUTPUT_SCHEMAS"


def _training_contracts() -> Dict[str, str]:
    """The env that tells Reactor which prompts are still current: rows whose
    prompt imposed a contract O+V asks for TODAY (providers'
    ``single_file_output_schemas``). Reactor cannot know O+V's policy, so the
    one process that does hands it over -- to preflight and the trainer alike,
    so the gate and the run count the same rows. An explicit env value wins
    (an operator narrowing a run). Empty when the policy cannot be read: the
    trainer then applies no contract filter and says so in its report.

    The policy is the ORGANISM's, not this process's: every organism launcher
    hydrates the production envelope over ``.env`` (which is where the diff
    schema is armed), and this process is not an organism. The envelope is
    applied to a COPY of the environment, with the launcher's own
    operator-wins semantics, and the predicate asked about that copy.

    Also the APPLIER: the reward grades a diff by placing it with O+V's own
    ``diff_apply`` (loaded by path in Reactor's venv), so what training
    rewards as "lands" is exactly what APPLY will accept."""
    out = _diff_applier_contract()
    explicit = os.environ.get(_ENV_OUTPUT_SCHEMAS, "").strip()
    if explicit:
        return {**out, _ENV_OUTPUT_SCHEMAS: explicit}
    try:
        from backend.core.ouroboros.governance.production_envelope import hydrate
        from backend.core.ouroboros.governance.providers import single_file_output_schemas
        organism_env = dict(os.environ)
        hydrate(environ=organism_env)
        return {**out, _ENV_OUTPUT_SCHEMAS: ",".join(single_file_output_schemas(organism_env))}
    except Exception:  # noqa: BLE001
        logger.warning("[TrainingHandoff] output-contract policy unreadable", exc_info=True)
        return out


_ENV_DIFF_APPLIER = "REACTOR_GRPO_DIFF_APPLIER"


def _diff_applier_contract() -> Dict[str, str]:
    """``{REACTOR_GRPO_DIFF_APPLIER: <this checkout's diff_apply.py>}``; an
    explicit operator value wins."""
    explicit = os.environ.get(_ENV_DIFF_APPLIER, "").strip()
    if explicit:
        return {_ENV_DIFF_APPLIER: explicit}
    try:
        from backend.core.ouroboros.governance import diff_apply
        return {_ENV_DIFF_APPLIER: str(Path(diff_apply.__file__).resolve())}
    except Exception:  # noqa: BLE001
        logger.warning("[TrainingHandoff] diff applier unresolvable: the reward cannot grade diffs",
                       exc_info=True)
        return {}


async def _base_model(model: str) -> str:
    """The HF base the served adapter was trained on, from the adapter's OWN
    header (served by J-Prime /api/show). Env override wins. Empty = refuse:
    fine-tuning a different base than the one served breaks the loop."""
    explicit = os.environ.get(_ENV_BASE_MODEL, "").strip()
    if explicit:
        return explicit
    show = await _http("POST", "/api/show", body={"model": model}, timeout=30)
    for a in show.get("adapters") or []:
        url = str(a.get("general.base_model.0.repo_url") or "")
        if "huggingface.co/" in url:
            return url.split("huggingface.co/", 1)[1].strip("/")
    return ""


def _train_argv(run_dir: Path, base: str) -> Optional[List[str]]:
    """The GRPO runner. TRINITY_GRPO_TRAIN_CMD still wins (an operator's
    experiment); otherwise reactor's own runner with the cycle's paths and
    the operator's extra args. The runner owns its memory-derived defaults."""
    explicit = (os.environ.get(tt._ENV_TRAIN_CMD) or "").strip()
    if explicit:
        return shlex.split(explicit)
    root, py = tt._reactor_root(), tt._reactor_python()
    if not root or not py:
        return None
    from backend.core.ouroboros.governance.observability.trajectory_recorder import events_dir
    # The time the trainer may spend STEPPING: this cycle's training timeout
    # less what the run needs around the steps (the calibration child, the
    # rung's model load, saving). The runner fits its step count to it, so a
    # correctly sized but slow window ends with an adapter instead of being
    # killed by the timeout with nothing.
    budget = (tt._num(tt._ENV_TRAIN_TIMEOUT, 43200.0, 60.0, 172800.0)
              - tt._num(_ENV_TIME_RESERVE, 2700.0, 0.0, 86400.0))
    return [py, "-u", str(root / "scripts" / "run_grpo_training.py"), "--model", base,
            "--telemetry-dir", str(events_dir()), "--output-dir", str(run_dir),
            "--json-out", str(run_dir / "train_report.json"),
            "--time-budget-s", str(max(0.0, budget)),
            *shlex.split(os.environ.get(_ENV_TRAIN_ARGS, ""))]


async def _renew_forever(token: str, ttl: float) -> None:
    while True:
        await asyncio.sleep(max(5.0, ttl / 3.0))
        try:
            await _http("POST", "/v1/lease/renew", body={"token": token}, timeout=30)
        except Exception as exc:  # noqa: BLE001 -- the trainer keeps running; J-Prime's
            # admission still measures the card before it ever reloads.
            logger.error("[TrainingHandoff] lease renew failed: %s", exc)


def _verify_response(text: str, row: Dict[str, Any]) -> str:
    """Would O+V ACT on this answer? Decided by O+V's own parsers -- the same
    two its generation loop dispatches through -- never by a looser check.

    A schema-constrained decoder makes even a corrupted model emit JSON that
    *looks* like an envelope; what a broken adapter cannot fake is a
    candidate that survives O+V's validation (envelope rules, AST, no
    placeholders) or a tool call naming a tool O+V has. Returns the accepted
    shape; raises with the parser's own reason otherwise."""
    from backend.core.ouroboros.governance import providers
    calls = providers._parse_tool_call_response(text)
    if calls:
        from backend.core.ouroboros.governance.tool_executor import _L1_MANIFESTS
        unknown = [c.name for c in calls if c.name not in _L1_MANIFESTS and not c.name.startswith("mcp_")]
        if unknown:
            raise ValueError(f"tool call names unknown tool(s) {unknown}")
        return f"tool_calls:{','.join(c.name for c in calls)}"
    from backend.core.ouroboros.governance.op_context import OperationContext
    from backend.core.ouroboros.cli.thin_client import repo_root
    target = str(row.get("file_path") or "")
    ctx = OperationContext.create(target_files=(target,) if target else (),
                                  description=f"post-training verification of {row.get('op_id', '')}")
    src = repo_root() / target if target else None
    try:
        src_hash = hashlib.sha256(src.read_bytes()).hexdigest() if src and src.is_file() else ""
    except OSError:
        src_hash = ""
    res = providers._parse_generation_response(text, "jprime-verify", 0.0, ctx, src_hash,
                                               str(src or ""), repo_root=repo_root())
    if getattr(res, "is_noop", False):
        return "noop"
    return f"candidates:{len(getattr(res, 'candidates', ()) or ())}"


@contextlib.asynccontextmanager
async def evaluation_scope(model: str, *, ttl_s: float):
    """O+V's own client, with J-Prime serving ``model`` reproducibly for the
    duration: no prompt-cache reuse while the scope is open (greedy decoding
    drifts between a cold and a warm cache). The scope is bounded by
    ``ttl_s`` at J-Prime too, so an abandoned one closes itself. Yields the
    client; always closes both."""
    import dataclasses
    from backend.core.ouroboros.governance.evaluation_scope import measuring
    from backend.core.ouroboros.governance.local_inference_director import LocalConfig, LocalPrimeClient
    # The client asks for ``model`` -- the one the scope is opened on. From the
    # environment alone it would ask for JARVIS_LOCAL_MODEL_NAME, so measuring
    # a trial (served under its own name) would score the incumbent instead.
    client = LocalPrimeClient(dataclasses.replace(LocalConfig.from_env(), model_name=model))
    await _http("POST", f"/v1/models/{model}/evaluation", body={"on": True, "ttl_s": ttl_s}, timeout=30)
    try:
        # A measurement names no cap of its own, so the client caps it by the
        # served window, and this process may not have asked what that is yet.
        try:
            from backend.core.ouroboros.governance.candidate_generator import prime_local_lane_budget
            await prime_local_lane_budget()
        except Exception as exc:  # noqa: BLE001 -- the client warns if it has no window
            logger.warning("[Training] could not read the served window for this measurement: %s", exc)
        # A measurement through O+V's own parser must not teach O+V: no
        # lesson, capability evidence or trajectory row comes out of it.
        with measuring(f"evaluation:{model}"):
            yield client
    finally:
        with contextlib.suppress(Exception):
            if hasattr(client, "aclose"):
                await client.aclose()
        with contextlib.suppress(Exception):
            await _http("POST", f"/v1/models/{model}/evaluation", body={"on": False}, timeout=30)


class MeasurementRefused(RuntimeError):
    """The engine answered a measured request with an error, not a
    completion, and did not recover within the request's budget. Nothing was
    measured. Every engine error counts, whatever its status: a refusal (503
    for a pinned model), J-Prime's own crash (a bare 500) and llama.cpp
    failing on corrupt weights all arrive as HTTP errors, and a measurement
    cannot tell them apart. Scored as the model's answer, they give every arm
    the same zero, so a comparison "reproduces" and a candidate "wins" on
    the engine's say-so (2026-10-31: 503 on every task, then 500 on every
    task)."""


@dataclass(frozen=True)
class MeasuredReply:
    """A measured answer and why the engine stopped it."""

    text: str
    finish_reason: str = ""
    output_tokens: int = 0

    @property
    def cut(self) -> bool:
        return self.finish_reason == "length"


async def measured_completion(client: Any, prompt: str, *, timeout_s: float) -> MeasuredReply:
    """One greedy completion for a measurement, inside ONE budget of
    ``timeout_s``. An engine error that names when to come back
    (``Retry-After``) is waited out while the budget allows; any other, or one
    the budget cannot outlast, raises :class:`MeasurementRefused`. A timeout
    is the model's own outcome: it was generating."""
    from backend.core.ouroboros.governance.local_inference_director import LocalEngineError
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        try:
            res = await asyncio.wait_for(client.complete(
                system="", user=prompt, prompt_tokens=max(1, len(prompt) // 4), temperature=0.0),
                timeout=max(0.0, deadline - loop.time()))
            return MeasuredReply(getattr(res, "text", "") or getattr(res, "content", ""),
                                 str(getattr(res, "finish_reason", "") or ""),
                                 int(getattr(res, "output_tokens", 0) or 0))
        except LocalEngineError as exc:
            wait = exc.retry_after_s
            if wait is None or loop.time() + wait >= deadline:
                raise MeasurementRefused(f"engine answered HTTP {exc.status}, not a completion: "
                                         f"{exc.engine_message[:200]}") from exc
            logger.info("[Training] engine refused a measured request; retrying in %.0fs: %s",
                        wait, exc.engine_message[:160])
            await asyncio.sleep(wait)


async def _smoke(model: str, rows: List[Dict[str, Any]]) -> Tuple[int, List[str]]:
    """How many real tasks the SERVED model answers in a form O+V would act
    on (judged by O+V's own parsers, :func:`_verify_response`), through O+V's
    own client, constraint ladder and transport.

    Greedy decoding (temperature 0): the score is a property of the weights,
    not of a sample, so the incumbent and the candidate are compared on the
    same footing and a restored adapter reproduces its baseline exactly.
    Returns (accepted, per-task notes). Raises :class:`MeasurementRefused`
    when the engine answered a task with an error: an unmeasured task is no
    score. A candidate whose weights crash the engine is therefore never
    shipped (verification cannot run, so it is rolled back)."""
    notes: List[str] = []
    accepted = 0
    timeout = tt._num(_ENV_SMOKE_TIMEOUT, 600.0, 10.0, 7200.0)
    async with evaluation_scope(model, ttl_s=timeout * max(1, len(rows)) + 60) as client:
        for i, row in enumerate(rows):
            prompt = row["prompt"]
            try:
                reply = await measured_completion(client, prompt, timeout_s=timeout)
                if reply.cut:
                    notes.append(f"{i}:FAIL:output_cut_at_token_limit")
                    continue
                notes.append(f"{i}:ok:{_verify_response(reply.text, row)}")
                accepted += 1
            except MeasurementRefused:
                raise
            except Exception as exc:  # noqa: BLE001
                notes.append(f"{i}:FAIL:{type(exc).__name__}:{str(exc)[:160]}")
    return accepted, notes


_ENV_VERIFY_TOLERANCE = "JARVIS_TRAINING_VERIFY_TOLERANCE"


def _required(baseline: int) -> int:
    """Tasks a candidate must pass: the incumbent's score less the operator's
    tolerance (default 0 -- no regression), and never zero: a model that
    answers nothing O+V can use is not shipped whatever the baseline."""
    tol = int(tt._num(_ENV_VERIFY_TOLERANCE, 0.0, 0.0, 1000.0))
    return max(1, baseline - tol)


def _smoke_rows(n: int) -> List[Dict[str, Any]]:
    """Real tasks, newest first: rows whose candidate LANDED (git-proven),
    else the newest genuine rows. A fine-tune that cannot answer the work O+V
    actually does is not shipped. Carries the target file so the candidate
    parser can judge the answer against the real source."""
    from backend.core.ouroboros.governance.observability.landing_provenance import read_labels
    from backend.core.ouroboros.governance.observability.trajectory_recorder import events_dir
    landed = {eid for eid, lab in read_labels()[0].items() if lab.get("landed") and lab.get("surviving")}
    picked: List[Dict[str, Any]] = []
    fallback: List[Dict[str, Any]] = []
    seen: set = set()
    for f in sorted(events_dir().glob("experience_*.jsonl"), reverse=True):
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            prompt = str(row.get("user_input") or "")
            if not prompt or prompt in seen:
                continue
            seen.add(prompt)
            meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            item = {"prompt": prompt, "file_path": meta.get("file_path", ""), "op_id": meta.get("op_id", "")}
            (picked if row.get("event_id") in landed else fallback).append(item)
        if len(picked) >= n:
            break
    return (picked + fallback)[:n]


# ---------------------------------------------------------------------------
# Yield: is there enough NEW, unlearned evidence to be worth a cycle?
# ---------------------------------------------------------------------------

_ENV_MIN_BATCH = "JARVIS_MIN_TRAINING_BATCH"


def min_training_batch() -> int:
    return int(tt._num(_ENV_MIN_BATCH, 15.0, 1.0, 1_000_000.0))


async def _trained_through(model: str) -> Tuple[float, str]:
    """When the ACTIVE adapter's evidence ends, from J-Prime's own records.

    A version this loop published carries ``source.trained_through`` (the
    newest landing it learned from). One that predates the registry (origin,
    e.g. the Ollama-built adapter) is bounded by its weight file's mtime:
    nothing committed after the file was written can have trained it.
    No adapter at all -> 0 (every landing is unlearned)."""
    # The decision is shared with the cockpit (served_identity), so the
    # adapter training counts against is the adapter the operator is shown.
    from backend.core.ouroboros.governance.served_identity import adapter_provenance
    versions = await _http("GET", f"/v1/adapters/{model}", timeout=30)
    show = await _http("POST", "/api/show", body={"model": model}, timeout=30)
    prov = adapter_provenance(versions, show.get("adapters"))   # raises when unknowable
    return float(prov.trained_through or 0.0), prov.source


async def training_yield(model: Optional[str] = None) -> Dict[str, Any]:
    """Count landed-and-surviving commits newer than what the active adapter
    learned. Git is the clock (each label's commit time); J-Prime says where
    the served adapter's evidence ends. NEVER raises -- an unanswerable yield
    is reported with ``error`` and treated as "not met" by the callers."""
    model = model or _model()
    out: Dict[str, Any] = {"model": model, "threshold": min_training_batch()}
    try:
        from backend.core.ouroboros.governance.observability.landing_provenance import (
            label_landings, read_labels, surviving_commit_times)
        await label_landings()                      # current with git before counting
        labels, _, _ = read_labels()
        commits = await surviving_commit_times(labels)
        through, source = await _trained_through(model)
        newer = sorted(t for t in commits.values() if t > through)
        out.update({"unlearned": len(newer), "landed_total": len(commits), "trained_through": through,
                    "trained_through_source": source, "newest_unlearned": newer[-1] if newer else None})
        out["met"] = len(newer) >= out["threshold"]
    except Exception as exc:  # noqa: BLE001
        out.update({"met": False, "error": f"{type(exc).__name__}: {exc}"[:300]})
    return out


# ---------------------------------------------------------------------------
# The cycle
# ---------------------------------------------------------------------------

async def run_cycle(*, trigger: str = "manual", force: bool = False,
                    deploy_gguf: Optional[Path] = None) -> Dict[str, Any]:
    """One exclusive cycle. ``deploy_gguf`` skips training and runs an
    existing adapter through the SAME publish/verify/reject tail. ``force``
    bypasses the yield threshold (never the other gates). Returns the cycle
    record. NEVER raises (except CancelledError, after the lease is released)."""
    cycle = Cycle(run_id=time.strftime("handoff-%Y%m%d-%H%M%S"), trigger=trigger, model=_model())
    async with _exclusive(cycle, force=force) as held:
        if not held:
            return {"run_id": cycle.run_id, "state": "REFUSED", "outcome": "another cycle is running"}
        if deploy_gguf is not None:
            return await _deploy_only(cycle, Path(deploy_gguf))
        return await _run(cycle, force=force)


@contextlib.asynccontextmanager
async def _exclusive(cycle: Cycle, *, force: bool = False):
    """The envelope every holder of the card runs in: a cycle, or a job under
    :func:`run_exclusive`. Yields False when another holder has it.

    * one at a time (the kernel lock);
    * who started it, read before anything can consume the request;
    * stopped from outside (a signal, a supervisor) -> ABORTED is recorded, so
      the state file never claims a phase nothing is running; the child's
      process group was already reaped by the cancelled ``tt._run``;
    * every exit path gives the card back and restores serving.
    """
    with _single_flight() as mine:
        if not mine:
            yield False
            return
        cycle.origin = _origin(cycle.trigger, force=force)
        try:
            yield True
        except asyncio.CancelledError:
            cycle.outcome = f"aborted in {cycle.state}"
            cycle.origin = _attest(cycle.origin, "ABORTED")
            with contextlib.suppress(Exception):
                _record(cycle, "ABORTED", outcome=cycle.outcome, origin=cycle.origin)
            raise
        finally:
            _consume_request()
            if cycle.lease_token:
                with contextlib.suppress(Exception):
                    await asyncio.shield(_http("POST", "/v1/lease/release",
                                               body={"token": cycle.lease_token}))
                    cycle.lease_token = ""


async def run_exclusive(argv: List[str], *, purpose: str, timeout_s: float, trigger: str = "manual",
                        log_path: Optional[Path] = None) -> Dict[str, Any]:
    """Run ``argv`` holding the card exclusively: J-Prime drains and VERIFIES
    the VRAM free, the lease is renewed while the job runs, the job runs in its
    own process group (reaped on timeout or a stop: SIGTERM, grace, SIGKILL),
    and the card goes back on every exit path. The same machinery a training
    cycle uses, for anything else that needs the GPU -- a profiler, a
    calibration, a benchmark -- so no such job ever leases the card by hand.
    O+V's boot guard sees it as holding the lane until ``timeout_s`` (+ the
    release) has passed. NEVER raises (except CancelledError, after the
    release)."""
    cycle = Cycle(run_id=time.strftime("exclusive-%Y%m%d-%H%M%S"), trigger=trigger, model=_model())
    async with _exclusive(cycle) as held:
        if not held:
            return {"run_id": cycle.run_id, "state": "REFUSED", "outcome": "another holder has the card"}
        failed = await _lease(cycle, purpose)
        if failed:
            return failed
        _record(cycle, _EXCLUSIVE, argv=list(argv), purpose=purpose, timeout_s=float(timeout_s),
                log=str(log_path) if log_path else None)
        renew = asyncio.create_task(_renew_forever(cycle.lease_token,
                                                   tt._num(_ENV_LEASE_TTL, 900.0, 60.0, 86400.0)))
        try:
            rc, out = await tt._run(list(argv), timeout_s=float(timeout_s), log_path=log_path)
        finally:
            renew.cancel()
        return await _finish(cycle, "COMPLETED" if rc == 0 else "FAILED", f"rc={rc}", tail=out[-800:])


async def _finish(cycle: Cycle, state: str, outcome: str, **detail: Any) -> Dict[str, Any]:
    cycle.outcome = outcome
    cycle.origin = _attest(cycle.origin, state)
    _record(cycle, state, outcome=outcome, origin=cycle.origin, **detail)
    return cycle.public()


def _verification_rows() -> List[Dict[str, Any]]:
    return _smoke_rows(int(tt._num(_ENV_SMOKE_N, 6.0, 1.0, 50.0)))


_ENV_HOLDOUT = "REACTOR_GRPO_HOLDOUT_PATH"


def _write_holdout(run_dir: Path, rows: List[Dict[str, Any]]) -> Dict[str, str]:
    """Hold the verification tasks out of training. The tasks are chosen
    BEFORE the run and listed for Reactor's one row reader (preflight, dataset
    and trainer alike): every row of their ops, and their exact prompts, never
    reach the trainer. A task the adapter trained on cannot tell learning from
    remembering. Returns the env contract that names the file."""
    path = run_dir / "holdout.json"
    data = {"op_ids": sorted({str(r.get("op_id")) for r in rows if r.get("op_id")}),
            "prompt_sha256": sorted({hashlib.sha256(str(r["prompt"]).encode("utf-8")).hexdigest()
                                     for r in rows if r.get("prompt")})}
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return {_ENV_HOLDOUT: str(path)}


async def _baseline(cycle: Cycle, rows: List[Dict[str, Any]]
                    ) -> Tuple[int, Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """The incumbent measured BEFORE the card is taken, on the same tasks
    the candidate will face: its format score on the verification rows, and
    its held-out benchmark run (:func:`_capability_baseline`). Returns
    ``(accepted, heldout_run, refused)``; ``refused`` is the finished
    (REFUSED) cycle record when the incumbent could not be measured -- an
    incumbent the engine would not run has no score, and a bar lowered by
    refusals is no bar."""
    try:
        accepted, notes = await _smoke(cycle.model, rows) if rows else (0, [])
    except MeasurementRefused as exc:
        return 0, None, await _finish(cycle, "REFUSED", f"the incumbent could not be measured: {exc}")
    _record(cycle, "BASELINE", tasks=len(rows), accepted=accepted, notes=notes)
    try:
        heldout = await _capability_baseline(cycle)
    except Exception as exc:  # noqa: BLE001 -- no bar, no activation: refuse before training
        return accepted, None, await _finish(cycle, "REFUSED", f"the incumbent's held-out run failed: {exc}")
    if heldout is None:
        return accepted, None, await _finish(
            cycle, "REFUSED", "no frozen held-out task set: a candidate cannot be shown to beat the "
            "incumbent without one -- build it (python3 -m backend.core.ouroboros.governance."
            "observability.heldout_benchmark build)")
    return accepted, heldout, None


async def _capability_baseline(cycle: Cycle) -> Optional[Dict[str, Any]]:
    """The incumbent's held-out run on the current task set: a recorded run
    of the SAME adapter on the SAME set when one exists, else measured now.
    None when there is no task set."""
    from backend.core.ouroboros.governance.observability import heldout_benchmark as hb
    from backend.core.ouroboros.governance.served_identity import resolve as served_identity
    taskset = hb.current_taskset()
    if taskset is None:
        return None
    header, _tasks = hb.load_taskset(taskset)
    ident = await asyncio.to_thread(served_identity, base=_jprime(), model=cycle.model)
    version = str(((ident or {}).get("adapter") or {}).get("version") or "")
    arm = hb.ARM_ADAPTER if version else hb.ARM_CONTROL
    recorded = [r for r in hb.latest_runs(header["fingerprint"])
                if r.get("arm") == arm and str(r.get("adapter") or "") == version
                and r.get("model") == cycle.model]
    if recorded:
        _record(cycle, "BASELINE", heldout=f"recorded run of {version or 'no adapter'}")
        return recorded[0]
    _record(cycle, "BASELINE", heldout=f"measuring {version or 'no adapter'} on {taskset.name}")
    return await hb.run(taskset, arm=arm, expect_version=version, model=cycle.model, within_cycle=True)


async def _lease(cycle: Cycle, purpose: str) -> Optional[Dict[str, Any]]:
    """Take the card from J-Prime and verify it on this side too. Returns
    None on success, else the finished (FAILED) cycle record."""
    live = _organism_live()
    if live:
        return await _finish(cycle, "REFUSED", f"organism pid {live} started before the card was taken")
    _record(cycle, "LEASING")
    ttl = tt._num(_ENV_LEASE_TTL, 900.0, 60.0, 86400.0)
    try:
        got = await _http("POST", "/v1/lease/acquire", body={
            "holder": f"training-handoff:{cycle.run_id}@{socket.gethostname()}",
            "purpose": purpose, "ttl_s": ttl})
    except Exception as exc:  # noqa: BLE001
        return await _finish(cycle, "FAILED", f"lease refused: {exc}")
    cycle.lease_token = got["token"]
    need = int(tt._num(tt._ENV_FREE_MIB, 24000.0, 0.0, 1_000_000.0))
    free = await tt._gpu_free_mib()
    _record(cycle, "LEASING", freed_mib=got.get("freed_mib"), gpu_free_mib=free, need_mib=need)
    if free is not None and free < need:
        return await _finish(cycle, "FAILED", f"card not free after lease: {free} MiB < {need}")
    return None


async def _run(cycle: Cycle, *, force: bool) -> Dict[str, Any]:
    live = await _blocking_organism(cycle)
    if live:
        return await _finish(cycle, "REFUSED", f"organism pid {live} is running; a cycle needs the card")
    if not cycle.model:
        return await _finish(cycle, "REFUSED", "JARVIS_LOCAL_MODEL_NAME is unset")

    # 1. Labels from git truth, then the yield: is there enough NEW evidence?
    _record(cycle, "LABELING")
    y = await training_yield(cycle.model)
    cycle.detail["labeling"] = {"yield": y}
    if not y.get("met") and not force:
        return await _finish(cycle, "REFUSED", "below_training_batch", yield_=y)

    # 2. The verification tasks, chosen first so the corpus can be built
    # without them, then the trainer's own corpus gate on that corpus.
    rows = _verification_rows()
    if not rows:
        return await _finish(cycle, "REFUSED", "no verification tasks available")
    run_dir = runs_dir() / cycle.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    cycle.run_dir = str(run_dir)
    contracts = {**_training_contracts(), **_write_holdout(run_dir, rows)}
    _record(cycle, "PREFLIGHT", output_schemas=contracts.get(_ENV_OUTPUT_SCHEMAS))
    pre = tt._preflight_cmd()
    if not pre:
        return await _finish(cycle, "REFUSED", "preflight command unresolved")
    rc, out = await tt._run(pre, timeout_s=tt._num(tt._ENV_PREFLIGHT_TIMEOUT, 300.0, 10.0, 3600.0),
                            env=contracts)
    if rc == 2:
        return await _finish(cycle, "REFUSED", "corpus_not_trainable", tail=out[-600:])
    if rc != 0:
        return await _finish(cycle, "FAILED", f"preflight rc={rc}", tail=out[-600:])

    try:
        cycle.base_model = await _base_model(cycle.model)
    except Exception as exc:  # noqa: BLE001
        return await _finish(cycle, "FAILED", f"cannot read served model provenance: {exc}")
    if not cycle.base_model:
        return await _finish(cycle, "REFUSED",
                             f"the served {cycle.model} names no HF base; set {_ENV_BASE_MODEL}")
    argv = _train_argv(run_dir, cycle.base_model)
    if not argv:
        return await _finish(cycle, "REFUSED", "train command unresolved")

    # 3. The bar, measured on the incumbent while it still serves.
    baseline, heldout, failed = await _baseline(cycle, rows)
    if failed:
        return failed

    # 4. Exclusive handoff of the card, verified on both sides.
    failed = await _lease(cycle, f"GRPO fine-tune of {cycle.model}")
    if failed:
        return failed

    # 4. Train, renewing the lease for as long as the trainer runs.
    _record(cycle, "TRAINING", argv=argv)
    renew = asyncio.create_task(_renew_forever(cycle.lease_token, tt._num(_ENV_LEASE_TTL, 900.0, 60.0, 86400.0)))
    try:
        # The trainer's output is the only record of its per-step metrics
        # (rewards, clipped ratio, grad norms). It streams to train.log as
        # it is written: watchable for the hours the run takes, and kept
        # when a timeout reaps the trainer. Without it a "successful" cycle
        # cannot show whether the policy loss contributed or only the
        # router's auxiliary loss did.
        rc, out = await tt._run(argv, timeout_s=tt._num(tt._ENV_TRAIN_TIMEOUT, 43200.0, 60.0, 172800.0),
                                cwd=tt._reactor_root(), log_path=run_dir / "train.log", env=contracts)
    finally:
        renew.cancel()
    report: Dict[str, Any] = {}
    with contextlib.suppress(OSError, ValueError):
        report = json.loads((run_dir / "train_report.json").read_text(encoding="utf-8"))
    if rc != 0:
        state = "REFUSED" if rc == 2 else "FAILED"
        return await _finish(cycle, state, f"trainer rc={rc}", refused=report.get("refused"),
                             tail=out[-800:])
    if not (run_dir / "adapter_model.safetensors").is_file():
        return await _finish(cycle, "FAILED", "trainer exited 0 but saved no adapter", tail=out[-800:])

    # 5. PEFT -> GGUF, through reactor's converter (by path: no torch import).
    _record(cycle, "CONVERTING")
    gguf = run_dir / "adapter.gguf"
    conv = [tt._reactor_python() or "python3",
            str(tt._reactor_root() / "reactor_core" / "quantization" / "adapter_gguf.py"),
            str(run_dir), str(gguf)]
    rc, out = await tt._run(conv, timeout_s=tt._num(_ENV_CONVERT_TIMEOUT, 900.0, 30.0, 7200.0))
    if rc != 0 or not gguf.is_file():
        return await _finish(cycle, "FAILED", f"conversion rc={rc}", tail=out[-600:])

    source = {"run_id": cycle.run_id, "base": cycle.base_model,
              "steps": (report.get("result") or {}).get("global_step"),
              # The newest landing this corpus held: the yield's next cutoff.
              "trained_through": y.get("newest_unlearned") or y.get("trained_through"),
              # The served version carries who started the cycle that made it.
              "origin": cycle.origin}
    return await _publish_and_verify(cycle, gguf, source, rows, baseline, heldout,
                                     train=_train_summary(report))


async def _deploy_only(cycle: Cycle, gguf: Path) -> Dict[str, Any]:
    """An adapter produced elsewhere enters service through EXACTLY the gates a
    trained one does: exclusive lease, registry validation, restore, O+V's
    own verification, reject-and-restore on failure."""
    live = await _blocking_organism(cycle)
    if live:
        return await _finish(cycle, "REFUSED", f"organism pid {live} is running; a deploy needs the card")
    if not cycle.model:
        return await _finish(cycle, "REFUSED", "JARVIS_LOCAL_MODEL_NAME is unset")
    if not gguf.is_file():
        return await _finish(cycle, "FAILED", f"no adapter at {gguf}")
    rows = _verification_rows()
    if not rows:
        return await _finish(cycle, "REFUSED", "no verification tasks available")
    baseline, heldout, failed = await _baseline(cycle, rows)
    if failed:
        return failed
    source = {"run_id": cycle.run_id, "deployed_from": str(gguf), "origin": cycle.origin}
    with contextlib.suppress(Exception):
        # The registry checks the adapter's base by name; a converted file
        # usually records it, and the served model's provenance names it too.
        source["base"] = await _base_model(cycle.model)
    failed = await _lease(cycle, f"adapter deploy to {cycle.model}")
    if failed:
        return failed
    return await _publish_and_verify(cycle, gguf, source, rows, baseline, heldout)


async def _publish_and_verify(cycle: Cycle, gguf: Path, source: Dict[str, Any],
                              rows: List[Dict[str, Any]], baseline: int,
                              heldout_baseline: Dict[str, Any], **detail: Any) -> Dict[str, Any]:
    """The shared tail, entered holding the lease (report item #8).

    publish -> a TRIAL, served only under its trial name; the model keeps
    serving the incumbent throughout -> restore the card with the trial loaded
    -> measure the trial under its own name -> activate it WITH the evidence,
    or reject it. The incumbent never stops being what the model serves until
    the evidence says otherwise, so a crash anywhere in here leaves it serving
    (J-Prime abandons an unfinished trial at boot).

    The gate (:func:`_activation_verdict`): no regression in the format a
    response must have for O+V to act on it, AND a held-out benchmark verdict
    of ``better`` -- the candidate must BEAT the incumbent on human-made tasks
    it never trained on. A tie is not a win."""
    _record(cycle, "PUBLISHING", gguf_bytes=gguf.stat().st_size)
    data = gguf.read_bytes()
    try:
        pub = await _http("POST", f"/v1/adapters/{cycle.model}/publish", data=data, headers={
            "X-Adapter-SHA256": hashlib.sha256(data).hexdigest(),
            "X-Adapter-Source": json.dumps(source, default=str),
            "Content-Type": "application/octet-stream"})
    except Exception as exc:  # noqa: BLE001 -- refused at the registry: nothing went live
        return await _finish(cycle, "FAILED", f"publish refused: {exc}", **detail)
    cycle.adapter_version = str(pub.get("version") or "")
    cycle.previous_version = str(pub.get("active") or "")
    trial = str(pub.get("evaluate_as") or "")
    if not cycle.adapter_version or not trial:
        return await _finish(cycle, "FAILED", f"J-Prime published no trial: {pub!r}"[:300], **detail)

    # Give the card back with the TRIAL loaded; the model's own name is
    # untouched and loads on demand as the incumbent.
    _record(cycle, "RESTORING", version=cycle.adapter_version, trial=trial)
    try:
        restored = await _http("POST", "/v1/lease/release",
                               body={"token": cycle.lease_token, "restore_models": [trial]})
        cycle.lease_token = ""
    except Exception as exc:  # noqa: BLE001 -- the exclusive envelope retries the release
        return await _reject(cycle, rows, f"the lease release failed: {exc}",
                             verdict=_verdict(len(rows), baseline, None), **detail)

    _record(cycle, "VERIFYING", restore=restored, baseline=baseline, tasks=len(rows), trial=trial)
    if restored.get("failed"):
        return await _reject(cycle, rows, f"failed to load: {restored['failed']}",
                             verdict=_verdict(len(rows), baseline, None), **detail)
    try:
        accepted, notes = await _smoke(trial, rows)
    except MeasurementRefused as exc:       # unverified is never shipped
        return await _reject(cycle, rows, f"verification could not run: {exc}",
                             verdict=_verdict(len(rows), baseline, None), **detail)
    fmt = _verdict(len(rows), baseline, accepted)
    need = _required(baseline)
    if accepted < need:
        return await _reject(cycle, rows, f"format {accepted}/{len(rows)} below the incumbent's "
                             f"{baseline}/{len(rows)} (need {need}): "
                             f"{'; '.join(n for n in notes if ':FAIL:' in n)[:240]}",
                             smoke=notes, verdict=fmt, **detail)
    try:
        cap = await _capability(cycle, trial, heldout_baseline)
    except Exception as exc:  # noqa: BLE001 -- no verdict, no activation
        return await _reject(cycle, rows, f"the held-out comparison failed: {exc}", smoke=notes,
                             verdict=fmt, **detail)
    if cap.get("verdict") != "better":
        return await _reject(cycle, rows, f"held-out verdict {cap.get('verdict')!r}: "
                             f"{cap.get('wins')} wins, {cap.get('losses')} losses, "
                             f"{cap.get('ties')} ties (p_better={cap.get('p_better')}) -- "
                             "a candidate must beat the incumbent, and a tie is not a win",
                             smoke=notes, verdict=fmt, heldout=cap, **detail)
    evidence = {"format": fmt, "heldout": {k: cap.get(k) for k in (
        "verdict", "tasks", "wins", "losses", "ties", "p_better", "alpha", "mean_gain_delta")},
        "run_id": cycle.run_id}
    try:
        act = await _http("POST", f"/v1/adapters/{cycle.model}/activate",
                          body={"version": cycle.adapter_version, "verification": evidence})
    except Exception as exc:  # noqa: BLE001 -- not activated: the incumbent still serves
        return await _reject(cycle, rows, f"activation refused: {exc}", smoke=notes, verdict=fmt,
                             heldout=cap, **detail)
    return await _finish(cycle, "COMMITTED", f"{cycle.model} now serves {cycle.adapter_version} "
                         f"({accepted}/{len(rows)} vs incumbent {baseline}/{len(rows)}; held-out better, "
                         f"{cap.get('wins')}-{cap.get('losses')}, p={cap.get('p_better')})",
                         smoke=notes, verdict=fmt, heldout=cap, activated=act, **detail)


async def _capability(cycle: Cycle, trial: str, incumbent: Dict[str, Any]) -> Dict[str, Any]:
    """The trial's held-out run against the incumbent's, paired, on the same
    task set, leaving out every task whose target file the training corpus
    shows (:func:`heldout_benchmark.exposed_tasks`)."""
    from backend.core.ouroboros.governance.observability import heldout_benchmark as hb
    from backend.core.ouroboros.governance.observability.trajectory_recorder import events_dir
    taskset = Path(str(incumbent.get("taskset") or "")) if incumbent.get("taskset") else hb.current_taskset()
    if taskset is None or not taskset.is_file():
        raise RuntimeError("the incumbent's task set is gone")
    run = await hb.run(taskset, arm=hb.ARM_ADAPTER, expect_version=cycle.adapter_version,
                       model=trial, within_cycle=True)
    _header, tasks = hb.load_taskset(taskset)
    lines: List[str] = []
    for f in sorted(events_dir().glob("experience_*.jsonl")):
        with contextlib.suppress(OSError):
            lines.extend(ln for ln in f.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip())
    return hb.compare(run, incumbent, exclude=hb.exposed_tasks(tasks, lines))


async def _reject(cycle: Cycle, rows: List[Dict[str, Any]], reason: str, **detail: Any) -> Dict[str, Any]:
    """The trial is refused: its weights deleted, its record kept. The model
    never served it, so there is nothing to restore and nothing to re-measure
    -- the incumbent is what it was. A reject J-Prime cannot take leaves the
    trial to its boot reconciler, which abandons it."""
    try:
        rej = await _http("POST", f"/v1/adapters/{cycle.model}/reject",
                          body={"version": cycle.adapter_version, "reason": reason})
    except Exception as exc:  # noqa: BLE001
        rej = {"error": f"{type(exc).__name__}: {exc}"[:300]}
    return await _finish(cycle, "ROLLED_BACK",
                         f"{cycle.adapter_version} rejected ({reason[:200]}); {cycle.model} still serves "
                         f"{rej.get('active') or cycle.previous_version}, untouched",
                         rejected=rej, incumbent_untouched=True, tasks=len(rows), **detail)


def _verdict(tasks: int, incumbent: int, candidate: Optional[int]) -> Dict[str, Any]:
    """A cycle's verification as numbers (``candidate`` None: never loaded, or never measured)."""
    return {"tasks": int(tasks), "incumbent": int(incumbent),
            "candidate": None if candidate is None else int(candidate)}


def _ok_count(notes: Any) -> Optional[int]:
    return sum(1 for n in notes if ":ok:" in str(n)) if isinstance(notes, list) else None


def last_cycle_delta(*, tail_bytes: int = 1 << 20) -> Optional[Dict[str, Any]]:
    """The newest finished training cycle's verdict, for every surface that
    shows what the last cycle did: ``{run_id, state, version, tasks,
    incumbent, candidate, ts}``. ``state`` is COMMITTED or ROLLED_BACK; an
    exclusive GPU job is not a training cycle. Rows written before the
    verdict was recorded as numbers are read from their own BASELINE row and
    smoke notes. None when no cycle has finished. NEVER raises."""
    try:
        path = state_dir() / "history.jsonl"
        with path.open("rb") as fh:
            fh.seek(max(0, path.stat().st_size - max(4096, int(tail_bytes))))
            rows = []
            for raw in fh.read().decode("utf-8", "replace").splitlines():
                try:
                    rows.append(json.loads(raw))
                except ValueError:
                    continue                       # the first line may be cut by the seek
        last = next((r for r in reversed(rows)
                     if r.get("state") in ("COMMITTED", "ROLLED_BACK")
                     and str(r.get("run_id") or "").startswith("handoff-")), None)
        if last is None:
            return None
        v = dict(last.get("verdict") or {})
        if not v:
            notes = last.get("smoke") if last["state"] == "COMMITTED" else last.get("smoke_new")
            base = next((r for r in rows if r.get("run_id") == last["run_id"]
                         and r.get("state") == "BASELINE"), {})
            v = {"tasks": base.get("tasks") or (len(notes) if isinstance(notes, list) else None),
                 "incumbent": base.get("accepted"), "candidate": _ok_count(notes)}
        version = next((r.get("version") for r in reversed(rows) if r.get("run_id") == last["run_id"]
                        and r.get("state") == "RESTORING"), "") or ""
        return {"run_id": last["run_id"], "state": last["state"], "version": version,
                "ts": last.get("ts"), **v}
    except Exception:  # noqa: BLE001
        logger.debug("[TrainingHandoff] last cycle unreadable", exc_info=True)
        return None


def _train_summary(report: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("refused", "corpus", "training_prompts", "ladder", "result", "output_dir")
    return {k: report.get(k) for k in keep if k in report}


# ---------------------------------------------------------------------------
# Requesting a cycle (from the organism) -- detached, never in its teardown
# ---------------------------------------------------------------------------

def request_timeout_s() -> float:
    """Bound on starting a detached cycle. ONE reader: the request uses it,
    and the organism's shutdown deadline adds exactly this for the hook."""
    return tt._num("JARVIS_TRAINING_HANDOFF_REQUEST_TIMEOUT_S", 180.0, 10.0, 1800.0)


def request_cycle(*, trigger: str, requester_pid: Optional[int] = None,
                  release_within_s: Optional[float] = None) -> Dict[str, Any]:
    """Start a cycle that outlives the caller. Returns at once. NEVER raises.

    ``JARVIS_TRAINING_HANDOFF_LAUNCH_CMD`` declares how (on this host:
    Task Scheduler via scripts/windows/start_detached_wsl.ps1, so the WSL VM
    stays up for the hours a 30B cycle takes). ``{trigger}`` is substituted.

    An organism asking from its own teardown names itself
    (``requester_pid``) and the most its teardown may still take
    (``release_within_s``); the cycle waits for exactly that process to exit
    instead of refusing it. See :func:`_blocking_organism`.
    """
    cmd = (os.environ.get(_ENV_LAUNCHER, "") or "").strip()
    if not cmd:
        return {"requested": False, "reason": f"{_ENV_LAUNCHER} is unset"}
    if cycle_alive():
        return {"requested": False, "reason": f"a cycle is in progress ({status().get('state')})"}
    import subprocess
    try:
        if requester_pid is not None:
            _write_request(trigger, requester_pid,
                           request_timeout_s() if release_within_s is None else release_within_s)
        argv = [p.replace("{trigger}", trigger) for p in shlex.split(cmd)]
        log = state_dir() / "launch.log"
        state_dir().mkdir(parents=True, exist_ok=True)
        with open(log, "ab") as sink:
            proc = subprocess.run(argv, stdout=sink, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                  timeout=request_timeout_s())
        return {"requested": proc.returncode == 0, "rc": proc.returncode, "log": str(log)}
    except Exception as exc:  # noqa: BLE001
        return {"requested": False, "reason": repr(exc)}


async def _until_signalled(coro: Any) -> Optional[Dict[str, Any]]:
    """Run a cycle so that SIGTERM / SIGINT / SIGHUP STOP it gracefully.

    Without this, SIGTERM -- what a Task Scheduler stop or a plain ``kill``
    sends -- ended the process at once: no ``finally``, so the lease stayed
    held until its TTL, and the trainer (its own process group, by design)
    kept the card. A signal now cancels the cycle; cancellation reaps the
    trainer's group, records ABORTED, and releases the lease. Returns the
    cycle record, or None when it was stopped.
    """
    import signal as _signal
    loop = asyncio.get_running_loop()
    task = asyncio.ensure_future(coro)
    for sig in (_signal.SIGTERM, _signal.SIGINT, _signal.SIGHUP):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, task.cancel)
    try:
        return await task
    except asyncio.CancelledError:
        return None


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="training_handoff")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run one cycle in the foreground")
    r.add_argument("--trigger", default="manual")
    r.add_argument("--force", action="store_true", help="bypass the yield threshold (never the other gates)")
    d = sub.add_parser("deploy", help="put an existing adapter GGUF through publish/verify/reject")
    d.add_argument("--gguf", required=True)
    d.add_argument("--trigger", default="deploy")
    sub.add_parser("yield", help="how much unlearned landed evidence has accumulated")
    q = sub.add_parser("request", help="start a detached cycle")
    q.add_argument("--trigger", default="manual")
    x = sub.add_parser("exclusive", help="run a command holding the GPU exclusively (lease, renew, "
                                         "release on every exit)")
    x.add_argument("--purpose", required=True)
    x.add_argument("--timeout-s", type=float, required=True)
    x.add_argument("--log", default="", help="the job's output, streamed to this file")
    x.add_argument("--trigger", default="manual")
    x.add_argument("job", nargs=argparse.REMAINDER, help="-- the command")
    sub.add_parser("status")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # The organism's own configuration (model pin, J-Prime URL, the roadmap
    # secret the provenance ledger is MAC'd with), through the canonical loader.
    from backend.core.env_bootstrap import load_env_once
    load_env_once()
    if args.cmd == "status":
        print(json.dumps({**status(), "last_session_decision": last_session_decision()},
                         indent=2, default=str))
        return 0
    if args.cmd == "request":
        out = request_cycle(trigger=args.trigger)
        print(json.dumps(out))
        return 0 if out.get("requested") else 1
    if args.cmd == "yield":
        print(json.dumps(asyncio.run(training_yield()), indent=2, default=str))
        return 0
    if args.cmd == "exclusive":
        job = args.job[1:] if args.job[:1] == ["--"] else list(args.job)
        if not job:
            ap.error("exclusive: give the command after --")
        coro = run_exclusive(job, purpose=args.purpose, timeout_s=args.timeout_s, trigger=args.trigger,
                             log_path=Path(args.log) if args.log else None)
    elif args.cmd == "deploy":
        coro = run_cycle(trigger=args.trigger, deploy_gguf=Path(args.gguf))
    else:
        coro = run_cycle(trigger=args.trigger, force=args.force)
    res = asyncio.run(_until_signalled(coro))
    if res is None:
        print(json.dumps({"state": "ABORTED"}))
        return 1
    print(json.dumps(res, indent=2, default=str))
    return 0 if res.get("state") in ("COMMITTED", "REFUSED", "COMPLETED") else 1


if __name__ == "__main__":
    raise SystemExit(main())

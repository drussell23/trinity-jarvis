"""link_presence -- what the Body/Engine link is doing, readable by OTHER processes.

``LinkSessionLoop`` (``link_session``) knows whether the link is up, but only
inside the ``ov link`` process that runs it. The supervisor, which decides
whether this host is a Mac alone or a Mac Body with an Engine behind it
(``backend.core.host_topology``), is a different process. So each link process
publishes its state here, one small JSON file per process, rewritten
atomically on every state transition:

    <project>/.jarvis/link_presence/<pid>.json
      {"pid", "process_start", "node_id", "session_id", "side": "client"|"server",
       "peer_host", "peer_node", "state", "reason", "since"}

and readers decide whether to believe it:

* the process must be alive (``kill(pid, 0)``) AND be the same process that
  wrote the file (its start time, when ``psutil`` can read it) -- a pid reused
  by an unrelated process is a stale record, not a link;
* ``state`` must be a connected one. A parked or disconnected link is the
  absence of an Engine, whatever the file is called.

A SIGKILLed link process leaves its file behind; that is exactly the "stale
link session" case, and it reads as stale because the pid is dead. Files whose
process is gone are reported, never trusted, and removed by the next publisher
on the same host.

NEVER raises out of a read; a publisher that cannot write logs once and keeps
the link running (presence is advisory -- the link's own behaviour never
depends on it).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional

logger = logging.getLogger("Ouroboros.LinkPresence")

PRESENCE_SCHEMA = "link_presence.1"

#: States in which a link is carrying traffic. ``resuming`` is included
#: because the SERVER side of ``LinkSessionLoop`` never leaves it once a Body
#: has said hello (``on_hello`` transitions to RESUMING and nothing later
#: moves the server to ACTIVE) -- it is the Engine's steady connected state.
CONNECTED_STATES = ("active", "resuming")


def presence_dir() -> Path:
    root = Path(os.environ.get("JARVIS_PROJECT_ROOT", ".") or ".")
    return root / ".jarvis" / "link_presence"


def _process_start(pid: int) -> Optional[float]:
    try:
        import psutil  # optional
        return float(psutil.Process(pid).create_time())
    except Exception:  # noqa: BLE001
        return None


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True            # exists, owned by someone else
    except OSError:
        return False


@dataclass(frozen=True)
class Presence:
    pid: int
    node_id: str
    session_id: str
    side: str
    peer_host: str
    peer_node: str
    state: str
    reason: str
    since: float
    process_start: Optional[float]
    path: str
    alive: bool

    @property
    def connected(self) -> bool:
        return self.alive and self.state in CONNECTED_STATES

    @property
    def stale(self) -> bool:
        return not self.alive


class PresencePublisher:
    """Writes this process's link state. Wire it as the loop's ``on_state``."""

    def __init__(self, *, side: str, directory: Optional[Path] = None) -> None:
        self.side = side
        self.dir = directory or presence_dir()
        self.pid = os.getpid()
        self.start = _process_start(self.pid)
        self._warned = False
        self._sweep()

    @property
    def path(self) -> Path:
        return self.dir / f"{self.pid}.json"

    def _sweep(self) -> None:
        """Remove records of dead link processes (they would only ever read stale)."""
        for p in read_presences(self.dir):
            if p.stale:
                try:
                    Path(p.path).unlink()
                except OSError:
                    pass

    def on_state(self, loop: Any, state: Any, reason: str = "") -> None:
        cfg = getattr(loop, "config", None)
        self.publish(
            state=str(getattr(state, "value", state)), reason=reason,
            node_id=str(getattr(cfg, "node_id", "") or ""),
            session_id=str(getattr(cfg, "session_id", "") or ""),
            peer_host=str(getattr(cfg, "peer_host", "") or ""),
            peer_node=str(getattr(loop, "peer_node", "") or ""))

    def publish(self, *, state: str, reason: str = "", node_id: str = "", session_id: str = "",
                peer_host: str = "", peer_node: str = "") -> None:
        doc = {"schema": PRESENCE_SCHEMA, "pid": self.pid, "process_start": self.start, "side": self.side,
               "node_id": node_id, "session_id": session_id, "peer_host": peer_host, "peer_node": peer_node,
               "state": state, "reason": reason, "since": time.time()}
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(self.dir), prefix=".p.", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
            os.replace(tmp, self.path)
        except OSError as exc:
            if not self._warned:
                self._warned = True
                logger.warning("[LinkPresence] cannot publish link state (%s); topology will read no link", exc)

    def clear(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass


def read_presences(directory: Optional[Path] = None) -> List[Presence]:
    """Every published link record, judged. NEVER raises."""
    d = directory or presence_dir()
    out: List[Presence] = []
    try:
        files = sorted(d.glob("*.json"))
    except OSError:
        return out
    for f in files:
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
            pid = int(doc.get("pid") or 0)
            alive = _alive(pid)
            recorded = doc.get("process_start")
            if alive and recorded is not None:
                now_start = _process_start(pid)
                if now_start is not None and abs(now_start - float(recorded)) > 2.0:
                    alive = False      # the pid was reused by another process
            out.append(Presence(
                pid=pid, node_id=str(doc.get("node_id") or ""), session_id=str(doc.get("session_id") or ""),
                side=str(doc.get("side") or ""), peer_host=str(doc.get("peer_host") or ""),
                peer_node=str(doc.get("peer_node") or ""), state=str(doc.get("state") or ""),
                reason=str(doc.get("reason") or ""), since=float(doc.get("since") or 0.0),
                process_start=float(recorded) if recorded is not None else None, path=str(f), alive=alive))
        except Exception:  # noqa: BLE001 -- a torn or foreign file is not a link
            continue
    return out


def signature(directory: Optional[Path] = None) -> str:
    """Cheap change detector: names and mtimes of the records. NEVER raises."""
    d = directory or presence_dir()
    try:
        return "|".join(f"{p.name}:{p.stat().st_mtime_ns}" for p in sorted(d.glob("*.json")))
    except OSError:
        return ""


__all__ = ["CONNECTED_STATES", "Presence", "PresencePublisher", "presence_dir", "read_presences", "signature"]

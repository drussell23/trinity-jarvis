"""The only process that holds a MAVLink link. Runs apart from Trinity.

    python -m backend.mavsim.bridge run --endpoint udpin:127.0.0.1:14540
    python -m backend.mavsim.bridge provision --endpoint udpin:127.0.0.1:14540
    python -m backend.mavsim.bridge review
    python -m backend.mavsim.bridge approve <proposal-id>

It writes telemetry for the planner, and uploads a mission only after a human
approved that exact content and it passes the envelope again on fresh telemetry.
Starting a mission, arming and taking off are left to the operator's own tools.

Every byte leaves through :func:`send_guarded`, whose allowlist has no command
message, so this file cannot emit ARM or TAKEOFF. The link is always signed, and
unsigned traffic is dropped. Key handling follows the MAVLink guide: the key is
never logged, and SETUP_SIGNING is only sent during ``provision``, on loopback.

Plain blocking code in its own process. This is mission plumbing, not a control
loop: the autopilot flies, and a stall here costs a late upload, nothing more.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any, Dict, FrozenSet, Mapping, Optional

os.environ["MAVLINK20"] = "1"

from pymavlink import mavutil  # noqa: E402

from backend.mavsim.contract import (  # noqa: E402
    TELEMETRY_FILE,
    UPLOADED_DIR,
    Envelope,
    approval_path,
    is_approved,
    pending_proposals,
    proposal_digest,
    proposal_path,
    read_telemetry,
    spool_dir,
    validate_proposal,
    write_json_atomic,
)

logger = logging.getLogger("mavsim.bridge")

_M = mavutil.mavlink
_LOOPBACK = ("127.0.0.1", "localhost", "::1")
_KEY_BYTES = 32

#: Everything the bridge may ever transmit. COMMAND_LONG and COMMAND_INT are
#: absent, and they are how ARM and TAKEOFF commands are sent.
OUTBOUND_ALLOWED: FrozenSet[int] = frozenset({
    _M.MAVLINK_MSG_ID_HEARTBEAT,
    _M.MAVLINK_MSG_ID_MISSION_COUNT,
    _M.MAVLINK_MSG_ID_MISSION_ITEM_INT,
    _M.MAVLINK_MSG_ID_MISSION_ACK,
})
#: The only mission item this bridge will write.
WAYPOINT_COMMAND = _M.MAV_CMD_NAV_WAYPOINT


class OutboundRefused(RuntimeError):
    """Something tried to send a message outside the allowlist."""


def require_loopback(endpoint: str) -> None:
    """Simulator only. There is no flag to widen this: real aircraft are a
    separate decision, with a separate review."""
    host = endpoint.split(":")[1] if endpoint.count(":") >= 2 else ""
    if host not in _LOOPBACK:
        raise SystemExit(f"refusing non-loopback endpoint {endpoint!r}: this bridge is simulator-only")


def load_key(path: Path) -> bytes:
    """The 32-byte link key. Refuses one that other users could read."""
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise SystemExit(f"{path} must not be readable by others (mode {mode:o})")
    key = path.read_bytes()
    if len(key) != _KEY_BYTES:
        raise SystemExit(f"{path} must hold exactly {_KEY_BYTES} bytes")
    return key


def create_key(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(os.urandom(_KEY_BYTES))


def _refuse_unsigned(_link: Any, _msg_id: int) -> bool:
    return False


def connect(endpoint: str, key: bytes) -> Any:
    require_loopback(endpoint)
    link = mavutil.mavlink_connection(
        endpoint, source_system=250, source_component=_M.MAV_COMP_ID_MISSIONPLANNER)
    link.setup_signing(key, sign_outgoing=True, allow_unsigned_callback=_refuse_unsigned)
    return link


def send_guarded(link: Any, message: Any) -> None:
    """The single way out. Checked by message id and, for mission items, by command."""
    msg_id = message.get_msgId()
    if msg_id not in OUTBOUND_ALLOWED:
        raise OutboundRefused(f"message id {msg_id} is not allowed outbound")
    if msg_id == _M.MAVLINK_MSG_ID_MISSION_ITEM_INT and message.command != WAYPOINT_COMMAND:
        raise OutboundRefused(f"mission command {message.command} is not allowed")
    link.mav.send(message)


def _heartbeat(link: Any) -> None:
    send_guarded(link, link.mav.heartbeat_encode(
        _M.MAV_TYPE_GCS, _M.MAV_AUTOPILOT_INVALID, 0, 0, _M.MAV_STATE_ACTIVE))


def _snapshot(state: Dict[str, Any], message: Any, now: float) -> bool:
    """Fold one inbound message into the snapshot. True if it changed anything."""
    kind = message.get_type()
    if kind == "HEARTBEAT" and message.autopilot != _M.MAV_AUTOPILOT_INVALID:
        state["armed"] = bool(message.base_mode & _M.MAV_MODE_FLAG_SAFETY_ARMED)
        state["system_status"] = int(message.system_status)
    elif kind == "GLOBAL_POSITION_INT":
        state.update(lat=message.lat / 1e7, lon=message.lon / 1e7,
                     relative_alt_m=message.relative_alt / 1000.0, received_at=now)
    elif kind == "SYS_STATUS":
        state["battery_pct"] = int(message.battery_remaining)
    elif kind == "GPS_RAW_INT":
        state.update(gps_fix=int(message.fix_type), satellites=int(message.satellites_visible))
    else:
        return False
    return True


def upload_mission(link: Any, waypoints: Any, *, target_system: int, timeout_s: float = 10.0) -> bool:
    """The MAVLink mission protocol. Uploads a mission; does not start it."""
    send_guarded(link, link.mav.mission_count_encode(
        target_system, _M.MAV_COMP_ID_AUTOPILOT1, len(waypoints), _M.MAV_MISSION_TYPE_MISSION))
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        reply = link.recv_match(
            type=["MISSION_REQUEST_INT", "MISSION_REQUEST", "MISSION_ACK"], blocking=True, timeout=1)
        if reply is None:
            continue
        if reply.get_type() == "MISSION_ACK":
            accepted = reply.type == _M.MAV_MISSION_ACCEPTED
            logger.info("mission ack type=%s", reply.type)
            return accepted
        seq = int(reply.seq)
        if not 0 <= seq < len(waypoints):
            logger.warning("vehicle asked for item %s of %s", seq, len(waypoints))
            return False
        point = waypoints[seq]
        send_guarded(link, link.mav.mission_item_int_encode(
            target_system, _M.MAV_COMP_ID_AUTOPILOT1, seq,
            _M.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT, WAYPOINT_COMMAND,
            0, 1, 0, 2.0, 0, float("nan"),
            int(point["lat"] * 1e7), int(point["lon"] * 1e7), float(point["alt_m"]),
            _M.MAV_MISSION_TYPE_MISSION))
    logger.warning("mission upload timed out")
    return False


def run(args: argparse.Namespace) -> None:
    spool = spool_dir()
    envelope = Envelope.load(spool)
    link = connect(args.endpoint, load_key(Path(args.key)))
    state: Dict[str, Any] = dict(read_telemetry(spool) or {})
    state.pop("received_at", None)
    target: Optional[int] = None
    next_beat = next_scan = 0.0
    logger.info("bridge up on %s", args.endpoint)
    while True:
        now_mono = time.monotonic()
        if now_mono >= next_beat:
            _heartbeat(link)
            next_beat = now_mono + 1.0
        message = link.recv_match(blocking=True, timeout=0.2)
        if message is not None and message.get_type() != "BAD_DATA":
            target = target or message.get_srcSystem()
            if _snapshot(state, message, time.time()) and "received_at" in state:
                write_json_atomic(spool / TELEMETRY_FILE, state)
        if now_mono >= next_scan and target is not None:
            next_scan = now_mono + 1.0
            _upload_approved(link, spool, envelope, state, target)


def _upload_approved(link: Any, spool: Path, envelope: Envelope,
                     state: Mapping[str, Any], target: int) -> None:
    for proposal_id, proposal in pending_proposals(spool):
        if not is_approved(spool, proposal_id, proposal):
            continue
        reasons = validate_proposal(proposal, state, envelope, now=time.time())
        if reasons:
            logger.warning("approved proposal %s held: %s", proposal_id, reasons)
            continue
        uploaded = upload_mission(link, proposal["waypoints"], target_system=target)
        logger.info("proposal %s upload=%s", proposal_id, uploaded)
        if uploaded:
            done = spool / UPLOADED_DIR
            done.mkdir(parents=True, exist_ok=True)
            os.replace(proposal_path(spool, proposal_id), done / f"{proposal_id}.json")
            approval_path(spool, proposal_id).unlink(missing_ok=True)


def provision(args: argparse.Namespace) -> None:
    """Hand the key to the simulator, once, over loopback. SETUP_SIGNING is not
    in the allowlist because nothing else may ever send it."""
    require_loopback(args.endpoint)
    key = load_key(Path(args.key))
    link = mavutil.mavlink_connection(
        args.endpoint, source_system=250, source_component=_M.MAV_COMP_ID_MISSIONPLANNER)
    _heartbeat_unsigned = link.mav.heartbeat_encode(
        _M.MAV_TYPE_GCS, _M.MAV_AUTOPILOT_INVALID, 0, 0, _M.MAV_STATE_ACTIVE)
    link.mav.send(_heartbeat_unsigned)
    beat = link.wait_heartbeat(timeout=args.timeout)
    if beat is None:
        raise SystemExit("no heartbeat from the simulator")
    stamp = int((time.time() - 1420070400) * 100000)
    link.mav.setup_signing_send(link.target_system, link.target_component, key, stamp)
    print(f"sent SETUP_SIGNING to system {link.target_system}")


def review(_args: argparse.Namespace) -> None:
    spool = spool_dir()
    envelope = Envelope.load(spool)
    for proposal_id, proposal in pending_proposals(spool):
        reasons = validate_proposal(proposal, read_telemetry(spool), envelope, now=time.time())
        print(json.dumps({"id": proposal_id, "approved": is_approved(spool, proposal_id, proposal),
                          "problems": reasons, "proposal": proposal}, indent=2))


def approve(args: argparse.Namespace) -> None:
    """Done by a person at a terminal. The planner has no tool for this."""
    if not sys.stdin.isatty():
        raise SystemExit("approve needs a person at a terminal")
    spool = spool_dir()
    proposal = json.loads(proposal_path(spool, args.proposal_id).read_text())
    print(json.dumps(proposal, indent=2))
    if input(f"Upload this mission to the simulator? Type {args.proposal_id} to confirm: ").strip() != args.proposal_id:
        raise SystemExit("not approved")
    approval_path(spool, args.proposal_id).write_text(proposal_digest(proposal))
    print("approved")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="Simulator-only MAVLink bridge")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, handler in (("run", run), ("provision", provision)):
        sub = commands.add_parser(name)
        sub.add_argument("--endpoint", default="udpin:127.0.0.1:14540")
        sub.add_argument("--key", default=os.environ.get("MAVSIM_KEY_FILE", ""), required=not os.environ.get("MAVSIM_KEY_FILE"))
        sub.add_argument("--timeout", type=float, default=30.0)
        sub.set_defaults(handler=handler)
    commands.add_parser("review").set_defaults(handler=review)
    sub = commands.add_parser("approve")
    sub.add_argument("proposal_id")
    sub.set_defaults(handler=approve)
    args = parser.parse_args()
    args.handler(args)


if __name__ == "__main__":
    main()

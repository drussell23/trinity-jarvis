"""Trinity plans; only the bridge holds the link; only waypoints can leave it."""
from __future__ import annotations

import ast
import json
import math
import stat
from pathlib import Path

import pytest

from backend.mavsim import contract as c
from backend.mavsim import planner_mcp

NOW = 1_800_000_000.0
PKG = Path(c.__file__).parent
ENVELOPE = c.Envelope(center_lat=47.0, center_lon=8.0, radius_m=500, min_alt_m=10, max_alt_m=60)
GOOD = {"lat": 47.001, "lon": 8.001, "alt_m": 30}
FRESH = {"lat": 47.0, "lon": 8.0, "armed": False, "received_at": NOW - 1}

_NETWORK_MODULES = {"socket", "ssl", "asyncio", "pymavlink", "subprocess", "http", "urllib"}


def _imports(path: Path) -> set:
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    return found


@pytest.mark.parametrize("name", ["contract.py", "planner_mcp.py"])
def test_trinity_side_cannot_reach_a_socket_or_mavlink(name):
    assert not _imports(PKG / name) & _NETWORK_MODULES


def test_the_planner_does_not_import_the_bridge():
    assert "backend.mavsim.bridge" not in (PKG / "planner_mcp.py").read_text()


def test_nothing_in_governance_imports_the_bridge():
    governance = Path(c.__file__).parents[1] / "core" / "ouroboros" / "governance"
    offenders = [p.name for p in governance.rglob("*.py")
                 if "mavsim.bridge" in p.read_text(errors="ignore") or "pymavlink" in p.read_text(errors="ignore")]
    assert not offenders


def test_the_planner_offers_only_read_and_propose():
    tools = planner_mcp.handle({"method": "tools/list"})["tools"]
    assert {t["name"] for t in tools} == {"read_telemetry", "propose_mission"}


# --------------------------------------------------------------------------
# The mission check
# --------------------------------------------------------------------------


def _check(waypoints, telemetry=FRESH, **extra):
    return c.validate_proposal({"id": "a", "waypoints": waypoints, **extra}, telemetry, ENVELOPE, now=NOW)


def test_a_good_mission_passes():
    assert _check([GOOD]) == []


@pytest.mark.parametrize("point,why", [
    ({"lat": 48.0, "lon": 8.0, "alt_m": 30}, "geofence"),
    ({**GOOD, "alt_m": 500}, "altitude"),
    ({**GOOD, "alt_m": 1}, "altitude"),
    ({**GOOD, "lat": 91}, "impossible"),
    ({**GOOD, "lat": math.nan}, "finite"),
    ({**GOOD, "lon": "8"}, "finite"),
    ({**GOOD, "lat": True}, "finite"),
    ({**GOOD, "command": 22}, "exactly"),
    ({"lat": 47.0, "lon": 8.0}, "exactly"),
    ("WAYPOINT", "exactly"),
])
def test_a_bad_waypoint_is_refused(point, why):
    assert any(why in r for r in _check([point]))


def test_empty_and_oversized_missions_are_refused():
    assert _check([]) and _check("x") and _check([GOOD] * 33)


def test_a_proposal_cannot_add_a_field():
    assert any("unknown fields" in r for r in _check([GOOD], command="ARM"))


@pytest.mark.parametrize("telemetry,state", [
    (None, "unknown"),
    ({}, "unknown"),
    ({"lat": 47.0, "lon": 8.0}, "unknown"),
    ({**FRESH, "received_at": NOW - 60}, "stale"),
    ({**FRESH, "received_at": NOW + 60}, "stale"),
])
def test_only_fresh_telemetry_satisfies_the_check(telemetry, state):
    assert any(state in r for r in _check([GOOD], telemetry))


@pytest.mark.parametrize("armed", [True, None, "no"])
def test_a_vehicle_not_known_to_be_disarmed_is_refused(armed):
    assert any("disarmed" in r for r in _check([GOOD], {**FRESH, "armed": armed}))


# --------------------------------------------------------------------------
# Approval
# --------------------------------------------------------------------------


def test_editing_a_proposal_voids_its_approval(tmp_path):
    proposal = {"id": "abc", "waypoints": [GOOD]}
    c.write_json_atomic(c.proposal_path(tmp_path, "abc"), proposal)
    c.approval_path(tmp_path, "abc").write_text(c.proposal_digest(proposal))
    assert c.is_approved(tmp_path, "abc", proposal)
    assert not c.is_approved(tmp_path, "abc", {**proposal, "waypoints": [{**GOOD, "alt_m": 50}]})


@pytest.mark.parametrize("bad", ["../../etc/passwd", "A B", "", "x" * 60])
def test_a_proposal_id_cannot_escape_the_spool(tmp_path, bad):
    with pytest.raises(ValueError):
        c.proposal_path(tmp_path, bad)


def test_the_planner_writes_a_proposal_but_never_an_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("MAVSIM_SPOOL_DIR", str(tmp_path))
    (tmp_path / c.ENVELOPE_FILE).write_text(json.dumps({
        "center_lat": 47.0, "center_lon": 8.0, "radius_m": 500, "min_alt_m": 10, "max_alt_m": 60}))
    c.write_json_atomic(tmp_path / c.TELEMETRY_FILE, {**FRESH, "received_at": __import__("time").time()})
    out = planner_mcp.handle({"method": "tools/call", "params": {
        "name": "propose_mission", "arguments": {"waypoints": [GOOD]}}})
    assert json.loads(out["content"][0]["text"])["accepted"] is True
    assert list((tmp_path / c.PROPOSALS_DIR).glob("*.json"))
    assert not list((tmp_path / c.PROPOSALS_DIR).glob("*.approved"))


def test_the_planner_explains_a_refusal(tmp_path, monkeypatch):
    monkeypatch.setenv("MAVSIM_SPOOL_DIR", str(tmp_path))
    (tmp_path / c.ENVELOPE_FILE).write_text(json.dumps({
        "center_lat": 47.0, "center_lon": 8.0, "radius_m": 500, "min_alt_m": 10, "max_alt_m": 60}))
    out = planner_mcp.handle({"method": "tools/call", "params": {
        "name": "propose_mission", "arguments": {"waypoints": [GOOD]}}})
    assert not out["isError"]
    assert json.loads(out["content"][0]["text"])["reasons"]


# --------------------------------------------------------------------------
# The bridge, where pymavlink is installed
# --------------------------------------------------------------------------


@pytest.fixture
def bridge():
    pytest.importorskip("pymavlink")
    from backend.mavsim import bridge as module
    return module


class _Link:
    def __init__(self):
        from pymavlink import mavutil
        self.sent = []
        self.m = mavutil.mavlink

        class _Sink:
            @staticmethod
            def write(_buf):
                return None
        self.mav = self.m.MAVLink(_Sink(), srcSystem=250, srcComponent=190)
        self._real_send, self.mav.send = self.mav.send, self.sent.append


@pytest.mark.parametrize("attr,args", [
    ("command_long_encode", (1, 1, 400, 0, 1, 0, 0, 0, 0, 0, 0)),    # ARM
    ("command_long_encode", (1, 1, 22, 0, 0, 0, 0, 0, 0, 0, 10)),    # TAKEOFF
    ("command_int_encode", (1, 1, 6, 22, 0, 0, 0, 0, 0, 0, 0, 0, 10)),
    ("set_mode_encode", (1, 1, 1)),
    ("setup_signing_encode", (1, 1, bytes(32), 1)),
    ("manual_control_encode", (1, 0, 0, 500, 0, 0)),
])
def test_commands_cannot_leave_the_bridge(bridge, attr, args):
    link = _Link()
    with pytest.raises(bridge.OutboundRefused):
        bridge.send_guarded(link, getattr(link.mav, attr)(*args))
    assert not link.sent


def test_a_takeoff_cannot_ride_in_a_mission_item(bridge):
    link = _Link()
    item = link.mav.mission_item_int_encode(
        1, 1, 0, 6, link.m.MAV_CMD_NAV_TAKEOFF, 0, 1, 0, 0, 0, 0, 0, 0, 30.0, 0)
    with pytest.raises(bridge.OutboundRefused):
        bridge.send_guarded(link, item)
    assert not link.sent


def test_waypoints_and_protocol_messages_do_leave(bridge):
    link = _Link()
    bridge.send_guarded(link, link.mav.mission_item_int_encode(
        1, 1, 0, 6, bridge.WAYPOINT_COMMAND, 0, 1, 0, 2, 0, 0, 0, 0, 30.0, 0))
    bridge.send_guarded(link, link.mav.mission_count_encode(1, 1, 1, 0))
    assert len(link.sent) == 2


@pytest.mark.parametrize("endpoint", ["udpin:0.0.0.0:14540", "udpout:10.0.0.5:14550", "tcp:example.com:5760", "/dev/ttyUSB0"])
def test_only_loopback_endpoints_are_allowed(bridge, endpoint):
    with pytest.raises(SystemExit):
        bridge.require_loopback(endpoint)


def test_loopback_is_allowed(bridge):
    bridge.require_loopback("udpin:127.0.0.1:14540")


def test_a_world_readable_key_is_refused(bridge, tmp_path):
    key = tmp_path / "k"
    key.write_bytes(bytes(32))
    key.chmod(0o644)
    with pytest.raises(SystemExit):
        bridge.load_key(key)
    key.chmod(0o600)
    assert stat.S_IMODE(key.stat().st_mode) == 0o600 and len(bridge.load_key(key)) == 32


def test_a_short_key_is_refused(bridge, tmp_path):
    key = tmp_path / "k"
    key.write_bytes(bytes(8))
    key.chmod(0o600)
    with pytest.raises(SystemExit):
        bridge.load_key(key)


def test_unsigned_traffic_is_refused(bridge):
    assert bridge._refuse_unsigned(None, 0) is False

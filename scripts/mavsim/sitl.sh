#!/usr/bin/env bash
# PX4 SITL plus Trinity's signed, simulator-only MAVLink bridge.
#
#   scripts/mavsim/sitl.sh up       start the simulator, provision the key, run the bridge
#   scripts/mavsim/sitl.sh status
#   scripts/mavsim/sitl.sh down     stop the bridge and the simulator
#
# Review and approve what the planner proposes:
#   scripts/mavsim/sitl.sh review
#   scripts/mavsim/sitl.sh approve <proposal-id>
#
# See docs/architecture/MAVLINK_SITL_BRIDGE.md.
set -euo pipefail

IMAGE="jonasvautherin/px4-gazebo-headless@sha256:30294e70e768c0ec2952479c44a54dbec760d48913579e9af7a94e49f73c2ef4"
NAME="trinity-px4-sitl"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
if [ -z "${MAVSIM_STATE_DIR:-}" ]; then
  . "$ROOT/scripts/lib/state_dirs.sh"
  jarvis_state_dirs --ensure JARVIS_DATA_DIR
fi
STATE="${MAVSIM_STATE_DIR:-$JARVIS_DATA_DIR/mavsim}"
ENDPOINT="udpin:127.0.0.1:14540"
export MAVSIM_SPOOL_DIR="$STATE/spool"
export MAVSIM_KEY_FILE="$STATE/link.key"
VENV="$STATE/venv"
PIDFILE="$STATE/bridge.pid"

bridge() { (cd "$ROOT" && "$VENV/bin/python" -m backend.mavsim.bridge "$@"); }

prepare() {
  mkdir -p "$MAVSIM_SPOOL_DIR"
  chmod 700 "$STATE"
  [ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
  "$VENV/bin/pip" install -q -r "$ROOT/requirements-mavsim.txt"
  if [ ! -f "$MAVSIM_KEY_FILE" ]; then
    (umask 077; head -c 32 /dev/urandom >"$MAVSIM_KEY_FILE")
  fi
  # The operator's limits, not the planner's. Around PX4's default SITL home.
  if [ ! -f "$MAVSIM_SPOOL_DIR/envelope.json" ]; then
    cat >"$MAVSIM_SPOOL_DIR/envelope.json" <<'JSON'
{"center_lat": 47.397971, "center_lon": 8.546164, "radius_m": 500,
 "min_alt_m": 10, "max_alt_m": 60, "max_waypoints": 32, "max_telemetry_age_s": 5}
JSON
  fi
}

up() {
  prepare
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  # PX4 sends to host.docker.internal:14540; only the reply port is published.
  docker run -d --name "$NAME" --cap-drop ALL --security-opt no-new-privileges \
    -p 127.0.0.1:14580:14580/udp "$IMAGE" host.docker.internal >/dev/null
  echo "simulator starting"
  sleep 30
  bridge provision --endpoint "$ENDPOINT" --timeout 60
  sleep 2
  nohup "$VENV/bin/python" -c "import runpy,sys,os; os.chdir('$ROOT'); sys.path.insert(0,'$ROOT'); sys.argv=['bridge','run','--endpoint','$ENDPOINT']; runpy.run_module('backend.mavsim.bridge',run_name='__main__')" \
    >>"$STATE/bridge.log" 2>&1 </dev/null &
  echo $! >"$PIDFILE"
  python3 "$ROOT/scripts/mcp/add_server.py" "$ROOT/.jarvis/mcp.yaml" mavsim "$(python3 - "$ROOT" "$MAVSIM_SPOOL_DIR" <<'PY'
import json, sys
root, spool = sys.argv[1:3]
print(json.dumps({
    "transport": "stdio",
    "command": [sys.executable, "-m", "backend.mavsim.planner_mcp"],
    "env": {"MAVSIM_SPOOL_DIR": spool, "PYTHONPATH": root},
    "untrusted_telemetry": True,
    "allowed_tools": ["read_telemetry", "propose_mission"],
    "air_gap_from": ["gods_eye_view"],
    "max_data_age_s": 5,
}))
PY
)"
  echo "bridge up, pid $(cat "$PIDFILE"), log $STATE/bridge.log"
}

down() {
  if [ -f "$PIDFILE" ]; then
    kill "$(cat "$PIDFILE")" 2>/dev/null || true
    rm -f "$PIDFILE"
  fi
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  echo stopped
}

case "${1:-}" in
  up) up ;;
  down) down ;;
  review) prepare >/dev/null; bridge review ;;
  approve) shift; bridge approve "$@" ;;
  status)
    docker ps --filter "name=^$NAME$" --format '{{.Names}} {{.Status}}'
    [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null && echo "bridge running" || echo "bridge not running"
    ;;
  *) sed -n 2,11p "$0" >&2; exit 2 ;;
esac

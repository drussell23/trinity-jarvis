#!/usr/bin/env bash
# God's Eye View as a sterile, read-only MCP source for O+V.
#
#   scripts/mcp/gods_eye_view.sh setup    clone the pinned commit, build the image
#   scripts/mcp/gods_eye_view.sh start    run it, then write the server to .jarvis/mcp.yaml
#   scripts/mcp/gods_eye_view.sh tools    print what the server offers (name, kind hints)
#   scripts/mcp/gods_eye_view.sh status | stop
#
# The app is third-party code that fetches from the public internet, so it runs
# in a container: no bind mounts, no host environment, no API keys, no extra
# capabilities, and published on loopback only. Its upstream Dockerfile and
# compose file bind-mount the checkout, which is deliberately not done here.
#
# Moving the pin is a review decision: read the diff first.
set -euo pipefail

PIN="a725178e0f9f2748fcf5c6d09f66f74b1626d599"
REPO="https://github.com/bilawalsidhu/gods-eye-view.git"
IMAGE="gods-eye-view:${PIN:0:12}"
NAME="gods-eye-view"
PORT="${GEV_PORT:-4173}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CONFIG="$ROOT/.jarvis/mcp.yaml"
if [ -z "${GEV_SRC_DIR:-}" ]; then
  . "$ROOT/scripts/lib/state_dirs.sh"
  jarvis_state_dirs --ensure JARVIS_DATA_DIR
fi
SRC="${GEV_SRC_DIR:-$JARVIS_DATA_DIR/external/gods-eye-view}"

# Read-only tools only, by exact name, checked against this pin. Anything the
# server adds later stays unavailable until someone adds it here.
#
# Hazards, weather, terrain, satellites and area-level traffic. Deliberately
# left out: finding or tracking one aircraft or ship, CCTV and licence-plate
# reader cameras, military and critical-infrastructure lookups (surveillance
# and targeting, which upstream's own scope also rules out), tools that only
# return images or need keys, and non-commercial datasets (submarine cables,
# the Bhote Koshi pack).
ALLOWED_TOOLS=(
  get_earthquakes get_active_fires get_cyclones get_fire_perimeters
  get_recent_launches next_satellite_pass satellites_overhead
  get_terrain_height get_map_features
  aircraft_in_area vessels_in_area situation_brief
)

mcp_args=(node server/mcp/stdio.js --api-base "http://127.0.0.1:4173")

setup() {
  if [ ! -d "$SRC/.git" ]; then
    mkdir -p "$SRC"
    git -C "$SRC" init -q
    git -C "$SRC" remote add origin "$REPO"
  fi
  git -C "$SRC" fetch -q --depth 1 origin "$PIN"
  git -C "$SRC" -c advice.detachedHead=false checkout -q --force "$PIN"
  [ "$(git -C "$SRC" rev-parse HEAD)" = "$PIN" ] || { echo "pin mismatch" >&2; exit 1; }
  docker build -q -t "$IMAGE" "$SRC" >/dev/null
  echo "built $IMAGE from $PIN"
}

write_config() {
  python3 "$ROOT/scripts/mcp/add_server.py" "$CONFIG" gods_eye_view "$(python3 - "$NAME" "$(docker context inspect --format '{{.Endpoints.docker.Host}}')" "${mcp_args[@]}" -- "${ALLOWED_TOOLS[@]}" <<'PY'
import json, sys
args = sys.argv[1:]
split = args.index("--")
print(json.dumps({
    "transport": "stdio",
    "command": ["docker", "exec", "-i", args[0], *args[2:split]],
    "env": {"DOCKER_HOST": args[1]},
    "untrusted_telemetry": True,
    "allowed_tools": args[split + 1:],
}))
PY
)"
}

start() {
  docker image inspect "$IMAGE" >/dev/null 2>&1 || setup
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker run -d --name "$NAME" --restart unless-stopped \
    --cap-drop ALL --security-opt no-new-privileges \
    --memory 2g --pids-limit 512 \
    -p "127.0.0.1:$PORT:4173" "$IMAGE" >/dev/null
  for _ in $(seq 1 60); do
    if docker exec "$NAME" node -e "fetch('http://127.0.0.1:4173/').then(r=>process.exit(r.ok?0:1),()=>process.exit(1))" 2>/dev/null; then
      echo "up on 127.0.0.1:$PORT"
      write_config
      return 0
    fi
    sleep 2
  done
  echo "did not become healthy; see: docker logs $NAME" >&2
  return 1
}

tools() {
  printf '%s\n%s\n' \
    '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"gev-setup","version":"1"}}}' \
    '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' |
    docker exec -i "$NAME" "${mcp_args[@]}"
}

case "${1:-}" in
  setup) setup ;;
  start) start ;;
  tools) tools ;;
  stop) docker rm -f "$NAME" >/dev/null && echo stopped ;;
  status) docker ps --filter "name=^$NAME$" --format '{{.Names}} {{.Status}} {{.Ports}}' ;;
  *) sed -n 2,7p "$0" >&2; exit 2 ;;
esac

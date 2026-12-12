#!/usr/bin/env bash
# Download the pinned flight projects, outside the repo.
#
#   scripts/flight_targets/fetch.sh                 all targets, no submodules
#   scripts/flight_targets/fetch.sh px4 jsbsim      only these
#   FLIGHT_TARGETS_SUBMODULES=1 scripts/.../fetch.sh   also their submodules (large)
#
# Downloads source only. Runs none of it: no build step, install or hook.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
MANIFEST="$ROOT/flight_targets/manifest.json"
if [ -z "${FLIGHT_TARGETS_DIR:-}" ]; then
  . "$ROOT/scripts/lib/state_dirs.sh"
  jarvis_state_dirs --ensure JARVIS_DATA_DIR
fi
DEST="${FLIGHT_TARGETS_DIR:-$JARVIS_DATA_DIR/external}"

targets() {
  python3 -I - "$MANIFEST" "$@" <<'PY'
import json, sys
manifest, wanted = sys.argv[1], sys.argv[2:]
targets = json.load(open(manifest))["targets"]
for name in wanted or targets:
    if name not in targets:
        sys.exit(f"unknown target: {name}")
    print(name, targets[name]["repo"], targets[name]["commit"], targets[name]["version"])
PY
}

targets "$@" | while read -r name repo commit version; do
  dir="$DEST/$name"
  mkdir -p "$dir"
  git -C "$dir" init -q
  git -C "$dir" remote remove origin 2>/dev/null || true
  git -C "$dir" remote add origin "$repo"
  git -C "$dir" -c core.hooksPath=/dev/null fetch -q --depth 1 origin "$commit"
  git -C "$dir" -c advice.detachedHead=false -c core.hooksPath=/dev/null checkout -q --force "$commit"
  [ "$(git -C "$dir" rev-parse HEAD)" = "$commit" ] || { echo "$name: pin mismatch" >&2; exit 1; }
  if [ "${FLIGHT_TARGETS_SUBMODULES:-0}" = 1 ]; then
    git -C "$dir" -c core.hooksPath=/dev/null submodule update --init --recursive --depth 1 -q
  fi
  printf '%-10s %-14s %s  %s\n' "$name" "$version" "${commit:0:12}" "$(du -sh "$dir" | cut -f1)"
done

#!/usr/bin/env bash
# One Training Lifecycle Handoff cycle, in the foreground of a detached task.
#
#   run_training_handoff.sh [TRIGGER]
#
# Started by scripts/windows/start_detached_wsl.ps1 (Task Scheduler holds the
# wsl.exe, so the VM outlives whoever requested the cycle). Logs to
# <data folder>/logs/training_handoff-<ts>.log; state in
# <data folder>/training_handoff/ (backend/core/state_dirs.py decides the folder).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${OV_REPO:-$(cd "$HERE/../.." && pwd)}"
. "$HERE/../lib/state_dirs.sh"
PY="$(jarvis_venv_python)"           # OV_PYTHON, else the venv state_dirs names (JARVIS_VENV_DIR)
JARVIS_PYTHON="${JARVIS_PYTHON:-$PY}"
jarvis_state_dirs --ensure JARVIS_DATA_DIR
LOGS="$JARVIS_DATA_DIR/logs"; mkdir -p "$LOGS"
exec >>"$LOGS/training_handoff-$(date '+%Y%m%d-%H%M%S').log" 2>&1 </dev/null
cd "$REPO" || { echo "no repo at $REPO"; exit 1; }
export PYTHONUNBUFFERED=1
exec "$PY" -m backend.core.ouroboros.governance.observability.training_handoff run --trigger "${1:-manual}"

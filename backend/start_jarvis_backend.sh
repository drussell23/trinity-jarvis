#!/bin/bash
# Start JARVIS Backend Server

echo "🚀 Starting JARVIS Backend Server..."
echo "=================================="

# This checkout's backend, and JARVIS's venv (scripts/lib/state_dirs.sh:
# backend/core/state_dirs.py decides; OV_PYTHON or JARVIS_VENV_DIR override).
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../scripts/lib/state_dirs.sh"
BACKEND="$(jarvis_checkout)/backend"
PY="$(jarvis_venv_python)" || exit 1
cd "$BACKEND" || exit 1
export PYTHONPATH="$BACKEND${PYTHONPATH:+:$PYTHONPATH}"

# Start the backend server
echo "🎯 Starting backend on port 8010..."
"$PY" main.py

echo "✅ JARVIS Backend is running!"
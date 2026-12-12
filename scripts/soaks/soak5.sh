# The checkout this script is in, and JARVIS's venv (scripts/lib/state_dirs.sh:
# backend/core/state_dirs.py decides; the host declares JARVIS_VENV_DIR once).
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../lib/state_dirs.sh"
cd "$(jarvis_checkout)" || exit 1
OV_PY="$(jarvis_venv_python)" || exit 1
exec "$OV_PY" scripts/ouroboros_battle_test.py \
  --headless --cost-cap 0.50 --idle-timeout 900 --max-wall-seconds 3600 -v

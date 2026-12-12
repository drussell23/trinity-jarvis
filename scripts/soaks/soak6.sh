#!/usr/bin/env bash
# Farming soak with sibling entropy + structural acceptance ON.
#
# Measures the only number that matters for the flywheel:
# metadata.n_distinct_structures in the trajectory corpus. Before this
# arc, 8 sibling rows across 3 groups carried 3 distinct answers and
# every group collapsed to one, so zero preference pairs were
# constructible.
# The checkout this script is in, and JARVIS's venv (scripts/lib/state_dirs.sh:
# backend/core/state_dirs.py decides; the host declares JARVIS_VENV_DIR once).
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../lib/state_dirs.sh"
cd "$(jarvis_checkout)" || exit 1
OV_PY="$(jarvis_venv_python)" || exit 1

# Recorder is already true in .env; stated here so the run is
# self-describing in the log.
export JARVIS_TRAJECTORY_RECORDER_ENABLED=true

# The arc under test. Defaults are already these values; exported so the
# soak record says what it ran rather than what it assumed.
export JARVIS_SIBLING_ENTROPY_ENABLED=true
export JARVIS_SIBLING_DIVERSITY_THRESHOLD=0.95
export JARVIS_SIBLING_MAX_RESAMPLE=1
export JARVIS_SIBLING_TEMP_CEILING=1.15
export JARVIS_LOCAL_SIBLING_CANDIDATES=3

exec "$OV_PY" scripts/ouroboros_battle_test.py \
  --headless --cost-cap 0.50 --idle-timeout 900 --max-wall-seconds 2400 -v

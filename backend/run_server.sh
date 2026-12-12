#!/bin/bash
# The backend with Apple-silicon threading settings. Starting it is
# start_jarvis_backend.sh's job (this checkout's backend, JARVIS's venv); this
# only adds the settings. (It used to cd into another repository entirely.)
export TOKENIZERS_PARALLELISM=false
export PYTHONUNBUFFERED=1
export OMP_NUM_THREADS=1
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/start_jarvis_backend.sh" "$@"
#!/bin/bash
# Build the capture extension (fast_capture_stream) for ONE interpreter and put
# it where it is imported from (this directory), replacing the previous build
# in one rename so a running import never sees half a file.
#
#   JARVIS_CAPTURE_PYTHON   the interpreter to build for (required: the one JARVIS runs)
#   JARVIS_CAPTURE_BUILD_JOBS  parallel compile jobs (backend.core.native_build sets it)
#
# The kernel runs this (backend.core.native_build, artifact "fast-capture-stream")
# when the sources change; it can also be run by hand from any directory.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python="${JARVIS_CAPTURE_PYTHON:?JARVIS_CAPTURE_PYTHON names the interpreter to build for}"
jobs="${JARVIS_CAPTURE_BUILD_JOBS:-$(sysctl -n hw.ncpu)}"
tag="$("$python" -c 'import sys; print(f"py{sys.version_info[0]}{sys.version_info[1]}")')"
suffix="$("$python" -c 'import sysconfig; print(sysconfig.get_config_var("EXT_SUFFIX"))')"
build="$here/build/$tag"

cmake -S "$here" -B "$build" -DCMAKE_BUILD_TYPE=Release -DPython_EXECUTABLE="$python"
cmake --build "$build" --target fast_capture_stream --parallel "$jobs"

built="$build/fast_capture_stream$suffix"
[ -f "$built" ] || { echo "the build left no $built" >&2; exit 1; }
cp "$built" "$here/.fast_capture_stream$suffix.new"
mv -f "$here/.fast_capture_stream$suffix.new" "$here/fast_capture_stream$suffix"
"$python" -c "import importlib.util, sys; spec = importlib.util.spec_from_file_location('fast_capture_stream', sys.argv[1]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); assert hasattr(m.StreamConfig(), 'display_id') and hasattr(m, 'RingReader') and 'version' in m.ring_layout()" "$here/fast_capture_stream$suffix"
echo "built $here/fast_capture_stream$suffix"

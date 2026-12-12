#!/bin/bash
# Build the audio DSP extension (jarvis_dsp_core, Rust via maturin) for ONE
# interpreter and put it where it is imported from (this directory),
# replacing the previous build in one rename so a running import never sees
# half a file.
#
#   JARVIS_DSP_PYTHON       the interpreter to build for (required: the one JARVIS runs)
#   JARVIS_DSP_BUILD_JOBS   parallel compile jobs (backend.core.native_build sets it)
#
# The kernel runs this (backend.core.native_build, artifact "jarvis-dsp-core")
# when the sources change; it can also be run by hand from any directory.
# Dependencies are the ones Cargo.lock names (--locked): a build never
# resolves a version nobody reviewed.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
crate="$here/jarvis_dsp_core"
python="${JARVIS_DSP_PYTHON:?JARVIS_DSP_PYTHON names the interpreter to build for}"
jobs="${JARVIS_DSP_BUILD_JOBS:-}"
tag="$("$python" -c 'import sys; print(f"py{sys.version_info[0]}{sys.version_info[1]}")')"
wheels="$crate/target/wheels/$tag"

rm -rf "$wheels"
maturin build --release --locked --manifest-path "$crate/Cargo.toml" --interpreter "$python" \
    --out "$wheels" ${jobs:+--jobs "$jobs"}

# The extension out of the wheel maturin made, under the name it is imported by.
built="$("$python" - "$wheels" "$here" <<'PY'
import pathlib, sys, zipfile
wheels, dest = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
found = sorted(wheels.glob("jarvis_dsp_core-*.whl"))
if len(found) != 1:
    sys.exit(f"expected one wheel in {wheels}, found {len(found)}")
with zipfile.ZipFile(found[0]) as wheel:
    members = [n for n in wheel.namelist()
               if pathlib.PurePosixPath(n).name.startswith("jarvis_dsp_core.") and n.endswith((".so", ".pyd"))]
    if len(members) != 1:
        sys.exit(f"expected one extension in {found[0].name}, found {members}")
    name = pathlib.PurePosixPath(members[0]).name
    staged = dest / f".{name}.new"
    staged.write_bytes(wheel.read(members[0]))
print(name)
PY
)"
mv -f "$here/.$built.new" "$here/$built"
# Never trust a build that merely imports: it must say what it is and do the work.
"$python" - "$here/$built" <<'PY'
import importlib.util, sys
import numpy as np
spec = importlib.util.spec_from_file_location("jarvis_dsp_core", sys.argv[1])
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)
block = np.full(64, 0.5, dtype=np.float32)
start, end, snapped, complete = core.fade_out(block, 0, 32, 0)
assert isinstance(core.ABI, int) and (start, end, complete) == (0, 32, True), (core.ABI, start, end, complete)
assert block[0] == 0.5 and float(block[32:].max()) == 0.0, block
PY
echo "built $here/$built"

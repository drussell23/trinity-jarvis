#!/usr/bin/env bash
# Build the JARVIS HUD app where the supervisor looks for it.
#
# `python unified_supervisor.py` starts the HUD as JARVIS's face (the halo and
# the menu-bar item; backend/ui/hud_face.py) and runs this build itself when
# the app is missing or its sources changed (backend/core/native_build.py, off
# the boot path). By hand, `python -m backend.core.native_build jarvis-hud`
# does the same with the kernel's fingerprint and lock; this script alone
# builds unconditionally.
#
#   scripts/hud/build_hud.sh            # Release, into JARVIS-Apple/DerivedData
#   JARVIS_HUD_BUILD_CONFIGURATION=Debug scripts/hud/build_hud.sh
#
# The project file is built as committed: `xcodegen generate` is NOT run here,
# because it takes every file under JARVISHUD/ -- including iCloud's untracked
# duplicate-renames ("AppState 2.swift"), which redeclare every type.
#
# Signed ad hoc by default (JARVIS_HUD_CODE_SIGN_IDENTITY, "-"): the face
# opens no microphone and no screen, so it needs no identity that a privacy
# grant would be remembered against, and a build must not depend on a
# keychain being unlocked. Set it to a Developer ID to sign for real.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
project="$root/JARVIS-Apple/JARVIS-Apple.xcodeproj"
derived="${JARVIS_HUD_DERIVED_DATA:-$root/JARVIS-Apple/DerivedData}"
configuration="${JARVIS_HUD_BUILD_CONFIGURATION:-Release}"
scheme="${JARVIS_HUD_SCHEME:-JARVISHUD}"
identity="${JARVIS_HUD_CODE_SIGN_IDENTITY:--}"

command -v xcodebuild >/dev/null || { echo "xcodebuild not found (install Xcode)" >&2; exit 69; }
[ -d "$project" ] || { echo "no Xcode project at $project" >&2; exit 78; }

# JARVIS_HUD_BUILD_JOBS: parallel compile jobs (the kernel passes what the
# machine can spare; unset: xcodebuild's own choice).
jobs=()
[ -n "${JARVIS_HUD_BUILD_JOBS:-}" ] && jobs=(-jobs "$JARVIS_HUD_BUILD_JOBS")

xcodebuild -project "$project" -scheme "$scheme" -configuration "$configuration" ${jobs[@]+"${jobs[@]}"} \
    -derivedDataPath "$derived" -destination "platform=macOS" \
    CODE_SIGN_IDENTITY="$identity" CODE_SIGN_STYLE=Manual DEVELOPMENT_TEAM="" \
    build

app="$derived/Build/Products/$configuration/$scheme.app"
[ -x "$app/Contents/MacOS/$scheme" ] || { echo "build finished but $app has no executable" >&2; exit 70; }
echo "built: $app"

#!/usr/bin/env bash
# This tree and, when BASE names a branch, the base tree, fetched by one recipe into $RUNNER_TEMP.
set -euo pipefail
tree() {
  git init --quiet "$3"
  git -C "$3" fetch --quiet --depth=1 "https://github.com/${GITHUB_REPOSITORY}.git" "$1"
  git -C "$3" checkout --quiet -B "$2" FETCH_HEAD
}
tree "$GITHUB_SHA" "$GITHUB_REF_NAME" "$RUNNER_TEMP/head-tree"
if [ -n "${BASE:-}" ]; then tree "$BASE" "$BASE" "$RUNNER_TEMP/base-tree"; fi

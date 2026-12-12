#!/usr/bin/env bash
# Standalone test runner for the pure-Kotlin modules.
#
# Bypasses Gradle + the IntelliJ Platform SDK download (~GB) and runs
# the 35 unit tests that don't depend on the IDE platform. Uses
# kotlin.test + kotlin-test-junit (JUnit 4 binding) shipped with the
# `kotlin` Homebrew formula.
#
# Requirements (local dev):
#   kotlinc on PATH                # e.g. `brew install kotlin`; its bundled jars are used
#   a JDK 17+                      # $JAVA_HOME, else `java` on PATH
#   junit 4.13 + hamcrest-core 1.3 downloaded under ./.deps/
#     (or set DEPS_DIR env var to point elsewhere)
#
# For full platform tests (OpsController, tool window, settings),
# use Gradle:
#     ./gradlew test
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

DEPS_DIR="${DEPS_DIR:-$SCRIPT_DIR/.deps}"
KOTLINC="${KOTLINC:-kotlinc}"
# The Kotlin jars ship beside the compiler: <kotlin home>/bin/kotlinc and
# <kotlin home>/lib, wherever the package manager put it (the launcher on PATH
# is usually a symlink into that home, so it is resolved first).
resolve() {
  local p="$1"
  while [[ -L "$p" ]]; do
    local t; t="$(readlink "$p")"
    [[ "$t" = /* ]] && p="$t" || p="$(dirname "$p")/$t"
  done
  printf '%s\n' "$p"
}
# Two layouts of the Kotlin distribution: its own (<home>/bin, <home>/lib) and
# a package manager's wrapper (<home>/bin -> <home>/libexec/{bin,lib}).
if [[ -z "${KTLIB:-}" ]] && KOTLINC_BIN="$(command -v "$KOTLINC")"; then
  KOTLIN_BIN_DIR="$(dirname "$(resolve "$KOTLINC_BIN")")"
  for candidate in "$KOTLIN_BIN_DIR/../lib" "$KOTLIN_BIN_DIR/../libexec/lib"; do
    if [[ -f "$candidate/kotlin-stdlib.jar" ]]; then KTLIB="$(cd "$candidate" && pwd)"; break; fi
  done
fi
KTLIB="${KTLIB:-}"
# A JDK: JAVA_HOME, else the one macOS has registered, else the package
# manager's (Homebrew reports its own OpenJDK), else a `java` on PATH that
# runs (macOS's /usr/bin/java is only a stub when no JDK is installed).
runs() { [[ -n "$1" && -x "$1" ]] && "$1" -version >/dev/null 2>&1; }
if [[ -z "${JAVA:-}" ]]; then
  for candidate in \
      "${JAVA_HOME:+$JAVA_HOME/bin/java}" \
      "$( [[ -x /usr/libexec/java_home ]] && /usr/libexec/java_home 2>/dev/null | sed 's#$#/bin/java#' )" \
      "$( command -v brew >/dev/null 2>&1 && brew --prefix openjdk 2>/dev/null | sed 's#$#/bin/java#' )" \
      "$(command -v java || true)"; do
    if runs "$candidate"; then JAVA="$candidate"; break; fi
  done
fi
if ! runs "${JAVA:-}"; then
  echo "error: no Java 17+ runtime found; set JAVA_HOME (or JAVA)" >&2
  exit 2
fi

if [[ ! -f "$KTLIB/kotlin-stdlib.jar" ]]; then
  echo "error: cannot find kotlin libs at $KTLIB" >&2
  echo "       put kotlinc on PATH (e.g. 'brew install kotlin'), or set KTLIB" >&2
  exit 2
fi

mkdir -p "$DEPS_DIR"

fetch() {
  local url="$1" out="$2"
  if [[ ! -f "$DEPS_DIR/$out" ]]; then
    echo "fetching $out"
    curl -sL -o "$DEPS_DIR/$out" "$url"
  fi
}
fetch https://repo1.maven.org/maven2/junit/junit/4.13.2/junit-4.13.2.jar junit-4.13.2.jar
fetch https://repo1.maven.org/maven2/org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar hamcrest-core-1.3.jar

JUNIT_CP="$DEPS_DIR/junit-4.13.2.jar:$DEPS_DIR/hamcrest-core-1.3.jar"
COROUTINES_JAR="$KTLIB/kotlinx-coroutines-core-jvm.jar"
OUT="$SCRIPT_DIR/build/test-out"
rm -rf "$OUT" && mkdir -p "$OUT"

echo "==> compiling main sources"
"$KOTLINC" -cp "$COROUTINES_JAR" -d "$OUT" \
  src/main/kotlin/com/drussell23/jarvis/ApiTypes.kt \
  src/main/kotlin/com/drussell23/jarvis/JsonMini.kt \
  src/main/kotlin/com/drussell23/jarvis/SseParser.kt \
  src/main/kotlin/com/drussell23/jarvis/Backoff.kt \
  src/main/kotlin/com/drussell23/jarvis/OpDetailRenderer.kt

echo "==> compiling test sources"
"$KOTLINC" -cp "$OUT:$KTLIB/kotlin-test.jar:$KTLIB/kotlin-test-junit.jar:$JUNIT_CP" -d "$OUT" \
  src/test/kotlin/com/drussell23/jarvis/ApiTypesTest.kt \
  src/test/kotlin/com/drussell23/jarvis/JsonMiniTest.kt \
  src/test/kotlin/com/drussell23/jarvis/SseParserTest.kt \
  src/test/kotlin/com/drussell23/jarvis/BackoffTest.kt \
  src/test/kotlin/com/drussell23/jarvis/OpDetailRendererTest.kt

echo "==> running JUnit 4 suite"
RUN_CP="$OUT:$KTLIB/kotlin-stdlib.jar:$KTLIB/kotlin-test.jar:$KTLIB/kotlin-test-junit.jar:$COROUTINES_JAR:$JUNIT_CP"
"$JAVA" -cp "$RUN_CP" org.junit.runner.JUnitCore \
  com.drussell23.jarvis.ApiTypesTest \
  com.drussell23.jarvis.JsonMiniTest \
  com.drussell23.jarvis.SseParserTest \
  com.drussell23.jarvis.BackoffTest \
  com.drussell23.jarvis.OpDetailRendererTest

"""C and C++ sit at a `propose` ceiling (native guardrails rule 7, operator lock 2026-12-06).

Every C/C++ source, header and CMake file -- tracked today or added tomorrow,
in native/ or anywhere else -- is in the ``native_cpp`` protected zone, so the
engine reports on it and never patches it. And the build's own guardrail
settings agree with the policy they enforce.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.core import policy_file  # noqa: E402
from backend.core.ouroboros.governance import protected_zones as pz  # noqa: E402

NATIVE_SUFFIXES = (".c", ".cc", ".cpp", ".cxx", ".c++", ".h", ".hh", ".hpp", ".hxx", ".h++", ".ipp", ".inl",
                   ".tpp", ".mm", ".cmake")
NATIVE_NAMES = ("CMakeLists.txt", "CMakePresets.json", "CMakeUserPresets.json", ".clang-tidy")


def tracked_native_files():
    listed = subprocess.run(["git", "-C", str(REPO), "ls-files"], capture_output=True, text=True, check=True).stdout
    return [p for p in listed.splitlines()
            if p.casefold().endswith(NATIVE_SUFFIXES) or Path(p).name in NATIVE_NAMES or p.startswith("native/")]


def zone(path):
    hit = pz.zone_of(path, REPO)
    return hit.zone if hit else None


def test_every_tracked_c_cpp_and_cmake_file_is_held_for_a_person():
    files = tracked_native_files()
    assert files, "git lists no native file: the walk is broken, not the zone"
    loose = [p for p in files if zone(p) != "native_cpp"]
    assert loose == []


@pytest.mark.parametrize("path", [
    "backend/new_area/kernel.cpp", "a.c", "deep/er/x.hpp", "x/y.cc", "x/y.cxx", "x/y.hh", "x/y.hxx", "x/y.h", "x/y.c++", "x/y.h++", "x/y.inl", "x/y.tpp", "x/y.ipp",
    "Backend/Shouty/FILE.CPP", "x/Header.HPP", "x/bridge.mm", "tools/CMakeLists.txt", "tools/cmake/Thing.cmake",
    "tools/CMakePresets.json", "tools/CMakeUserPresets.json", "tools/.clang-tidy",
    "native/README.md", "native/anything/at/all.txt", "native/CMakePresets.json",
])
def test_a_native_file_not_yet_written_is_held_too(path):
    assert zone(path) == "native_cpp"


@pytest.mark.parametrize("path", [
    "backend/native_extensions/setup.py", "native_notes.md", "nativeish/x.py", "backend/foo.c.py",
    "docs/cmake.md", "backend/core/app_hands.py", "x/CMakeLists.txt.bak", "x/y.cpp.orig",
])
def test_a_file_that_only_looks_native_stays_open(path):
    assert zone(path) is None


def test_the_engines_edit_tools_refuse_native_code():
    from backend.core.ouroboros.governance import tool_executor as te

    refused = te._is_protected_path("native/src/ffi.cpp")
    assert refused and "native_cpp" in refused
    assert "native_cpp" in (te._is_protected_path("backend/voice/coreml/CMakeLists.txt") or "")


def test_the_operation_gate_reports_instead_of_planning_a_native_change():
    found = pz.pre_plan_violations(["native/include/jarvis/ffi.h", "backend/core/app_hands.py"], REPO)
    assert [(v.path, v.zone) for v in found] == [("native/include/jarvis/ffi.h", "native_cpp")]


# -- the build's guardrail settings agree with the policy ----------------------------------------

def native_rule():
    return policy_file.section("engineering")["native_guardrails"]


def test_clang_tidy_holds_the_policys_function_length():
    limit = policy_file.section("engineering")["max_function_lines"]
    text = (REPO / native_rule()["source_dir"] / ".clang-tidy").read_text(encoding="utf-8")
    found = re.findall(r"readability-function-size\.LineThreshold:\s*(\d+)", text)
    assert found == [str(limit)]
    assert re.search(r"^WarningsAsErrors:\s*'\*'\s*$", text, re.MULTILINE)


def presets():
    return json.loads((REPO / native_rule()["source_dir"] / "CMakePresets.json").read_text(encoding="utf-8"))


def test_every_preset_the_policy_requires_exists_for_configure_build_and_test():
    data = presets()
    for kind in ("configurePresets", "buildPresets", "testPresets"):
        names = {p["name"] for p in data[kind] if not p.get("hidden")}
        assert set(native_rule()["presets"]) <= names, kind


def resolved(name):
    """A configure preset's cache variables with its ``inherits`` chain applied."""
    by_name = {p["name"]: p for p in presets()["configurePresets"]}
    own = by_name[name]
    merged = {}
    for parent in ([own["inherits"]] if isinstance(own.get("inherits"), str) else own.get("inherits", [])):
        merged.update(resolved(parent))
    merged.update(own.get("cacheVariables", {}))
    return merged


def test_the_required_presets_between_them_run_tidy_both_sanitizers_and_the_fuzzers():
    chosen = [resolved(p) for p in native_rule()["presets"]]
    assert any(v.get("JARVIS_CLANG_TIDY") == "ON" for v in chosen)
    assert {v.get("JARVIS_SANITIZER") for v in chosen} >= {"asan-ubsan", "tsan"}
    assert any(v.get("JARVIS_FUZZ") == "ON" for v in chosen)


def test_the_fuzz_time_is_written_only_in_the_policy():
    """CMake refuses a fuzz build without it, and nothing but the gate passes it."""
    native = REPO / native_rule()["source_dir"]
    assert "JARVIS_FUZZ_SECONDS" not in json.dumps(presets())
    fuzz = (native / "cmake" / "JarvisFuzz.cmake").read_text(encoding="utf-8")
    assert 'set(JARVIS_FUZZ_SECONDS "" CACHE STRING' in fuzz

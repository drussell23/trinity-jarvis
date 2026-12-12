# native/ -- JARVIS's portable C++20

New portable hot-path code is C/C++ (operator decision 2026-12-06). Swift stays
at the macOS boundary, Python makes the decisions, and the existing Rust crates
are untouched. Everything here builds under the guardrails below. The build
enforces them; nobody has to remember them.

## The rules (operator lock 2026-12-06)

1. **Strict compile.** `-Wall -Wextra -Wpedantic -Werror` plus `-Wshadow`,
   `-Wconversion` and `-Wold-style-cast`; clang-tidy (`.clang-tidy`) with every
   finding an error. No raw `new`/`delete`, no owning raw pointers, no pointer
   arithmetic. The standard library is built bounds-checked (libc++ hardening,
   `_GLIBCXX_ASSERTIONS`, or MSVC STL hardening), so `operator[]` traps instead
   of reading past the end. `extern "C"` appears only in `include/jarvis/ffi.h`,
   and no C++ exception crosses it. No function runs longer than the policy's
   `engineering.max_function_lines`.
2. **Sanitizers and fuzzing before every merge.** The `asan-ubsan` and `tsan`
   presets must pass, and every parser of outside bytes has a libFuzzer target
   in `fuzz/`.
3. **Threads pass messages.** There is no shared mutable state.
   `include/jarvis/spsc_queue.hpp` is the queue. Heavy work runs in its own
   process where it can.
4. **Tier-0 first.** Audio and voice threads call
   `jarvis::set_current_thread_class(ThreadClass::tier0_interactive)`.
   Everything else is `background` (`include/jarvis/qos.hpp`).
7. **A person approves every change.** Every C/C++ and CMake file in the
   repository is in the `native_cpp` protected zone, so O+V may only propose
   changes here.

## Building

Install CMake 3.25 or newer and Ninja. On macOS, also install a full LLVM
(`brew install llvm`): Apple's clang has no clang-tidy and no libFuzzer.
CMake finds Homebrew's LLVM by itself. Elsewhere it uses the clang tools on
PATH, or `JARVIS_LLVM_ROOT` if you set it.

```sh
cd native
cmake --preset dev        && cmake --build --preset dev        && ctest --preset dev
cmake --preset asan-ubsan && cmake --build --preset asan-ubsan && ctest --preset asan-ubsan
cmake --preset tsan       && cmake --build --preset tsan       && ctest --preset tsan
cmake --preset fuzz -DJARVIS_FUZZ_SECONDS=30 && cmake --build --preset fuzz && ctest --preset fuzz
```

| Preset | What it checks |
|---|---|
| `dev` | debug build with clang-tidy on every file |
| `asan-ubsan` | AddressSanitizer and UndefinedBehaviorSanitizer; the first finding stops the program |
| `tsan` | ThreadSanitizer |
| `fuzz` | every libFuzzer target under ASan and UBSan, built with LLVM's clang |
| `release` | optimised build; the warnings and the bounds checks stay on |

Build trees go to `native/build/<preset>/`, which git ignores.

## The gate

`git push` runs `backend/core/ouroboros/governance/native_gate.py` from the
pre-push hook whenever the pushed commits touch `native/`. It exports the
pushed tree from git into a temporary directory and runs every preset in
`engineering.native_guardrails.presets` from scratch: a fresh configure, then
the build, then the tests. Any failure, missing tool or timeout refuses the
push. You can run it yourself on what you have staged:

```sh
PYTHONPATH=. python -m backend.core.ouroboros.governance.native_gate --staged
```

## Adding code

- A new source file goes in a target in `CMakeLists.txt`. Every target calls
  `jarvis_guardrails(<target>)`.
- A new suite goes in `tests/` as a plain executable using `tests/check.hpp`,
  and is listed in `tests/CMakeLists.txt`.
- A new parser gets `jarvis_add_fuzzer(<name> <source> <libs>)` in
  `fuzz/CMakeLists.txt`.
- A new C function crosses the boundary only through `include/jarvis/ffi.h`.
  Bump `JARVIS_FFI_ABI_MINOR` for an addition and `JARVIS_FFI_ABI_MAJOR` for
  any change that breaks existing callers.

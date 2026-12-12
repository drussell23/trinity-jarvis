# native/fuzz -- libFuzzer targets (native guardrails rule 2)

Every parser of bytes from outside the process (audio frames, images, network
messages, files) gets a fuzzer here. So does any data structure whose
correctness can be checked against a simple model.

- One file per target: `<name>_fuzz.cpp` defines
  `extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t *data, std::size_t size)`.
- Register it in `CMakeLists.txt`: `jarvis_add_fuzzer(<name>_fuzz <name>_fuzz.cpp <libraries>)`.
- The `fuzz` preset builds it with libFuzzer, ASan and UBSan, and `ctest --preset fuzz`
  runs it for `JARVIS_FUZZ_SECONDS`. The pre-merge gate passes that number from
  `engineering.native_guardrails.fuzz_seconds` in the policy.
- A crash leaves a `crash-*` file in the build directory. Turn it into a unit
  test in `native/tests/` before fixing the bug, so the fix is proven.

| Target | What it checks |
|---|---|
| `spsc_queue_fuzz` | `jarvis::SpscQueue` against a `std::deque` model: nothing lost, duplicated or reordered; full and empty answered correctly |

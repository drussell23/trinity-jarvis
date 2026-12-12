# JarvisFuzz.cmake -- libFuzzer targets, native guardrails rule 2 (operator lock 2026-12-06).
#
# Every parser of audio, images or any outside bytes gets a fuzzer:
#   jarvis_add_fuzzer(<name> <source> [libraries...])
# Fuzzers build only when JARVIS_FUZZ is ON (the fuzz preset). Each becomes a
# CTest test that fuzzes for JARVIS_FUZZ_SECONDS; the pre-merge gate passes that
# number from the policy (native_guardrails.fuzz_seconds), so it is written there only.
include_guard(GLOBAL)
include(CheckCXXSourceCompiles)

option(JARVIS_FUZZ "Build the libFuzzer targets" OFF)
set(JARVIS_FUZZ_SECONDS "" CACHE STRING "Seconds each fuzzer runs under ctest (from the policy)")

function(_jarvis_fuzz_preflight)
    if(NOT JARVIS_FUZZ_SECONDS MATCHES "^[1-9][0-9]*$")
        message(FATAL_ERROR "JARVIS_FUZZ is ON but JARVIS_FUZZ_SECONDS='${JARVIS_FUZZ_SECONDS}' "
                            "is not a positive whole number (the gate passes it from the policy)")
    endif()
    set(CMAKE_REQUIRED_FLAGS "-fsanitize=fuzzer")
    set(CMAKE_REQUIRED_LINK_OPTIONS "-fsanitize=fuzzer")
    check_cxx_source_compiles([[
        #include <cstddef>
        #include <cstdint>
        extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t *, std::size_t) { return 0; }
    ]] JARVIS_HAVE_LIBFUZZER)
    if(NOT JARVIS_HAVE_LIBFUZZER)
        message(FATAL_ERROR "${CMAKE_CXX_COMPILER} cannot build libFuzzer targets; "
                            "use the fuzz preset (it compiles with a full LLVM clang)")
    endif()
endfunction()

if(JARVIS_FUZZ)
    _jarvis_fuzz_preflight()
endif()

function(jarvis_add_fuzzer name source)
    if(NOT JARVIS_FUZZ)
        return()
    endif()
    add_executable(${name} ${source})
    jarvis_guardrails(${name})
    target_compile_options(${name} PRIVATE -fsanitize=fuzzer)
    target_link_options(${name} PRIVATE -fsanitize=fuzzer)
    target_link_libraries(${name} PRIVATE ${ARGN})
    set(corpus "${CMAKE_CURRENT_BINARY_DIR}/corpus/${name}")
    file(MAKE_DIRECTORY "${corpus}")
    add_test(NAME fuzz.${name}
             COMMAND ${name} -max_total_time=${JARVIS_FUZZ_SECONDS} "${corpus}")
endfunction()

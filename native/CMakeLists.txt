# native/CMakeLists.txt -- JARVIS's portable C++20 code (operator lock 2026-12-06).
# Every target here calls jarvis_guardrails(), which applies rules 1 and 2:
# warnings as errors, hardened libc++, clang-tidy, and the sanitizer chosen
# by the preset. Build only through a preset: cmake --preset <name>.
cmake_minimum_required(VERSION 3.25)

project(jarvis_native
    DESCRIPTION "JARVIS native hot paths behind one C ABI"
    LANGUAGES C CXX)

# ---- language: C++20, no compiler extensions ------------------------------
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_C_STANDARD 17)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)

# compile_commands.json: read by clang-tidy and by the editor's IntelliSense.
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

# ---- shared guardrail functions --------------------------------------------
list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")
include(JarvisGuardrails)   # jarvis_guardrails(<target>)
include(JarvisFuzz)         # jarvis_add_fuzzer(<name> <source>)

# ---- ABI version: read from ffi.h, the one place it is written --------------
set(JARVIS_FFI_HEADER "${CMAKE_CURRENT_SOURCE_DIR}/include/jarvis/ffi.h")
foreach(_part MAJOR MINOR)
    file(STRINGS "${JARVIS_FFI_HEADER}" _line
         REGEX "^#define JARVIS_FFI_ABI_${_part}[ \t]+[0-9]+")
    string(REGEX REPLACE "^#define JARVIS_FFI_ABI_${_part}[ \t]+([0-9]+).*$" "\\1"
           JARVIS_FFI_ABI_${_part} "${_line}")
endforeach()
if(NOT JARVIS_FFI_ABI_MAJOR MATCHES "^[0-9]+$" OR NOT JARVIS_FFI_ABI_MINOR MATCHES "^[0-9]+$")
    message(FATAL_ERROR "Could not read JARVIS_FFI_ABI_MAJOR/MINOR from ${JARVIS_FFI_HEADER}")
endif()

# ---- jarvis_native: the C++ building blocks (thread class, SPSC queue) -------
add_library(jarvis_native STATIC
    src/qos.cpp
)
target_include_directories(jarvis_native
    PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/include"
)
# Linked into shared libraries later, so built position-independent now.
set_target_properties(jarvis_native PROPERTIES POSITION_INDEPENDENT_CODE ON)
jarvis_guardrails(jarvis_native)

# ---- jarvis_ffi: the one library Python, Swift and Rust load -----------------
add_library(jarvis_ffi SHARED
    src/ffi.cpp
)
target_include_directories(jarvis_ffi
    PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/include"
)
# Export (not import) the JARVIS_API symbols while building this library.
target_compile_definitions(jarvis_ffi PRIVATE JARVIS_FFI_BUILDING)
# Only JARVIS_API functions leave the library; everything else stays hidden.
set_target_properties(jarvis_ffi PROPERTIES
    C_VISIBILITY_PRESET       hidden
    CXX_VISIBILITY_PRESET     hidden
    VISIBILITY_INLINES_HIDDEN ON
    VERSION   "${JARVIS_FFI_ABI_MAJOR}.${JARVIS_FFI_ABI_MINOR}"
    SOVERSION "${JARVIS_FFI_ABI_MAJOR}"
)
jarvis_guardrails(jarvis_ffi)

# ---- tests and fuzzers ---------------------------------------------------------
enable_testing()
add_subdirectory(tests)
add_subdirectory(fuzz)

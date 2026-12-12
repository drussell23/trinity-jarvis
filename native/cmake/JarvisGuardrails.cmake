# JarvisGuardrails.cmake -- native guardrails, rules 1 and 2 (operator lock 2026-12-06).
#
# Every target in native/ calls jarvis_guardrails(<target>). What it applies is
# chosen by cache variables that the presets in CMakePresets.json set; nothing
# here names a preset, a compiler path or an OS-specific install location.
#
#   JARVIS_SANITIZER   none | asan-ubsan | tsan   (rule 2; required before merge)
#   JARVIS_CLANG_TIDY  ON | OFF                   (rule 1; fails configure if missing)
#   JARVIS_LLVM_ROOT   optional LLVM install to search for clang-tidy first
include_guard(GLOBAL)
include(CheckCXXSymbolExists)
include(JarvisLlvm)

set(JARVIS_SANITIZERS none asan-ubsan tsan) # the one list of allowed values
set(JARVIS_SANITIZER "none" CACHE STRING "Sanitizer build: ${JARVIS_SANITIZERS}")
set_property(CACHE JARVIS_SANITIZER PROPERTY STRINGS ${JARVIS_SANITIZERS})
option(JARVIS_CLANG_TIDY "Run clang-tidy on every compiled file" OFF)
set(JARVIS_LLVM_ROOT "" CACHE PATH "LLVM install searched first for clang-tidy")

if(NOT JARVIS_SANITIZER IN_LIST JARVIS_SANITIZERS)
    message(FATAL_ERROR "JARVIS_SANITIZER='${JARVIS_SANITIZER}': use one of ${JARVIS_SANITIZERS}")
endif()

# ---- rule 1: every warning is an error ------------------------------------------
function(_jarvis_warnings target)
    if(MSVC)
        target_compile_options(${target} PRIVATE /W4 /WX /permissive-)
    else()
        target_compile_options(${target} PRIVATE
            -Wall -Wextra -Wpedantic -Werror
            -Wshadow -Wconversion -Wsign-conversion
            $<$<COMPILE_LANGUAGE:CXX>:-Wold-style-cast -Wnon-virtual-dtor -Woverloaded-virtual>)
    endif()
endfunction()

# ---- rule 1: bounds-checked standard library -----------------------------------
check_cxx_symbol_exists(_LIBCPP_VERSION "version" JARVIS_STDLIB_IS_LIBCXX)
check_cxx_symbol_exists(__GLIBCXX__ "version" JARVIS_STDLIB_IS_LIBSTDCXX)

function(_jarvis_hardening target)
    if(JARVIS_STDLIB_IS_LIBCXX)
        target_compile_definitions(${target} PRIVATE
            _LIBCPP_HARDENING_MODE=_LIBCPP_HARDENING_MODE_EXTENSIVE)
    elseif(JARVIS_STDLIB_IS_LIBSTDCXX)
        target_compile_definitions(${target} PRIVATE _GLIBCXX_ASSERTIONS)
    elseif(MSVC)
        target_compile_definitions(${target} PRIVATE _MSVC_STL_HARDENING=1)
    else()
        message(FATAL_ERROR "No known bounds-checking mode for this standard library")
    endif()
endfunction()

# ---- rule 2: sanitizers, one per build ------------------------------------------
function(_jarvis_sanitizer_flags out)
    if(JARVIS_SANITIZER STREQUAL "asan-ubsan")
        if(MSVC)
            set(flags /fsanitize=address)  # MSVC has no UBSan
        else()
            set(flags -fsanitize=address,undefined -fno-sanitize-recover=all)
        endif()
    elseif(JARVIS_SANITIZER STREQUAL "tsan")
        if(MSVC)
            message(FATAL_ERROR "ThreadSanitizer is not available with MSVC; use clang-cl")
        endif()
        set(flags -fsanitize=thread)
    endif()
    set(${out} "${flags}" PARENT_SCOPE)
endfunction()

function(_jarvis_sanitizers target)
    _jarvis_sanitizer_flags(flags)
    if(flags)
        target_compile_options(${target} PRIVATE ${flags} -fno-omit-frame-pointer -g)
        target_link_options(${target} PRIVATE ${flags})
    endif()
endfunction()

# ---- rule 1: clang-tidy on every file, found once ------------------------------
if(JARVIS_CLANG_TIDY AND NOT JARVIS_CLANG_TIDY_EXE)
    jarvis_llvm_tool(_jarvis_tidy_found clang-tidy)
    set(JARVIS_CLANG_TIDY_EXE "${_jarvis_tidy_found}" CACHE FILEPATH "clang-tidy used by the build")
endif()

function(_jarvis_tidy target)
    if(JARVIS_CLANG_TIDY)
        set_target_properties(${target} PROPERTIES
            CXX_CLANG_TIDY "${JARVIS_CLANG_TIDY_EXE}"
            C_CLANG_TIDY   "${JARVIS_CLANG_TIDY_EXE}")
    endif()
endfunction()

# ---- the one entry point -------------------------------------------------------
function(jarvis_guardrails target)
    if(NOT TARGET ${target})
        message(FATAL_ERROR "jarvis_guardrails: '${target}' is not a target")
    endif()
    _jarvis_warnings(${target})
    _jarvis_hardening(${target})
    _jarvis_sanitizers(${target})
    _jarvis_tidy(${target})
endfunction()

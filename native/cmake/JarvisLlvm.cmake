# JarvisLlvm.cmake -- where a full LLVM (clang-tidy, libFuzzer) is on this host.
#
# Found from evidence, never from a path written here:
#   1. JARVIS_LLVM_ROOT, as a cache variable or in the environment;
#   2. on macOS, the LLVM Homebrew says it installed (`brew --prefix --installed llvm`),
#      because Apple's clang ships neither clang-tidy nor libFuzzer;
#   3. otherwise nothing: the tools are looked up on PATH, where Linux and
#      Windows LLVM installs put them.
include_guard(GLOBAL)

function(_jarvis_llvm_from_brew out)
    set(${out} "" PARENT_SCOPE)
    find_program(_jarvis_brew NAMES brew)
    if(NOT _jarvis_brew)
        return()
    endif()
    execute_process(COMMAND "${_jarvis_brew}" --prefix --installed llvm
                    OUTPUT_VARIABLE prefix OUTPUT_STRIP_TRAILING_WHITESPACE
                    RESULT_VARIABLE rc ERROR_QUIET)
    if(rc EQUAL 0 AND IS_DIRECTORY "${prefix}/bin")
        set(${out} "${prefix}" PARENT_SCOPE)
    endif()
endfunction()

# Sets <out> to the LLVM root this host has, or "" when the tools are on PATH.
function(jarvis_llvm_root out)
    if(JARVIS_LLVM_ROOT)
        set(root "${JARVIS_LLVM_ROOT}")
    elseif(DEFINED ENV{JARVIS_LLVM_ROOT})
        set(root "$ENV{JARVIS_LLVM_ROOT}")
    elseif(CMAKE_HOST_APPLE)
        _jarvis_llvm_from_brew(root)
    endif()
    if(root AND NOT IS_DIRECTORY "${root}/bin")
        message(FATAL_ERROR "JARVIS_LLVM_ROOT='${root}' has no bin/ directory")
    endif()
    set(${out} "${root}" PARENT_SCOPE)
endfunction()

# Sets <out> to the full path of LLVM tool <name>, or fails configure.
function(jarvis_llvm_tool out name)
    jarvis_llvm_root(root)
    if(root)
        find_program(found NAMES ${name} HINTS "${root}/bin" NO_DEFAULT_PATH NO_CACHE)
    else()
        find_program(found NAMES ${name} NO_CACHE)
    endif()
    if(NOT found)
        message(FATAL_ERROR "${name} was not found (LLVM root: '${root}'). Install LLVM "
                            "or set JARVIS_LLVM_ROOT to its install directory.")
    endif()
    set(${out} "${found}" PARENT_SCOPE)
endfunction()

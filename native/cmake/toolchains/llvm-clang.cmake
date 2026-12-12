# llvm-clang.cmake -- compile with a full LLVM clang (the fuzz preset).
# Apple's clang has no libFuzzer, so fuzz builds use the LLVM that
# JarvisLlvm.cmake finds on this host; on Linux and Windows that is the
# clang on PATH.
include("${CMAKE_CURRENT_LIST_DIR}/../JarvisLlvm.cmake")

jarvis_llvm_tool(_jarvis_clang clang)
jarvis_llvm_tool(_jarvis_clangxx clang++)
set(CMAKE_C_COMPILER   "${_jarvis_clang}"   CACHE FILEPATH "C compiler (full LLVM)")
set(CMAKE_CXX_COMPILER "${_jarvis_clangxx}" CACHE FILEPATH "C++ compiler (full LLVM)")

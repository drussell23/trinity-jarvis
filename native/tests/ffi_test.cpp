// ffi_test.cpp -- the C boundary in jarvis/ffi.h: status names and the ABI check.
#include "check.hpp"
#include "jarvis/ffi.h"

#include <cstdint>
#include <limits>
#include <string_view>

using jarvis::test::check;

namespace {

void every_status_has_its_own_stable_name() {
    check(std::string_view(jarvis_status_name(JARVIS_STATUS_OK)) == "ok", "ok");
    check(std::string_view(jarvis_status_name(JARVIS_STATUS_INVALID_ARG)) == "invalid_arg", "invalid_arg");
    check(std::string_view(jarvis_status_name(JARVIS_STATUS_OUT_OF_MEMORY)) == "out_of_memory", "out_of_memory");
    check(std::string_view(jarvis_status_name(JARVIS_STATUS_FULL)) == "full", "full");
    check(std::string_view(jarvis_status_name(JARVIS_STATUS_EMPTY)) == "empty", "empty");
    check(std::string_view(jarvis_status_name(JARVIS_STATUS_UNSUPPORTED)) == "unsupported", "unsupported");
    check(std::string_view(jarvis_status_name(JARVIS_STATUS_IO)) == "io", "io");
    check(std::string_view(jarvis_status_name(JARVIS_STATUS_INTERNAL)) == "internal", "internal");
}

void an_unknown_status_is_named_unknown_never_null() {
    for (const jarvis_status code : {-1, 8, std::numeric_limits<jarvis_status>::min(),
                                     std::numeric_limits<jarvis_status>::max(),}) {
        const char *name = jarvis_status_name(code);
        check(name != nullptr && std::string_view(name) == "unknown", "unknown code -> \"unknown\"");
    }
}

void the_abi_version_is_the_headers_and_refuses_null() {
    std::uint32_t major = 99;
    std::uint32_t minor = 99;
    check(jarvis_ffi_abi_version(&major, &minor) == JARVIS_STATUS_OK, "abi version ok");
    check(major == JARVIS_FFI_ABI_MAJOR && minor == JARVIS_FFI_ABI_MINOR, "abi version matches ffi.h");
    check(jarvis_ffi_abi_version(nullptr, &minor) == JARVIS_STATUS_INVALID_ARG, "null major refused");
    check(jarvis_ffi_abi_version(&major, nullptr) == JARVIS_STATUS_INVALID_ARG, "null minor refused");
}

}  // namespace

int main() {
    every_status_has_its_own_stable_name();
    an_unknown_status_is_named_unknown_never_null();
    the_abi_version_is_the_headers_and_refuses_null();
    return jarvis::test::finish("ffi_test");
}

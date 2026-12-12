// ffi.cpp -- bodies for the functions declared in jarvis/ffi.h.
// Built into the jarvis_ffi library with JARVIS_FFI_BUILDING defined
// (set for this library in native/CMakeLists.txt), so Windows exports these symbols.

#include "jarvis/ffi.h"

#include <array> // for std::array, std::to_array
#include <cstdint> // for int32_t, uint8_t
#include <string_view> // for std::string_view

using namespace std;

namespace {
    struct StatusName {
        jarvis_status code; 
        string_view name;
    };

    constexpr auto kStatusNames = to_array<StatusName>({
        {.code = JARVIS_STATUS_OK, .name = "ok"},
        {.code = JARVIS_STATUS_INVALID_ARG, .name = "invalid_arg"},
        {.code = JARVIS_STATUS_OUT_OF_MEMORY, .name = "out_of_memory"},
        {.code = JARVIS_STATUS_FULL, .name = "full"},
        {.code = JARVIS_STATUS_EMPTY, .name = "empty"},
        {.code = JARVIS_STATUS_UNSUPPORTED, .name = "unsupported"},
        {.code = JARVIS_STATUS_IO, .name = "io"},
        {.code = JARVIS_STATUS_INTERNAL, .name = "internal"},
    });

    constexpr string_view kUnknownStatusName = "unknown";
} // namespace

extern "C" {
    JARVIS_API const char *jarvis_status_name(jarvis_status status) noexcept {
        for (const StatusName &row : kStatusNames) {
            if (row.code == status) {
                return row.name.data(); // return pointer to the string literal
            }
        }
        return kUnknownStatusName.data(); // return pointer to the string literal
    }

    JARVIS_API jarvis_status jarvis_ffi_abi_version(uint32_t *out_major, uint32_t *out_minor) noexcept {
        if (out_major == nullptr || out_minor == nullptr) {
            return JARVIS_STATUS_INVALID_ARG;
        }

        *out_major = JARVIS_FFI_ABI_MAJOR;
        *out_minor = JARVIS_FFI_ABI_MINOR;
        return JARVIS_STATUS_OK;
    }
} // extern "C"
/*
 * jarvis/ffi.h -- the one boundary between JARVIS's C++ and its callers
 * (Python via ctypes/cffi, Swift via a module map, Rust via bindgen).
 *
 * Rules (native guardrails, rule 1):
 *   - Only plain C crosses this line: fixed-width integers, opaque handles,
 *     byte views and status codes. No C++ types, no STL, no exceptions.
 *   - Every exported function returns a jarvis_status and is noexcept in C++.
 *     An exception inside the implementation is caught at the boundary and
 *     becomes JARVIS_STATUS_INTERNAL; it never unwinds into the caller.
 *   - Whoever creates a handle owns it until the matching *_destroy call.
 *     Byte views are borrowed: valid only for the duration of the call.
 *   - This header changes only with an ABI version bump.
 */
#ifndef JARVIS_FFI_H
#define JARVIS_FFI_H

#include <stddef.h> // for size_t
#include <stdint.h> // for int32_t, uint8_t

/* A C header: macros, typedefs and a plain enum are all C has, so the C++-only
 * checks that would replace them do not apply here.
 * NOLINTBEGIN(cppcoreguidelines-macro-to-enum,modernize-macro-to-enum,cppcoreguidelines-macro-usage,cppcoreguidelines-use-enum-class,modernize-use-using) */

/* ABI version: bump MAJOR for any incompatible change to this header. */
#define JARVIS_FFI_ABI_MAJOR 1 // bump MAJOR for incompatible changes (removing functions, changing signatures, etc.)
#define JARVIS_FFI_ABI_MINOR 0 // bump MINOR for compatible changes (new functions, new status codes, etc.)

/* ---- linkage, export and attribute macros ---------------------------- */

#ifdef __cplusplus // C++ compilers understand extern "C" and noexcept, C compilers do not.
# define JARVIS_EXTERN_C_BEGIN extern "C" {
    #define JARVIS_EXTERN_C_END }
# define JARVIS_NOEXCEPT noexcept // C++11 noexcept specifier; empty for C compilers
#else
# define JARVIS_EXTERN_C_BEGIN 
# define JARVIS_EXTERN_C_END
# define JARVIS_NOEXCEPT
#endif

#if defined(_WIN32) // Windows compilers understand __declspec(dllexport/dllimport), GCC/Clang do not.
# if defined(JARVIS_FFI_BUILDING)
# define JARVIS_API __declspec(dllexport)
# else
# define JARVIS_API __declspec(dllimport)
# endif
#else
# define JARVIS_API __attribute__((visibility("default"))) // GCC/Clang visibility attribute; Windows compilers ignore it
#endif

#if defined (__cplusplus) || (defined(__STDC_VERSION__) && __STDC_VERSION__ >= 202311L) // C++17 or C23 compilers understand [[nodiscard]], older compilers do not.
# define JARVIS_NODISCARD [[nodiscard]] // C++17/C23 nodiscard attribute; older compilers ignore it
#else
# define JARVIS_NODISCARD   
#endif

/* Declare an opaque handle type: callers see only a pointer. */
#define JARVIS_OPAQUE(name) typedef struct name name 

JARVIS_EXTERN_C_BEGIN

/* ---- status codes ---------------------------------------------------- */

/* Fixed width so the ABI is the same on every compiler and OS. */
typedef int32_t jarvis_status;

enum {
    JARVIS_STATUS_OK = 0, // success, no error
    JARVIS_STATUS_INVALID_ARG = 1, // caller passed an invalid argument
    JARVIS_STATUS_OUT_OF_MEMORY = 2, // the library ran out of memory
    JARVIS_STATUS_FULL = 3, // the library is full and cannot accept more data
    JARVIS_STATUS_EMPTY = 4, // the library is empty and cannot provide more data
    JARVIS_STATUS_UNSUPPORTED = 5, // the library does not support this operation
    JARVIS_STATUS_IO = 6, // an I/O error occurred (e.g., file not found, permission denied)
    JARVIS_STATUS_INTERNAL = 7, // an internal error occurred (e.g., assertion failure, unexpected state) 
};

/* A stable, static, NUL-terminated name for a status ("ok", "full", ...).
 * Never null; unknown codes return "unknown". The caller must not free it. */
JARVIS_API const char *jarvis_status_name(jarvis_status status) JARVIS_NOEXCEPT;

/* ---- borrowed byte views --------------------------------------------- */

/* Read-only view: valid only during the call it is passed to. */
typedef struct jarvis_bytes {
    const uint8_t *data; // pointer to the first byte
    size_t size; // number of bytes in the view
} jarvis_bytes;

/* Writable view: the callee writes at most `capacity` bytes and reports
 * how many it wrote through the out-parameter of the function. */
typedef struct jarvis_mut_bytes {
    uint8_t *data; // pointer to the first byte
    size_t capacity; // maximum number of bytes the callee can write
} jarvis_mut_bytes; 

/* ---- ABI check ------------------------------------------------------- */

/* Callers check this at load time and refuse a library whose MAJOR differs. */
JARVIS_NODISCARD JARVIS_API jarvis_status jarvis_ffi_abi_version(uint32_t *out_major, uint32_t *out_minor) JARVIS_NOEXCEPT;

JARVIS_EXTERN_C_END

/* NOLINTEND(cppcoreguidelines-macro-to-enum,modernize-macro-to-enum,cppcoreguidelines-macro-usage,cppcoreguidelines-use-enum-class,modernize-use-using) */

#endif /* JARVIS_FFI_H */
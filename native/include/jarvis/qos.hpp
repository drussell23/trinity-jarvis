// jarvis/qos.hpp -- which class of work the calling thread does (native guardrails rule 4).
//
// Tier-0 work (audio, voice) must never wait behind background work. Each OS
// says that differently; this is the one call native code makes:
//   macOS    QOS_CLASS_USER_INTERACTIVE / QOS_CLASS_UTILITY
//   Linux    SCHED_OTHER / SCHED_BATCH
//   Windows  THREAD_PRIORITY_TIME_CRITICAL / THREAD_PRIORITY_BELOW_NORMAL
#ifndef JARVIS_QOS_HPP
#define JARVIS_QOS_HPP

#include "jarvis/ffi.h"

#include <cstdint>
#include <optional>

namespace jarvis {

enum class ThreadClass : std::uint8_t {
    tier0_interactive,  // audio and voice: answers a person now
    background,         // everything that can wait
};

// Marks the calling thread. JARVIS_STATUS_OK, JARVIS_STATUS_INVALID_ARG for a
// value outside ThreadClass, or JARVIS_STATUS_IO when the OS refused.
[[nodiscard]] jarvis_status set_current_thread_class(ThreadClass wanted) noexcept;

// The class the OS reports for the calling thread, or nullopt when it reports
// something this API does not set. On Linux an unmarked thread reads as
// tier0_interactive, because SCHED_OTHER is both the default and that class.
[[nodiscard]] std::optional<ThreadClass> current_thread_class() noexcept;

}  // namespace jarvis

#endif  // JARVIS_QOS_HPP

// qos.cpp -- set_current_thread_class on each OS (see jarvis/qos.hpp).
#include "jarvis/qos.hpp"

#ifdef __APPLE__
#include <pthread.h>
#include <pthread/qos.h>
#elif defined(__linux__)
#include <pthread.h>
#include <sched.h>
#elif defined(_WIN32)
#include <windows.h>
#endif

namespace jarvis {
namespace {

bool known(ThreadClass value) noexcept {
    return value == ThreadClass::tier0_interactive || value == ThreadClass::background;
}

#ifdef __APPLE__
qos_class_t native_class(ThreadClass value) noexcept {
    return value == ThreadClass::tier0_interactive ? QOS_CLASS_USER_INTERACTIVE : QOS_CLASS_UTILITY;
}

jarvis_status apply(ThreadClass value) noexcept {
    return pthread_set_qos_class_self_np(native_class(value), 0) == 0 ? JARVIS_STATUS_OK : JARVIS_STATUS_IO;
}

std::optional<ThreadClass> read_back() noexcept {
    const qos_class_t now = qos_class_self();
    if (now == QOS_CLASS_USER_INTERACTIVE) {
        return ThreadClass::tier0_interactive;
    }
    if (now == QOS_CLASS_UTILITY) {
        return ThreadClass::background;
    }
    return std::nullopt;
}
#elif defined(__linux__)
int native_policy(ThreadClass value) noexcept {
    return value == ThreadClass::tier0_interactive ? SCHED_OTHER : SCHED_BATCH;
}

jarvis_status apply(ThreadClass value) noexcept {
    const sched_param param{};  // SCHED_OTHER and SCHED_BATCH take priority 0
    return pthread_setschedparam(pthread_self(), native_policy(value), &param) == 0 ? JARVIS_STATUS_OK
                                                                                    : JARVIS_STATUS_IO;
}

std::optional<ThreadClass> read_back() noexcept {
    int policy = 0;
    sched_param param{};
    if (pthread_getschedparam(pthread_self(), &policy, &param) != 0) {
        return std::nullopt;
    }
    if (policy == SCHED_OTHER) {
        return ThreadClass::tier0_interactive;
    }
    if (policy == SCHED_BATCH) {
        return ThreadClass::background;
    }
    return std::nullopt;
}
#elif defined(_WIN32)
int native_priority(ThreadClass value) noexcept {
    return value == ThreadClass::tier0_interactive ? THREAD_PRIORITY_TIME_CRITICAL : THREAD_PRIORITY_BELOW_NORMAL;
}

jarvis_status apply(ThreadClass value) noexcept {
    return SetThreadPriority(GetCurrentThread(), native_priority(value)) != 0 ? JARVIS_STATUS_OK : JARVIS_STATUS_IO;
}

std::optional<ThreadClass> read_back() noexcept {
    const int now = GetThreadPriority(GetCurrentThread());
    if (now == THREAD_PRIORITY_TIME_CRITICAL) {
        return ThreadClass::tier0_interactive;
    }
    if (now == THREAD_PRIORITY_BELOW_NORMAL) {
        return ThreadClass::background;
    }
    return std::nullopt;
}
#else
jarvis_status apply(ThreadClass /*value*/) noexcept { return JARVIS_STATUS_UNSUPPORTED; }
std::optional<ThreadClass> read_back() noexcept { return std::nullopt; }
#endif

}  // namespace

jarvis_status set_current_thread_class(ThreadClass wanted) noexcept {
    if (!known(wanted)) {
        return JARVIS_STATUS_INVALID_ARG;
    }
    return apply(wanted);
}

std::optional<ThreadClass> current_thread_class() noexcept { return read_back(); }

}  // namespace jarvis

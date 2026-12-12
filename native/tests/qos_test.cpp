// qos_test.cpp -- jarvis::set_current_thread_class on this OS. Each case runs
// on its own thread so the test process's main thread is never re-classed.
#include "check.hpp"
#include "jarvis/qos.hpp"

#include <thread>
#include <type_traits>

using jarvis::ThreadClass;
using jarvis::test::check;

namespace {

template <typename Body>
void on_a_new_thread(Body body) {
    std::thread worker(body);
    worker.join();
}

void each_class_is_set_and_read_back() {
    for (const ThreadClass wanted : {ThreadClass::background, ThreadClass::tier0_interactive}) {
        on_a_new_thread([wanted] {
            check(jarvis::set_current_thread_class(wanted) == JARVIS_STATUS_OK, "set accepted");
            check(jarvis::current_thread_class() == wanted, "OS reports what was set");
        });
    }
}

void a_value_outside_the_enum_is_refused_and_changes_nothing() {
    on_a_new_thread([] {
        check(jarvis::set_current_thread_class(ThreadClass::background) == JARVIS_STATUS_OK, "set background");
        // Deliberately out of range: what a caller across the C boundary could pass.
        // NOLINTNEXTLINE(clang-analyzer-optin.core.EnumCastOutOfRange)
        const auto bogus = static_cast<ThreadClass>(static_cast<std::underlying_type_t<ThreadClass>>(7));
        check(jarvis::set_current_thread_class(bogus) == JARVIS_STATUS_INVALID_ARG, "bogus refused");
        check(jarvis::current_thread_class() == ThreadClass::background, "class unchanged");
    });
}

}  // namespace

int main() {
    each_class_is_set_and_read_back();
    a_value_outside_the_enum_is_refused_and_changes_nothing();
    return jarvis::test::finish("qos_test");
}

// spsc_queue_test.cpp -- jarvis::SpscQueue: order, bounds, wrap-around, and two
// real threads. The two-thread test is what the tsan preset is for.
#include "check.hpp"
#include "jarvis/spsc_queue.hpp"

#include <cstddef>
#include <cstdint>
#include <memory>
#include <thread>
#include <utility>

using jarvis::test::check;

namespace {

constexpr std::size_t kSmall = 4;
constexpr std::uint64_t kThreadedItems = 200000;

void an_empty_queue_pops_nothing() {
    jarvis::SpscQueue<int, kSmall> queue;
    check(!queue.try_pop().has_value(), "empty pops nothing");
    check(queue.size_approx() == 0, "empty size 0");
}

void it_holds_exactly_its_capacity_in_order() {
    jarvis::SpscQueue<int, kSmall> queue;
    for (std::size_t i = 0; i < kSmall; ++i) {
        check(queue.try_push(static_cast<int>(i)), "push within capacity");
    }
    check(!queue.try_push(99), "push past capacity refused");
    check(queue.size_approx() == kSmall, "full size");
    for (int i = 0; std::cmp_less(i, kSmall); ++i) {
        const auto got = queue.try_pop();
        check(got.has_value() && *got == i, "FIFO order");
    }
    check(!queue.try_pop().has_value(), "drained");
}

void it_wraps_around_many_times() {
    jarvis::SpscQueue<int, kSmall> queue;
    for (int i = 0; i < 1000; ++i) {
        check(queue.try_push(i), "push after pop");
        check(queue.size_approx() == 1, "size counts what is held, not what was ever pushed");
        const auto got = queue.try_pop();
        check(got.has_value() && *got == i, "wrap keeps order");
        check(queue.size_approx() == 0, "size back to 0 after the pop");
    }
}

void a_refused_push_leaves_the_item_alone() {
    jarvis::SpscQueue<std::unique_ptr<int>, 2> queue;
    check(queue.try_push(std::make_unique<int>(1)), "push 1");
    check(queue.try_push(std::make_unique<int>(2)), "push 2");
    auto third = std::make_unique<int>(3);
    check(!queue.try_push(std::move(third)), "full refuses");
    // The contract under test: a refused push does not move from its argument.
    // NOLINTNEXTLINE(bugprone-use-after-move,clang-analyzer-cplusplus.Move)
    check(third != nullptr && *third == 3, "refused item not moved from");
    const auto first = queue.try_pop();
    check(first.has_value() && *first != nullptr && **first == 1, "move-only item pops");
}

void two_threads_pass_every_item_once_in_order() {
    auto queue = std::make_unique<jarvis::SpscQueue<std::uint64_t, 64>>();
    std::thread producer([&queue] {
        for (std::uint64_t i = 0; i < kThreadedItems;) {
            if (queue->try_push(i)) {
                ++i;
            }
        }
    });
    std::uint64_t expected = 0;
    bool in_order = true;
    while (expected < kThreadedItems) {
        if (const auto got = queue->try_pop()) {
            in_order = in_order && *got == expected;
            ++expected;
        }
    }
    producer.join();
    check(in_order, "consumer sees 0..N-1 in order");
    check(!queue->try_pop().has_value(), "nothing extra");
}

}  // namespace

int main() {
    an_empty_queue_pops_nothing();
    it_holds_exactly_its_capacity_in_order();
    it_wraps_around_many_times();
    a_refused_push_leaves_the_item_alone();
    two_threads_pass_every_item_once_in_order();
    return jarvis::test::finish("spsc_queue_test");
}

// spsc_queue_fuzz.cpp -- differential fuzzer: the fuzzer's bytes drive pushes and
// pops on jarvis::SpscQueue and on a plain std::deque model; any disagreement
// (an item lost, duplicated or reordered, a wrong full/empty answer) aborts.
#include "jarvis/spsc_queue.hpp"

#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <deque>
#include <span>

namespace {

constexpr std::size_t kCapacity = 8;

void agree(bool held) {
    if (!held) {
        std::abort();
    }
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t *data, std::size_t size) {
    jarvis::SpscQueue<std::uint8_t, kCapacity> queue;
    std::deque<std::uint8_t> model;
    for (const std::uint8_t byte : std::span<const std::uint8_t>(data, size)) {
        if ((byte & 1U) == 0U) {
            const bool pushed = queue.try_push(byte);
            agree(pushed == (model.size() < kCapacity));
            if (pushed) {
                model.push_back(byte);
            }
        } else {
            const auto got = queue.try_pop();
            agree(got.has_value() == !model.empty());
            if (got) {
                agree(*got == model.front());
                model.pop_front();
            }
        }
        agree(queue.size_approx() == model.size());
    }
    return 0;
}

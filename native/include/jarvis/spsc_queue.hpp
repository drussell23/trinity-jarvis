// jarvis/spsc_queue.hpp -- a bounded, lock-free, single-producer/single-consumer queue.
//
// Native guardrails rule 3: threads pass messages; they never share mutable
// state. This is the message: exactly one thread calls try_push and exactly
// one (other) thread calls try_pop. Neither ever blocks or allocates, so a
// Tier-0 audio thread can use it.
//
// How it stays correct without a lock: the producer alone writes tail_, the
// consumer alone writes head_. A slot is written before tail_ is published
// (release) and read only after tail_ is seen (acquire); a slot is reused only
// after head_ has moved past it (release/acquire the other way). The two
// indexes live on separate cache lines so the threads do not slow each other.
#ifndef JARVIS_SPSC_QUEUE_HPP
#define JARVIS_SPSC_QUEUE_HPP

#include <array>
#include <atomic>
#include <cstddef>
#include <new>
#include <optional>
#include <type_traits>
#include <utility>

namespace jarvis {

#ifdef __cpp_lib_hardware_interference_size
inline constexpr std::size_t kCacheLine = std::hardware_destructive_interference_size;
#else
inline constexpr std::size_t kCacheLine = 2 * sizeof(std::max_align_t);
#endif

template <typename T, std::size_t Capacity>
class SpscQueue {
    static_assert(Capacity >= 2, "a queue holds at least two items");
    static_assert((Capacity & (Capacity - 1)) == 0, "Capacity must be a power of two");
    static_assert(std::is_nothrow_default_constructible_v<T>, "slots are built up front");
    static_assert(std::is_nothrow_move_assignable_v<T>, "a push or pop must never throw");
    static_assert(std::is_nothrow_move_constructible_v<T>, "a pop must never throw");

public:
    SpscQueue() noexcept = default;
    ~SpscQueue() = default;
    SpscQueue(const SpscQueue &) = delete;
    SpscQueue &operator=(const SpscQueue &) = delete;
    SpscQueue(SpscQueue &&) = delete;
    SpscQueue &operator=(SpscQueue &&) = delete;

    static constexpr std::size_t capacity() noexcept { return Capacity; }

    // Producer only. False when the queue is full; the item is not moved from.
    [[nodiscard]] bool try_push(T &&item) noexcept {
        const std::size_t tail = tail_.load(std::memory_order_relaxed);
        if (tail - head_.load(std::memory_order_acquire) == Capacity) {
            return false;
        }
        slots_[tail & kMask] = std::move(item);  // in range: masked, and bounds-checked
        tail_.store(tail + 1, std::memory_order_release);
        return true;
    }

    // Producer only. Copies, then pushes.
    [[nodiscard]] bool try_push(const T &item) noexcept(std::is_nothrow_copy_constructible_v<T>) {
        T copy(item);
        return try_push(std::move(copy));
    }

    // Consumer only. Empty optional when there is nothing to read.
    [[nodiscard]] std::optional<T> try_pop() noexcept {
        const std::size_t head = head_.load(std::memory_order_relaxed);
        if (head == tail_.load(std::memory_order_acquire)) {
            return std::nullopt;
        }
        std::optional<T> out(std::move(slots_[head & kMask]));
        head_.store(head + 1, std::memory_order_release);
        return out;
    }

    // Either thread. A moment's reading: it may be stale as soon as it returns.
    [[nodiscard]] std::size_t size_approx() const noexcept {
        return tail_.load(std::memory_order_acquire) - head_.load(std::memory_order_acquire);
    }

private:
    static constexpr std::size_t kMask = Capacity - 1;

    alignas(kCacheLine) std::atomic<std::size_t> head_{0};  // next slot to read
    alignas(kCacheLine) std::atomic<std::size_t> tail_{0};  // next slot to write
    alignas(kCacheLine) std::array<T, Capacity> slots_{};
};

}  // namespace jarvis

#endif  // JARVIS_SPSC_QUEUE_HPP

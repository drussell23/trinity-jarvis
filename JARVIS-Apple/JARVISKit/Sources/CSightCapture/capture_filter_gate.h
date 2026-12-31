/**
 * capture_filter_gate - which content filter a frame was captured under, and
 * whether the frame may be kept at all.
 *
 * A capture stream sees only what its content filter lets through: the
 * windows of the applications in its scope (fast_capture_stream.mm). The
 * scope changes while the stream runs -- an application starts, the user
 * declares one off limits, a private window opens -- and ScreenCaptureKit
 * applies a new filter some time after it is asked to. A frame captured in
 * between shows what the OLD filter let through. So:
 *
 *   begin()     a stream is about to start under a filter. No frame of a
 *               stream can be under a filter older than the one it starts
 *               with, so the gate is open before the first frame can arrive:
 *               a stream's first frame may be its only one for a long time
 *               (a window that does not change), and must not be lost to the
 *               moment between the source starting and its saying so.
 *   request()   a change is asked for. From this call on NO frame is kept.
 *   confirm()   the capture source says the change of that epoch is applied,
 *               and the time after which a frame's display time proves it
 *               (the ring's clock, in ns: the one display times are on). That is LATER than the
 *               confirmation itself: a frame is stamped with the refresh it
 *               is shown at, up to one refresh interval after it was
 *               composed, so the caller adds that lead (fast_capture_stream:
 *               display_lead). Only the newest request's confirmation counts:
 *               an older one that answers late opens nothing.
 *   admit()     a frame arrived. It is kept only when the newest change is
 *               confirmed AND the frame was displayed after the confirmation
 *               (frames already queued when the filter changed were captured
 *               under the old one). A frame that does not say when it was
 *               displayed is never the proof. Once one frame has proved the
 *               new filter, the frames after it are under it too.
 *
 * Everything else is QUARANTINED: not written, not read, not sent -- it never
 * exists for any reader. A change that is never confirmed keeps the gate
 * shut: the stream delivers nothing rather than something unfiltered.
 *
 * Epochs start at 1 and only rise; 0 is "no epoch" (admit's refusal).
 * Lock-free: request() and confirm() come from the stream's owner and the
 * capture source's completion queue, admit() from the capture queue.
 * No platform types: the same gate serves any capture backend.
 */

#pragma once

#include <atomic>
#include <cstdint>

namespace jarvis { namespace vision { namespace scope {

class FilterGate {
public:
    /** A stream starts under a filter; its epoch, confirmed already. Called
     *  BEFORE the source is started: every frame the stream then delivers is
     *  under this filter (one that says when it was displayed proves it). */
    uint64_t begin() {
        uint64_t epoch = request();
        confirm(epoch, 0);
        return epoch;
    }

    /** A change of the filter is asked for; its epoch. Shuts the gate. */
    uint64_t request() {
        return requested_.fetch_add(1, std::memory_order_acq_rel) + 1;
    }

    /** The capture source applied the filter of *epoch*; a frame displayed
     *  after *host_time* can only have been composed under it. False when a
     *  newer change has been asked for since (it opens nothing). */
    bool confirm(uint64_t epoch, uint64_t host_time) {
        if (epoch == 0 || epoch != requested_.load(std::memory_order_acquire)) return false;
        confirmed_at_.store(host_time, std::memory_order_release);
        applied_.store(epoch, std::memory_order_release);
        return true;
    }

    /** The epoch a frame displayed at *display_time* is kept under; 0: quarantined. */
    uint64_t admit(uint64_t display_time) {
        uint64_t applied = applied_.load(std::memory_order_acquire);
        if (applied == 0 || applied != requested_.load(std::memory_order_acquire)) return refuse();
        if (proved_.load(std::memory_order_acquire) != applied) {
            // (A frame that does not say when it was displayed says 0: never after a confirmation.)
            if (display_time <= confirmed_at_.load(std::memory_order_acquire)) return refuse();
            proved_.store(applied, std::memory_order_release);
        }
        // A change asked for while this frame was being judged: the frame was
        // displayed under the filter it proved, so it stays under that epoch.
        return applied;
    }

    /** Whether *epoch* is the filter in force: confirmed, and none asked for
     *  since. For a picture taken on request through that very filter: its
     *  epoch is known, so its display time is not asked. It proves nothing
     *  for the frames already queued. */
    bool in_force(uint64_t epoch) const { return epoch != 0 && applied() == epoch && requested() == epoch; }

    uint64_t requested() const { return requested_.load(std::memory_order_acquire); }
    uint64_t applied() const { return applied_.load(std::memory_order_acquire); }
    uint64_t quarantined() const { return quarantined_.load(std::memory_order_acquire); }
    /** Whether frames are being kept: the newest change is confirmed. */
    bool open() const { uint64_t a = applied(); return a != 0 && a == requested(); }

private:
    uint64_t refuse() { quarantined_.fetch_add(1, std::memory_order_acq_rel); return 0; }

    std::atomic<uint64_t> requested_{0};     // the newest change asked for
    std::atomic<uint64_t> applied_{0};       // the newest change the source confirmed
    std::atomic<uint64_t> confirmed_at_{0};  // when it confirmed it (the display-time clock)
    std::atomic<uint64_t> proved_{0};        // the epoch a frame displayed after its confirmation has proved
    std::atomic<uint64_t> quarantined_{0};   // frames refused
};

}}}  // namespace jarvis::vision::scope

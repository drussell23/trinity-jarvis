/**
 * Fast Screen Capture Streaming Engine for JARVIS Vision System
 * Persistent ScreenCaptureKit streams for continuous 60 FPS surveillance
 *
 * Design Principles:
 * - Persistent streaming: Keep SCStream alive for continuous capture
 * - Thread-safe frame buffering: Lock-free queues for max throughput
 * - Async/await friendly: Python asyncio compatible
 * - Zero-copy when possible: Direct buffer access
 * - Dynamic configuration: No hardcoded values
 * - Resource efficient: Automatic cleanup and memory management
 */

#ifndef JARVIS_FAST_CAPTURE_STREAM_H
#define JARVIS_FAST_CAPTURE_STREAM_H

#include "window_info.h"
#include <chrono>
#include <cstdint>
#include <functional>
#include <memory>
#include <unordered_map>
#include <optional>
#include <queue>
#include <string>
#include <utility>
#include <vector>
#include <atomic>
#include <condition_variable>

namespace jarvis {
namespace vision {

/**
 * Frame from continuous stream
 */
struct StreamFrame {
    std::vector<uint8_t> data;  // Raw BGRA or compressed data
    int width = 0;
    int height = 0;
    int channels = 4;  // BGRA
    std::string format = "raw";  // "raw", "jpeg", "png"

    uint64_t frame_number = 0;
    std::chrono::steady_clock::time_point timestamp;
    std::chrono::microseconds capture_latency{0};

    bool gpu_accelerated = false;
    size_t memory_used = 0;
};

struct FrameChange;                  // frame_change.h

/**
 * Stream configuration
 */
struct StreamConfig {
    // Target FPS (1-60)
    int target_fps = 30;

    // Frame buffer size (0 = unbounded, careful with memory!)
    size_t max_buffer_size = 10;  // Keep last 10 frames

    // Output format
    std::string output_format = "raw";  // "raw" for zero-copy, "jpeg"/"png" for compression
    int jpeg_quality = 85;

    // Performance
    bool use_gpu_acceleration = true;
    bool drop_frames_on_overflow = true;  // Drop oldest frames if buffer full

    // Frames with no new picture -- the capture source's status other than
    // complete (idle, blank, suspended, started, stopped), or complete with
    // no region changed -- are not written to this stream's ring (its
    // heartbeat still moves). Off by default: a reader that needs every
    // delivery keeps it.
    bool skip_idle_frames = false;

    // Capture options
    bool capture_cursor = false;
    bool capture_shadow = false;

    // Resolution scaling (1.0 = native, 0.5 = half, 2.0 = retina)
    float resolution_scale = 1.0;

    // Display capture (window_id == 0): the CGDirectDisplayID to capture;
    // 0 = the main display (CGMainDisplayID). The display is chosen by its id,
    // never by its position in ScreenCaptureKit's list.
    uint32_t display_id = 0;

    // The shared-memory ring this stream writes (one per stream, so two
    // streams -- the main display and JARVIS's ghost display -- never write
    // into one ring). POSIX shm name, at most 31 characters. EMPTY (the
    // default): this stream writes no ring and its frames reach get_frame().
    // A stream that names no ring can never write into another stream's --
    // the main display's ring is written only by the stream that names it
    // (frame_pipeline, through shm_frame_reader.ring_name()).
    std::string shm_name;
    // The folder of the ring's wake channel to readers in other processes ("": only in this one).
    std::string wake_dir;

    // The capture scope: the applications whose windows this stream may
    // capture, as bundle identifiers (compared without case). A display
    // stream shows ONLY the windows of the running applications named here --
    // an application that is not named (one just started, one whose windows
    // must never be seen) is not in the picture at all, from its first frame;
    // a window stream starts only when its window's application is named.
    // NOT SET (the default): the stream does not start -- nothing is captured
    // without a scope. Who may be named is the caller's authority
    // (backend/vision/capture_scope.py: protected_apps), never this code's.
    std::optional<std::vector<std::string>> capture_scope;
    // Windows left out although their application is in the scope (window ids).
    std::vector<uint32_t> scope_except_windows;
    // The longest the capture source may take to say what can be shared
    // (applications, windows, displays), in milliseconds.
    uint32_t content_timeout_ms = 1000;

    // Callbacks
    std::function<void(const StreamFrame&)> frame_callback;  // Called on each frame
    std::function<void(const std::string&)> error_callback;
    // The ring's first picture under a filter (its epoch), once for each; and
    // the stream's state (shm_frame_bridge.h StreamState) when the source stops it.
    std::function<void(uint64_t)> kept_callback;
    std::function<void(uint32_t)> stopped_callback;
    // A new picture went into the ring, told on the capture queue after
    // kept_callback. Its pixels are there only while this runs.
    std::function<void(const FrameChange&)> changed_callback;
};

/**
 * Stream statistics. For a stream that writes a frame ring (shm_name) they
 * are the ring's own: total_frames and bytes_processed are the frames it
 * committed, and the latencies are how long after its display time a frame
 * arrived (both on the ring's one clock) -- negative for a frame that arrived
 * before the screen refresh it is shown at. For the buffer path they are
 * get_frame()'s.
 */
struct StreamStats {
    uint64_t total_frames = 0;
    uint64_t dropped_frames = 0;
    double actual_fps = 0.0;
    double avg_latency_ms = 0.0;
    double min_latency_ms = 0.0;
    double max_latency_ms = 0.0;
    size_t current_buffer_size = 0;
    size_t peak_buffer_size = 0;
    uint64_t bytes_processed = 0;
    // Ring frames that arrived before their display time (the refresh they are shown at).
    uint64_t early_frames = 0;
    std::chrono::steady_clock::time_point stream_start_time;
    bool is_active = false;
};

/**
 * Continuous capture stream for a single window
 * Manages persistent SCStream with frame buffering
 */
class CaptureStream {
public:
    CaptureStream(uint32_t window_id, const StreamConfig& config = {});
    ~CaptureStream();

    // Disable copying
    CaptureStream(const CaptureStream&) = delete;
    CaptureStream& operator=(const CaptureStream&) = delete;

    // Allow moving
    CaptureStream(CaptureStream&&) noexcept;
    CaptureStream& operator=(CaptureStream&&) noexcept;

    // ===== Stream Control =====
    bool start();
    void stop();
    bool is_active() const;
    // Why the last start() failed, when it said why ("" otherwise).
    std::string last_error() const;
    // What the stream's ring says it is doing (shm_frame_bridge.h StreamState;
    // a stream that names no ring: its stopped state).
    uint32_t stream_state() const;

    // ===== Frame Access =====

    /**
     * Get latest frame (blocking with timeout)
     * Returns nullptr if no frame available within timeout
     */
    std::unique_ptr<StreamFrame> get_frame(std::chrono::milliseconds timeout = std::chrono::milliseconds(100));

    /**
     * Get latest frame (non-blocking)
     * Returns nullptr if no frame available
     */
    std::unique_ptr<StreamFrame> try_get_frame();

    /**
     * Peek at latest frame without removing from buffer
     */
    const StreamFrame* peek_latest() const;

    /**
     * Get all available frames (drains buffer)
     */
    std::vector<StreamFrame> get_all_frames();

    // ===== Statistics =====
    StreamStats get_stats() const;
    void reset_stats();

    // ===== Capture scope =====

    /**
     * The applications the capture source can share now, each as (bundle
     * identifier as macOS spells it, process id); those without a bundle
     * identifier are left out (they can never be named in a scope). What the
     * source answered is also what the NEXT filter is built from -- start()
     * or set_scope() -- so a scope decided from this answer costs one
     * question, not two. Blocks at most StreamConfig::content_timeout_ms;
     * throws std::runtime_error when the source does not say.
     */
    std::vector<std::pair<std::string, int32_t>> capturable_applications();

    /**
     * Change the running stream's capture scope (StreamConfig::capture_scope,
     * scope_except_windows). What the new scope takes OUT -- an application
     * no longer named, a window newly left out -- is in no frame from this
     * call on; what it only adds waits for the filter's swap. While the
     * capture source swaps the filter, and until a frame displayed after its
     * confirmation arrives, every frame is quarantined: never written, never
     * readable (capture_filter_gate.h). Returns the change's epoch, or 0 with
     * last_error(): once the gate is shut (something was taken out, or the
     * swap was asked for) a failed change leaves it shut, and the stream
     * delivers nothing until a later change succeeds.
     */
    uint64_t set_scope(const std::vector<std::string>& bundle_ids,
                       const std::vector<uint32_t>& except_windows,
                       uint32_t timeout_ms);
    /**
     * Keep no frame from now on, until a later set_scope is confirmed: for a
     * caller that has just learned the scope is wrong (an application in it
     * became off limits) and has yet to work out the new one. Never blocks.
     */
    uint64_t quarantine();
    /**
     * Change how often the running stream may deliver a frame (the capture
     * source's minimum frame interval, 1/fps), in place: no restart, and the
     * ring, the scope and the gate stay as they are. Waits for the source's
     * confirmation at most *timeout_ms*. False with last_error() when the
     * stream is not running, *fps* is under 1, or the source refuses or does
     * not answer: the stream then keeps the rate it had.
     */
    bool set_frame_rate(int fps, uint32_t timeout_ms);
    /**
     * Put one picture in the ring, taken now through the filter of *epoch*:
     * the source delivers only what changes, and a still screen nothing.
     * Never blocks for the picture; kept_callback says when it is there.
     * Nothing happens when that filter is not the one in force.
     */
    void seed(uint64_t epoch);
    /**
     * Put a picture taken now in the ring, for a reader that must know when it was taken: its
     * display time is when it was asked for and its capture time when it came, on the ring's
     * clock, so it was taken between the two. It is no change of the screen: nobody is woken.
     * Taken through the filter in force; nothing happens when there is none. Never blocks.
     */
    void take_now();
    // The last failure as a stream state, when the source gave a code (STATE_STARTING: none).
    uint32_t failure_state() const;
    // How many running applications the last filter shows.
    size_t applications_shown() const;
    // The newest change of the scope the capture source confirmed (0: none).
    uint64_t filter_epoch() const;
    // Frames quarantined so far.
    uint64_t quarantined() const;

    // ===== Configuration =====
    void update_config(const StreamConfig& config);
    StreamConfig get_config() const;

    // ===== Window Info =====
    uint32_t get_window_id() const;
    WindowInfo get_window_info() const;

private:
    class Impl;
    std::unique_ptr<Impl> pImpl;
};

/**
 * Stream manager for multiple concurrent streams
 * Manages multiple windows simultaneously (God Mode)
 */
class StreamManager {
public:
    StreamManager();
    ~StreamManager();

    // ===== Stream Management =====

    /**
     * Create and start a new stream
     * Returns stream ID (unique identifier)
     */
    std::string create_stream(uint32_t window_id, const StreamConfig& config = {});

    /**
     * Create stream from window name
     */
    std::string create_stream_by_name(const std::string& app_name,
                                     const std::string& window_title = "",
                                     const StreamConfig& config = {});

    /**
     * Stop and destroy a stream
     */
    void destroy_stream(const std::string& stream_id);

    /**
     * Stop all streams
     */
    void destroy_all_streams();

    // ===== Frame Access =====

    /**
     * Get frame from specific stream
     */
    std::unique_ptr<StreamFrame> get_frame(const std::string& stream_id,
                                          std::chrono::milliseconds timeout = std::chrono::milliseconds(100));

    /**
     * Get frames from all active streams
     * Returns map of stream_id -> frame
     */
    std::unordered_map<std::string, StreamFrame> get_all_frames(
        std::chrono::milliseconds timeout = std::chrono::milliseconds(100));

    // ===== Stream Info =====
    std::vector<std::string> get_active_stream_ids() const;
    StreamStats get_stream_stats(const std::string& stream_id) const;
    std::unordered_map<std::string, StreamStats> get_all_stats() const;

    // ===== Resource Management =====
    size_t get_active_stream_count() const;
    size_t get_total_memory_usage() const;
    void set_max_concurrent_streams(size_t max);

private:
    class Impl;
    std::unique_ptr<Impl> pImpl;
};

// ===== Utility Functions =====

/**
 * Check if ScreenCaptureKit is available
 * Requires macOS 12.3+
 */
bool is_screencapturekit_available();


/**
 * Get recommended FPS based on window size and system capabilities
 */
int get_recommended_fps(int width, int height, bool gpu_available = true);

/**
 * Estimate memory usage for stream configuration
 */
size_t estimate_stream_memory(const StreamConfig& config, int width, int height);

} // namespace vision
} // namespace jarvis

#endif // JARVIS_FAST_CAPTURE_STREAM_H

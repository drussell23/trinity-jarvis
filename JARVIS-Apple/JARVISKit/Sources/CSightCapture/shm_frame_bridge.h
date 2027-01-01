/**
 * The shared-memory frame ring: one writer (a capture stream), readers in the
 * same process or another, and ONE definition of its layout -- this file. The
 * Python side never spells an offset: it reads through RingReader (bound in
 * python_stream_bindings.cpp), so the two sides cannot drift apart.
 *
 * Layout v6: every time in the ring is on ONE clock, in nanoseconds --
 * steady_now_ns(): on macOS the host's uptime clock (mach absolute time),
 * which is the clock ScreenCaptureKit stamps a frame's display time on and
 * the clock Python's time.monotonic_ns() reads; a slot's display_time_ns is
 * that display time converted (host_time_ns), so capture_ns - display_time_ns
 * is how long after its display the frame reached the ring -- negative when
 * it arrived before the refresh it is shown at. (Before v6 the ring was on
 * the C++ steady clock, which on macOS also counts time asleep, and the
 * display time was kept in mach ticks: the two could not be subtracted.)
 * v5 added the content filter each frame was captured under: the
 * epoch in its slot, the newest epoch applied and the count of frames refused
 * while a change of the filter was in flight -- capture_filter_gate.h). v4
 * added, per slot, the number of the frame in it and whether
 * its picture changed -- so a reader can ask what changed since a frame,
 * every frame of it, without copying a pixel: changes_since). v3 added the
 * stream's lifecycle state, its last error, the count of deliveries, and each
 * frame's size as delivered:
 *   [RingHeader, padded to HEADER_BYTES (a whole page, so every slot starts
 *    on a page)]
 *     magic, version, header_size, slot_count, width, height, channels,
 *     frame_size, writer_pid, slot_meta_size
 *     frame_counter   -- frames committed (monotonic)
 *     latest_index    -- the slot holding the newest committed frame
 *     write_index     -- the slot the writer fills next
 *     heartbeat_ns    -- the writer's last delivery from the capture source,
 *                        a frame written or not (filled from part 2)
 *     content_seq     -- frames whose picture changed (filled from part 2)
 *     filter_epoch    -- the newest change of the content filter the source confirmed
 *     quarantined     -- frames refused while a change of the filter was in flight
 *     slots[RING_SIZE] -- per slot: its seqlock and what the frame is
 *   [slot 0 .. slot RING_SIZE-1: frame_size bytes each]
 *
 * Torn reads are impossible by construction: each slot has a SEQLOCK. The
 * writer makes the slot's sequence odd, writes the pixels and the slot's
 * metadata, then makes it even again (release); a reader takes the sequence
 * (acquire), copies, fences (acquire) and takes it again -- equal and even,
 * the copy is one whole frame; otherwise it reads the newest slot again. The
 * reader always COPIES: a view into a slot (what the reader used to hand out)
 * is overwritten under its holder once the writer comes round the ring.
 *
 * Readers WAIT on an event, never a poll: each writer keeps a wake channel (a
 * non-blocking pipe, in this process's registry by ring name). A commit
 * writes one byte only when none is pending (an atomic flag), so the capture
 * thread never blocks and a burst of frames is one wake; the reader clears
 * the flag BEFORE reading the ring, so a frame committed after it read is
 * always a new wake. The writer closing its end is the reader's end of file:
 * the stream is gone. The heartbeat moves on every delivery from the capture
 * source -- a frame written or not -- and content_seq only on a frame whose
 * picture changed.
 *
 * Two streams never write one ring: a writer CREATES its ring exclusively
 * (O_EXCL). A ring that exists is reclaimed only when its writer is dead --
 * read from the header, of this layout or the one before it -- and refused
 * while it lives. (A name per process would not need that, but macOS cannot
 * list shared-memory segments: a crashed writer's ring under a name nobody
 * asks for again could never be found and unlinked.)
 */

#pragma once

#include <atomic>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_map>
#include <utility>

#ifdef __APPLE__
#include <fcntl.h>
#include <signal.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <mach/mach_time.h>
#endif

namespace jarvis { namespace vision { namespace shm {

static constexpr uint32_t RING_MAGIC = 0x4A465242;   // "JFRB"
static constexpr uint32_t RING_VERSION = 6;
static constexpr uint32_t RING_SIZE = 5;              // slots: headroom for ScreenCaptureKit's bursts
static constexpr uint32_t MAX_DIRTY_RECTS = 16;       // per frame; more set FLAG_DIRTY_OVERFLOW

// SlotMeta.flags
static constexpr uint32_t FLAG_DIRTY_OVERFLOW = 1u << 0;   // more changed regions than fit: treat as whole
static constexpr uint32_t FLAG_STATUS_GIVEN = 1u << 1;     // status is the source's (0 is its "complete")
static constexpr uint32_t FLAG_DIRTY_GIVEN = 1u << 2;      // the source said which regions changed
static constexpr uint32_t FLAG_PICTURE_CHANGED = 1u << 3;  // picture_changed() held for it (content_seq moved)

// The first layout, for reclaiming a ring a writer of it left: its writer's
// pid was the u32 at this offset. (v2 and later carry the magic, and the pid
// at RingHeader::writer_pid.)
static constexpr size_t V1_WRITER_PID_OFFSET = 36;

// RingHeader.stream_state: what the capture stream is doing, as the capture
// source last said. Only STOPPED_ERROR (and a stream found wedged) may be
// recovered by starting it again; USER_STOPPED and PERMISSION_DENIED never are.
enum StreamState : uint32_t {
    STATE_STARTING = 0,           // the ring exists; nothing delivered yet
    STATE_ACTIVE = 1,             // the source is delivering
    STATE_INACTIVE = 2,           // every window a window stream shares is closed (it resumes on reopening)
    STATE_USER_STOPPED = 3,       // the user stopped the capture (the system's stop-sharing control)
    STATE_PERMISSION_DENIED = 4,  // capture is not authorised (declined, or missing entitlements)
    STATE_STOPPED_ERROR = 5,      // the source stopped with an error
    STATE_STOPPED = 6,            // its owner stopped it
};

// ScreenCaptureKit's stop codes that settle a state (SCError.h, SCStreamErrorDomain;
// fast_capture_stream.mm asserts each equals the SDK's).
static constexpr long SCK_USER_DECLINED = -3801;
static constexpr long SCK_MISSING_ENTITLEMENTS = -3803;
static constexpr long SCK_USER_STOPPED = -3817;

/** What a stop means for the stream: the user stopping it, or capture not
 *  being authorised, is never answered by starting it again; any other
 *  stop (another domain, or another code) is an error -- recoverable. */
inline uint32_t state_of_stop(bool sck_domain, long code) {
    if (sck_domain) {
        if (code == SCK_USER_STOPPED) return STATE_USER_STOPPED;
        if (code == SCK_USER_DECLINED || code == SCK_MISSING_ENTITLEMENTS) return STATE_PERMISSION_DENIED;
    }
    return STATE_STOPPED_ERROR;
}

struct DirtyRect { float x, y, w, h; };

struct SlotMeta {
    std::atomic<uint64_t> seq;       // even: committed; odd: being written
    uint64_t counter;                // the frame's number: frame_counter once it was committed (0: none yet)
    uint64_t capture_ns;             // the writer's clock when the frame arrived
    uint64_t display_time_ns;        // when the capture source displayed it, on the ring's clock (0: not given)
    uint32_t width;                  // the frame as written (the ring's pixels)
    uint32_t height;
    uint32_t source_width;           // the buffer as the source delivered it (0: not given)
    uint32_t source_height;
    uint32_t status;                 // the capture source's frame status (FLAG_STATUS_GIVEN says it was given)
    uint32_t flags;                  // FLAG_*
    float content_x, content_y, content_w, content_h;   // the content's rect in the frame (0s: whole)
    float content_scale;             // content points -> frame pixels (0: not given)
    float scale_factor;              // display backing scale (0: not given)
    uint32_t dirty_count;            // valid entries of dirty[]
    uint32_t reserved;
    uint64_t filter_epoch;           // the content filter the frame was captured under (0: not said)
    DirtyRect dirty[MAX_DIRTY_RECTS];
};

struct RingHeader {
    std::atomic<uint32_t> magic;     // RING_MAGIC once the writer has initialised the ring
    uint32_t version;
    uint32_t header_size;            // where slot 0's pixels begin
    uint32_t slot_count;
    uint32_t width;
    uint32_t height;
    uint32_t channels;
    uint32_t frame_size;
    uint32_t writer_pid;
    uint32_t slot_meta_size;
    std::atomic<uint64_t> frame_counter;
    std::atomic<uint32_t> latest_index;
    uint32_t write_index;
    std::atomic<uint64_t> heartbeat_ns;
    std::atomic<uint64_t> content_seq;
    std::atomic<uint64_t> beat_count;        // deliveries from the source, a frame written or not
    std::atomic<uint32_t> stream_state;      // StreamState
    std::atomic<int32_t> last_error_code;    // the source's error code with the last stop (0: none)
    std::atomic<uint64_t> filter_epoch;      // the newest content filter the source confirmed (0: none said)
    std::atomic<uint64_t> quarantined;       // frames refused while a change of the filter was in flight
    SlotMeta slots[RING_SIZE];
};

static_assert(std::atomic<uint64_t>::is_always_lock_free, "the ring's counters must be lock-free across processes");
static_assert(std::atomic<uint32_t>::is_always_lock_free, "the ring's indexes must be lock-free across processes");

#ifdef __APPLE__
inline size_t page_size() { long p = sysconf(_SC_PAGESIZE); return p > 0 ? static_cast<size_t>(p) : 4096; }
#else
inline size_t page_size() { return 4096; }
#endif

/** The header's size on disk: RingHeader rounded up to whole pages. */
inline size_t header_bytes() {
    size_t page = page_size();
    return ((sizeof(RingHeader) + page - 1) / page) * page;
}

/** What a ring under a name is, by its writer: dead (reclaimable), alive, or not readable. */
enum class Owner { Dead, Alive, Unreadable };

#ifdef __APPLE__
inline Owner owner_of(const char* name, uint32_t* pid_out) {
    *pid_out = 0;
    int fd = shm_open(name, O_RDONLY, 0);
    if (fd < 0) return Owner::Unreadable;
    struct stat st{};
    if (fstat(fd, &st) != 0) { ::close(fd); return Owner::Unreadable; }
    size_t size = static_cast<size_t>(st.st_size);
    uint32_t pid = 0;
    if (size >= sizeof(uint32_t) * 2) {
        size_t span = size < header_bytes() ? size : header_bytes();
        void* p = mmap(nullptr, span, PROT_READ, MAP_SHARED, fd, 0);
        if (p != MAP_FAILED) {
            auto* h = static_cast<const RingHeader*>(p);
            if (span >= offsetof(RingHeader, writer_pid) + sizeof(uint32_t)
                    && h->magic.load(std::memory_order_acquire) == RING_MAGIC) {
                pid = h->writer_pid;
            } else if (span >= V1_WRITER_PID_OFFSET + sizeof(uint32_t)) {
                std::memcpy(&pid, static_cast<const uint8_t*>(p) + V1_WRITER_PID_OFFSET, sizeof(pid));
            }
            munmap(p, span);
        }
    }
    ::close(fd);
    *pid_out = pid;
    // No pid: created and never initialised (its creator died between creating
    // and stamping it) or truncated: nothing lives in it.
    if (pid == 0) return Owner::Dead;
    if (kill(static_cast<pid_t>(pid), 0) == 0) return Owner::Alive;
    return errno == ESRCH ? Owner::Dead : Owner::Alive;   // EPERM: another user's live process
}
#endif

/** The ring's clock, in nanoseconds: the one every time in the ring is on --
 *  capture times, display times, the heartbeat. On macOS the host's uptime
 *  clock (mach absolute time): what ScreenCaptureKit stamps display times on
 *  and what Python's time.monotonic_ns() reads. Elsewhere the steady clock
 *  (which is Python's monotonic clock there). */
inline uint64_t steady_now_ns() {
#ifdef __APPLE__
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
#else
    return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count());
#endif
}

/** A host time as the capture source gives it (macOS: mach absolute time, in
 *  ticks) on the ring's clock, in nanoseconds. 0 stays 0 (not given). */
inline uint64_t host_time_ns(uint64_t host_time) {
#ifdef __APPLE__
    static const mach_timebase_info_data_t base = [] {
        mach_timebase_info_data_t info;
        mach_timebase_info(&info);
        return info;
    }();
    return static_cast<uint64_t>(static_cast<__uint128_t>(host_time) * base.numer / base.denom);
#else
    return host_time;
#endif
}

/** What a writer's deliveries have been, for the stream's statistics: how
 *  long after its display time each frame arrived, SIGNED. The capture
 *  source stamps a frame with the screen refresh it is shown at, so a frame
 *  can arrive before that moment (measured 2026-12-11: a third of frames, by
 *  up to 8.6 ms on a 60 Hz panel): that is a negative figure, counted as
 *  early, never clamped. Written by the one writer thread, read by anyone. */
struct DeliveryStats {
    std::atomic<uint64_t> timed{0};          // frames that said when they were displayed
    std::atomic<uint64_t> early{0};          // ... of which arrived before that moment
    std::atomic<int64_t> latency_sum_ns{0};
    std::atomic<int64_t> latency_min_ns{INT64_MAX};
    std::atomic<int64_t> latency_max_ns{INT64_MIN};

    void note(uint64_t capture_ns, uint64_t display_time_ns) {
        if (display_time_ns == 0) return;
        int64_t took = static_cast<int64_t>(capture_ns - display_time_ns);   // wraps to the signed difference
        timed.fetch_add(1, std::memory_order_relaxed);
        if (took < 0) early.fetch_add(1, std::memory_order_relaxed);
        latency_sum_ns.fetch_add(took, std::memory_order_relaxed);
        if (took < latency_min_ns.load(std::memory_order_relaxed)) latency_min_ns.store(took, std::memory_order_relaxed);
        if (took > latency_max_ns.load(std::memory_order_relaxed)) latency_max_ns.store(took, std::memory_order_relaxed);
    }
};

/** What the capture source said about a frame, written into its slot. */
struct FrameInfo {
    uint32_t status = 0;             // the source's frame status (when status_given)
    bool status_given = false;
    bool dirty_given = false;        // the source said which regions changed (dirty_count may be 0)
    uint64_t display_time_ns = 0;    // when the source displayed it, on the ring's clock (host_time_ns; 0: not said)
    uint64_t filter_epoch = 0;       // the content filter it was captured under (capture_filter_gate.h; 0: not said)
    float content_x = 0, content_y = 0, content_w = 0, content_h = 0;
    float content_scale = 0, scale_factor = 0;
    uint32_t dirty_count = 0;        // entries of dirty[] filled (the ring's pixels)
    bool dirty_overflow = false;     // the source gave more than fit: treat the frame as changed throughout
    bool changed = true;             // the picture changed (content_seq moves, readers are woken)
    uint32_t source_width = 0, source_height = 0;   // the buffer as delivered
    DirtyRect dirty[MAX_DIRTY_RECTS];
};

// The capture source's status for a frame that carries a new picture
// (ScreenCaptureKit's SCFrameStatusComplete; fast_capture_stream.mm asserts it).
static constexpr uint32_t STATUS_COMPLETE = 0;

/** A region of change: finite, and of positive size. (ScreenCaptureKit also
 *  reports regions of no area: measured 2026-11-24, macOS 26.6.2.) */
inline bool is_change_region(double x, double y, double w, double h) {
    // (Needs IEEE semantics: no -ffast-math for what includes this -- CMakeLists.txt.)
    return std::isfinite(x) && std::isfinite(y) && std::isfinite(w) && std::isfinite(h) && w > 0 && h > 0;
}

/** The source said this region changed: kept when it is a region of change;
 *  more than fit marks the frame changed throughout (overflow). */
inline void add_dirty(FrameInfo& info, double x, double y, double w, double h) {
    if (!is_change_region(x, y, w, h)) return;
    if (info.dirty_count >= MAX_DIRTY_RECTS) { info.dirty_overflow = true; return; }
    info.dirty[info.dirty_count++] = {(float)x, (float)y, (float)w, (float)h};
}

/** THE rule for whether a delivery is a new picture: a complete frame (or
 *  one whose status was not said) whose changed regions were not said, or
 *  include a region of change, or overflowed -- or that is the FIRST picture
 *  of its ring (*has_picture* false: ShmFrameWriter::has_picture). Nothing
 *  came before a first frame, so the source may say nothing changed in it;
 *  for a window that does not change it is the only frame there will be
 *  (live 2026-12-11: such a stream's ring stayed empty). Anything else is a
 *  heartbeat: no content_seq, no wake. */
inline bool picture_changed(const FrameInfo& info, bool has_picture) {
    bool complete = !info.status_given || info.status == STATUS_COMPLETE;
    return complete && (!has_picture || !info.dirty_given || info.dirty_count > 0 || info.dirty_overflow);
}

/** Say that *info*'s picture was taken because a reader asked at *asked_ns*: that is its display
 *  time (it was taken no earlier), and it is no change of the screen, except as a ring's first. */
inline void taken_on_request(FrameInfo& info, uint64_t asked_ns, bool has_picture) {
    info.display_time_ns = asked_ns;
    info.status = STATUS_COMPLETE;
    info.status_given = info.dirty_given = true;
    info.changed = picture_changed(info, has_picture);
}

/** What a reader writes to the writer. Not in the ring, which readers map
 *  read-only: in the wake channel, or in a file both processes map. */
struct ReaderNotes {
    // A reader asked to be woken by the next delivery, a frame written or not:
    // its on-demand liveness check (beat() answers it).
    std::atomic<bool> probe{false};
    // The longest gap between two deliveries since a reader last took it (ns).
    std::atomic<uint64_t> beat_gap_max_ns{0};
};
static_assert(std::atomic<bool>::is_always_lock_free && std::atomic<uint64_t>::is_always_lock_free,
              "the notes are shared between processes");

/** A ring's wake channel. In one process: a pipe, and one byte is pending at
 *  most (the flag). Between two (*shared*): a named pipe and the notes' file,
 *  in a folder both know; the kernel closes a dead writer's end, so its
 *  readers see the end of file whatever ended it. */
struct WakeChannel {
    int read_fd = -1;
    int write_fd = -1;
    bool shared = false;
    std::atomic<bool> pending{false};
    ReaderNotes own;
    ReaderNotes* notes = &own;
    WakeChannel() = default;
    WakeChannel(const WakeChannel&) = delete;
    WakeChannel& operator=(const WakeChannel&) = delete;
    ~WakeChannel() {
#ifdef __APPLE__
        if (notes != &own) munmap(notes, sizeof(ReaderNotes));
        if (read_fd >= 0) ::close(read_fd);
        if (write_fd >= 0) ::close(write_fd);
#endif
    }
};

/** Where a ring's channel between two processes is: in the folder *dir*. */
struct WakePaths {
    std::string pipe, notes;
    WakePaths(const std::string& dir, const std::string& ring)
        : pipe(dir + "/" + ring.substr(ring.find_first_not_of('/')) + ".wake"),
          notes(dir + "/" + ring.substr(ring.find_first_not_of('/')) + ".notes") {}
};

#ifdef __APPLE__
/** Map the notes' file (made when *create*) into *wake*; false when it cannot be. */
inline bool map_notes(WakeChannel& wake, const std::string& path, bool create) {
    int fd = ::open(path.c_str(), O_RDWR | O_CLOEXEC | O_NOFOLLOW | (create ? O_CREAT | O_EXCL : 0), 0600);
    if (fd < 0) return false;
    struct stat st{};
    bool sized = create ? ftruncate(fd, sizeof(ReaderNotes)) == 0
                        : fstat(fd, &st) == 0 && st.st_size == static_cast<off_t>(sizeof(ReaderNotes));
    void* p = sized ? mmap(nullptr, sizeof(ReaderNotes), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0) : MAP_FAILED;
    ::close(fd);
    if (p == MAP_FAILED) return false;
    wake.notes = create ? new (p) ReaderNotes() : static_cast<ReaderNotes*>(p);
    wake.shared = true;
    return true;
}

/** The writer's end of a channel between processes, its files made anew (the
 *  ring is this writer's alone, so files already there are a dead one's).
 *  Opened for both directions: it waits for no reader, and a reader that
 *  leaves never makes a write a SIGPIPE. */
inline std::shared_ptr<WakeChannel> make_shared_wake(const WakePaths& paths) {
    ::unlink(paths.pipe.c_str());
    ::unlink(paths.notes.c_str());
    auto wake = std::make_shared<WakeChannel>();
    if (mkfifo(paths.pipe.c_str(), 0600) != 0) return nullptr;
    wake->write_fd = ::open(paths.pipe.c_str(), O_RDWR | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW);
    return wake->write_fd >= 0 && map_notes(*wake, paths.notes, true) ? wake : nullptr;
}

/** A reader's end of it; nullptr when there is none. */
inline std::shared_ptr<WakeChannel> open_shared_wake(const WakePaths& paths) {
    auto wake = std::make_shared<WakeChannel>();
    wake->read_fd = ::open(paths.pipe.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW);
    return wake->read_fd >= 0 && map_notes(*wake, paths.notes, false) ? wake : nullptr;
}
#endif

inline std::mutex& wake_lock() { static std::mutex lock; return lock; }
inline std::unordered_map<std::string, std::weak_ptr<WakeChannel>>& wake_registry() {
    static std::unordered_map<std::string, std::weak_ptr<WakeChannel>> registry;
    return registry;
}

class ShmFrameWriter {
public:
    // The ring is the one *name* says; there is no default ring to fall into.
    // *wake_dir*: the folder of its channel to readers in other processes; without
    // one, only a reader in this process can wait on it.
    explicit ShmFrameWriter(std::string name, std::string wake_dir = "")
        : name_(std::move(name)), wake_dir_(std::move(wake_dir)) {}
    ~ShmFrameWriter() { close(); }
    ShmFrameWriter(const ShmFrameWriter&) = delete;
    ShmFrameWriter& operator=(const ShmFrameWriter&) = delete;

    bool open(uint32_t width, uint32_t height, uint32_t channels = 4) {
        if (name_.empty()) { error_ = "no ring named: none is written"; return false; }
        if (shm_ptr_) return true;
        if (width == 0 || height == 0 || channels == 0) { error_ = "a ring of no pixels"; return false; }
#ifdef __APPLE__
        uint64_t frame_size = static_cast<uint64_t>(width) * height * channels;
        if (frame_size > UINT32_MAX) { error_ = "a frame too large for the ring"; return false; }
        size_t size = header_bytes() + static_cast<size_t>(frame_size) * RING_SIZE;

        // 0600: the frames are the user's screen; only this user's processes read them.
        int fd = shm_open(name_.c_str(), O_CREAT | O_EXCL | O_RDWR, 0600);
        if (fd < 0 && errno == EEXIST) {
            uint32_t pid = 0;
            Owner owner = owner_of(name_.c_str(), &pid);
            if (owner == Owner::Alive) {
                error_ = "the ring " + name_ + " is written by a live process (pid "
                         + std::to_string(pid) + ")";
                return false;
            }
            if (owner == Owner::Unreadable) {           // whose it is cannot be told: not taken
                error_ = "the ring " + name_ + " exists and cannot be read (" + std::strerror(errno)
                         + "): its writer cannot be told, so it is not reclaimed";
                return false;
            }
            shm_unlink(name_.c_str());           // its writer is gone: the ring is free
            fd = shm_open(name_.c_str(), O_CREAT | O_EXCL | O_RDWR, 0600);
        }
        if (fd < 0) { error_ = std::string("shm_open: ") + std::strerror(errno); return false; }
        if (ftruncate(fd, static_cast<off_t>(size)) < 0) {
            error_ = std::string("ftruncate: ") + std::strerror(errno);
            ::close(fd); shm_unlink(name_.c_str()); return false;
        }
        void* p = mmap(nullptr, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        if (p == MAP_FAILED) {
            error_ = std::string("mmap: ") + std::strerror(errno);
            ::close(fd); shm_unlink(name_.c_str()); return false;
        }
        shm_fd_ = fd; shm_ptr_ = p; shm_size_ = size;

        auto* h = header();
        // The owner first: a ring is never left without one that says whose it is.
        h->writer_pid = static_cast<uint32_t>(getpid());
        h->version = RING_VERSION;
        h->header_size = static_cast<uint32_t>(header_bytes());
        h->slot_count = RING_SIZE;
        h->width = width; h->height = height; h->channels = channels;
        h->frame_size = static_cast<uint32_t>(frame_size);
        h->slot_meta_size = static_cast<uint32_t>(sizeof(SlotMeta));
        h->frame_counter.store(0, std::memory_order_relaxed);
        h->latest_index.store(0, std::memory_order_relaxed);
        h->write_index = 0;
        h->heartbeat_ns.store(0, std::memory_order_relaxed);
        h->content_seq.store(0, std::memory_order_relaxed);
        h->beat_count.store(0, std::memory_order_relaxed);
        h->stream_state.store(STATE_STARTING, std::memory_order_relaxed);
        h->last_error_code.store(0, std::memory_order_relaxed);
        for (auto& slot : h->slots) {
            slot.seq.store(0, std::memory_order_relaxed);
        }
        if (!make_wake()) {
            error_ = "the wake channel of " + name_ + " cannot be made: " + std::strerror(errno);
            close();
            return false;
        }
        // Readers trust nothing before the magic: written last, released.
        std::atomic_thread_fence(std::memory_order_release);
        h->magic.store(RING_MAGIC, std::memory_order_release);
        error_.clear();
        return true;
#else
        error_ = "shared memory rings need macOS";
        return false;
#endif
    }

    /** A tight frame of exactly the ring's size. */
    void write_frame(const uint8_t* pixels, uint32_t size, uint64_t timestamp_ns, const FrameInfo* info = nullptr) {
        if (!shm_ptr_ || size < header()->frame_size) return;
        Slot s = begin();
        std::memcpy(s.pixels, pixels, header()->frame_size);
        commit(s, timestamp_ns, header()->width, header()->height, info);
    }

    /** A frame whose rows carry padding (bytesPerRow > width * channels), stripped as it is copied. */
    void write_frame_strided(const uint8_t* pixels, uint32_t width, uint32_t height, uint32_t src_stride,
                             uint64_t timestamp_ns, const FrameInfo* info = nullptr) {
        if (!shm_ptr_) return;
        auto* h = header();
        if (width != h->width || height != h->height) return;
        uint32_t tight_row = width * h->channels;
        Slot s = begin();
        for (uint32_t y = 0; y < height; y++) {
            std::memcpy(s.pixels + static_cast<size_t>(y) * tight_row, pixels + static_cast<size_t>(y) * src_stride,
                        tight_row);
        }
        commit(s, timestamp_ns, width, height, info);
    }

    /** A frame at a whole multiple (*factor*) of the ring's size, reduced as it is copied. */
    void write_frame_downsampled(const uint8_t* pixels, uint32_t src_width, uint32_t src_height,
                                 uint32_t src_stride, uint64_t timestamp_ns, uint32_t factor,
                                 const FrameInfo* info = nullptr) {
        if (!shm_ptr_ || factor == 0) return;
        auto* h = header();
        uint32_t dst_w = src_width / factor, dst_h = src_height / factor;
        if (dst_w != h->width || dst_h != h->height || h->channels != 4) return;
        uint32_t dst_row = dst_w * 4;
        Slot s = begin();
        for (uint32_t y = 0; y < dst_h; y++) {
            const uint8_t* src_row = pixels + static_cast<size_t>(y) * factor * src_stride;
            uint8_t* out = s.pixels + static_cast<size_t>(y) * dst_row;
            for (uint32_t x = 0; x < dst_w; x++) {
                std::memcpy(out + x * 4, src_row + static_cast<size_t>(x) * factor * 4, 4);
            }
        }
        commit(s, timestamp_ns, dst_w, dst_h, info);
    }

    /** A frame as the source delivered it: of the ring's size it is copied,
     *  a whole multiple of it (the display's backing scale) is reduced by that
     *  factor, its changed regions with it. Any other size is not written
     *  (False): never into a ring whose header says another size. */
    bool write_delivered(const uint8_t* pixels, uint32_t width, uint32_t height, uint32_t stride,
                         uint64_t timestamp_ns, FrameInfo& info) {
        if (!shm_ptr_) return false;
        uint32_t ring_w = header()->width, ring_h = header()->height;
        uint32_t factor = (ring_w && width % ring_w == 0) ? width / ring_w : 0;
        if (factor == 0 || height != ring_h * factor) return false;
        info.source_width = width;
        info.source_height = height;
        if (factor == 1) {
            if (stride == width * header()->channels) write_frame(pixels, stride * height, timestamp_ns, &info);
            else write_frame_strided(pixels, width, height, stride, timestamp_ns, &info);
            return true;
        }
        for (uint32_t i = 0; i < info.dirty_count; ++i) {
            auto& d = info.dirty[i];
            d = {d.x / factor, d.y / factor, d.w / factor, d.h / factor};
        }
        write_frame_downsampled(pixels, width, height, stride, timestamp_ns, factor, &info);
        return true;
    }

    /** The capture source delivered (a frame written or not): the heartbeat
     *  moves, a stream that had not delivered yet is active, and a reader's
     *  pending liveness check is answered with a wake. */
    void beat(uint64_t now_ns) {
        if (!shm_ptr_) return;
        auto* h = header();
        uint64_t before = h->heartbeat_ns.exchange(now_ns, std::memory_order_acq_rel);
        if (wake_ && before && now_ns > before) {
            uint64_t gap = now_ns - before, longest = wake_->notes->beat_gap_max_ns.load(std::memory_order_relaxed);
            while (gap > longest
                   && !wake_->notes->beat_gap_max_ns.compare_exchange_weak(longest, gap, std::memory_order_acq_rel)) {}
        }
        h->beat_count.fetch_add(1, std::memory_order_release);
        uint32_t starting = STATE_STARTING;
        h->stream_state.compare_exchange_strong(starting, STATE_ACTIVE, std::memory_order_acq_rel);
        if (wake_ && wake_->notes->probe.exchange(false, std::memory_order_acq_rel)) wake();
    }

    /** What the stream is doing now (the source's lifecycle): readers are woken to see it. */
    void set_state(uint32_t state, int32_t error_code = 0) {
        if (!shm_ptr_) return;
        auto* h = header();
        h->last_error_code.store(error_code, std::memory_order_release);
        h->stream_state.store(state, std::memory_order_release);
        wake();
    }

    uint32_t state() const { return shm_ptr_ ? header()->stream_state.load(std::memory_order_acquire) : 0; }

    /** What the stream's filter gate says (capture_filter_gate.h): the newest
     *  filter the source confirmed, and how many frames were refused so far. */
    void set_filter(uint64_t applied_epoch, uint64_t quarantined) {
        if (!shm_ptr_) return;
        header()->filter_epoch.store(applied_epoch, std::memory_order_release);
        header()->quarantined.store(quarantined, std::memory_order_release);
    }

    void close() {
#ifdef __APPLE__
        if (shm_ptr_) {
            uint32_t now = header()->stream_state.load(std::memory_order_acquire);
            // A stop the source gave a reason for keeps it; any other end is its owner's.
            if (now == STATE_STARTING || now == STATE_ACTIVE || now == STATE_INACTIVE) set_state(STATE_STOPPED);
        }
        if (wake_) {
            if (wake_->shared) {
                const WakePaths paths(wake_dir_, name_);
                ::unlink(paths.pipe.c_str());
                ::unlink(paths.notes.c_str());
            } else {
                std::lock_guard<std::mutex> guard(wake_lock());
                auto found = wake_registry().find(name_);
                if (found != wake_registry().end() && found->second.lock() == wake_) wake_registry().erase(found);
            }
            if (wake_->write_fd >= 0) { ::close(wake_->write_fd); wake_->write_fd = -1; }   // the readers' end of file
            wake_.reset();
        }
        if (shm_ptr_) { munmap(shm_ptr_, shm_size_); shm_ptr_ = nullptr; }
        if (shm_fd_ >= 0) { ::close(shm_fd_); shm_unlink(name_.c_str()); shm_fd_ = -1; }
#endif
    }

    bool is_open() const { return shm_ptr_ != nullptr; }
    const std::string& last_error() const { return error_; }
    const std::string& name() const { return name_; }

    // The ring's frame size, as opened (what each written frame must match).
    uint32_t width() const { return shm_ptr_ ? header()->width : 0; }
    uint32_t height() const { return shm_ptr_ ? header()->height : 0; }
    uint32_t channels() const { return shm_ptr_ ? header()->channels : 0; }
    uint32_t frame_size() const { return shm_ptr_ ? header()->frame_size : 0; }
    /** Frames committed so far (the ring's own count). */
    uint64_t committed() const { return shm_ptr_ ? header()->frame_counter.load(std::memory_order_acquire) : 0; }
    /** Whether a picture was ever written here (picture_changed: a ring's first is always new). */
    bool has_picture() const { return shm_ptr_ && header()->content_seq.load(std::memory_order_acquire) > 0; }
    /** How long after their display time its frames arrived (signed), and how many were early. */
    const DeliveryStats& deliveries() const { return deliveries_; }

private:
    DeliveryStats deliveries_;

    struct Slot { uint32_t index; SlotMeta* meta; uint8_t* pixels; };

    RingHeader* header() const { return static_cast<RingHeader*>(shm_ptr_); }

    Slot begin() {
        auto* h = header();
        uint32_t wi = h->write_index;
        SlotMeta* meta = &h->slots[wi];
        uint64_t seq = meta->seq.load(std::memory_order_relaxed);
        meta->seq.store(seq + 1, std::memory_order_relaxed);      // odd: being written
        std::atomic_thread_fence(std::memory_order_release);       // ... before any pixel is
        uint8_t* pixels = static_cast<uint8_t*>(shm_ptr_) + h->header_size + static_cast<size_t>(wi) * h->frame_size;
        return Slot{wi, meta, pixels};
    }

    void commit(const Slot& s, uint64_t timestamp_ns, uint32_t width, uint32_t height, const FrameInfo* info) {
        auto* h = header();
        SlotMeta* meta = s.meta;
        static const FrameInfo unknown{};               // nothing said: a picture, all of it new
        const FrameInfo& said = info ? *info : unknown;
        meta->counter = h->frame_counter.load(std::memory_order_relaxed) + 1;   // one writer: the next number
        meta->capture_ns = timestamp_ns;
        meta->width = width;
        meta->height = height;
        meta->source_width = said.source_width;
        meta->source_height = said.source_height;
        meta->status = said.status;
        meta->display_time_ns = said.display_time_ns;
        meta->filter_epoch = said.filter_epoch;
        meta->flags = (said.dirty_overflow ? FLAG_DIRTY_OVERFLOW : 0u) | (said.status_given ? FLAG_STATUS_GIVEN : 0u)
                      | (said.dirty_given ? FLAG_DIRTY_GIVEN : 0u) | (said.changed ? FLAG_PICTURE_CHANGED : 0u);
        meta->content_x = said.content_x; meta->content_y = said.content_y;
        meta->content_w = said.content_w; meta->content_h = said.content_h;
        meta->content_scale = said.content_scale; meta->scale_factor = said.scale_factor;
        uint32_t dirty = said.dirty_count < MAX_DIRTY_RECTS ? said.dirty_count : MAX_DIRTY_RECTS;
        meta->dirty_count = dirty;
        for (uint32_t i = 0; i < dirty; i++) meta->dirty[i] = said.dirty[i];
        uint64_t seq = meta->seq.load(std::memory_order_relaxed);
        meta->seq.store(seq + 1, std::memory_order_release);      // even: the whole frame is there
        h->latest_index.store(s.index, std::memory_order_release);
        if (said.changed) h->content_seq.fetch_add(1, std::memory_order_release);
        h->frame_counter.fetch_add(1, std::memory_order_release);
        h->write_index = (s.index + 1) % RING_SIZE;
        deliveries_.note(timestamp_ns, said.display_time_ns);
        if (said.changed) wake();                        // an unchanged picture is nothing new to wait for
    }

    /** The channel readers wait on: a pipe for those in this process, or the
     *  files in wake_dir. A stream that cannot be waited on does not start. */
    bool make_wake() {
#ifdef __APPLE__
        if (!wake_dir_.empty()) {
            wake_ = make_shared_wake(WakePaths(wake_dir_, name_));
            return wake_ != nullptr;
        }
        auto wake = std::make_shared<WakeChannel>();
        int fds[2];
        if (pipe(fds) != 0) return false;
        for (int fd_end : fds) {
            fcntl(fd_end, F_SETFL, fcntl(fd_end, F_GETFL) | O_NONBLOCK);
            fcntl(fd_end, F_SETFD, FD_CLOEXEC);
        }
        wake->read_fd = fds[0];
        wake->write_fd = fds[1];
        std::lock_guard<std::mutex> guard(wake_lock());
        wake_registry()[name_] = wake;
        wake_ = wake;
#endif
        return true;
    }

    /** One byte to the readers' channel, unless one is already pending: the
     *  capture thread never blocks, and a burst of frames is one wake. */
    void wake() {
#ifdef __APPLE__
        const char byte = 1;
        if (wake_ && wake_->shared) {                    // a full pipe has bytes to wake its reader already
            (void)!::write(wake_->write_fd, &byte, 1);
        } else if (wake_ && wake_->write_fd >= 0 && !wake_->pending.exchange(true, std::memory_order_acq_rel)) {
            if (::write(wake_->write_fd, &byte, 1) != 1) {
                wake_->pending.store(false, std::memory_order_release);   // not sent: the next commit sends
            }
        }
#endif
    }

    std::string name_;
    std::string wake_dir_;
    std::string error_;
    int shm_fd_ = -1;
    void* shm_ptr_ = nullptr;
    size_t shm_size_ = 0;
    std::shared_ptr<WakeChannel> wake_;
};

/** What one read found (for the caller that asks). */
struct ReadMeta {
    uint64_t counter = 0;      // frames committed when this one was read
    uint64_t content_seq = 0;  // frames whose picture changed, when this one was read
    uint64_t capture_ns = 0;
    uint64_t display_time_ns = 0; // when the source displayed it, on the ring's clock (0: not said)
    uint64_t filter_epoch = 0; // the content filter the frame was captured under (0: not said)
    uint32_t slot = 0;
    uint32_t status = 0;
    uint32_t flags = 0;
    uint32_t attempts = 0;     // reads it took (>1: the writer came round mid-copy)
    float content_x = 0, content_y = 0, content_w = 0, content_h = 0;
    float content_scale = 0, scale_factor = 0;
    uint32_t width = 0, height = 0;                  // as written (the ring's pixels)
    uint32_t source_width = 0, source_height = 0;    // as the source delivered it
    uint32_t dirty_count = 0;
    DirtyRect dirty[MAX_DIRTY_RECTS];
};

/** What one committed frame said, without its pixels (changes_since). */
struct FrameChange {
    uint64_t counter = 0;      // the frame's number
    uint64_t capture_ns = 0;
    uint64_t display_time_ns = 0; // when the source displayed it, on the ring's clock (0: not said)
    uint64_t filter_epoch = 0; // the content filter it was captured under (0: not said)
    uint32_t status = 0;
    uint32_t flags = 0;        // FLAG_* (FLAG_PICTURE_CHANGED: a new picture, not a heartbeat)
    float content_x = 0, content_y = 0, content_w = 0, content_h = 0;
    float content_scale = 0, scale_factor = 0;
    uint32_t width = 0, height = 0;                  // as written (the ring's pixels)
    uint32_t source_width = 0, source_height = 0;    // as the source delivered it (the dirty rects' pixels)
    uint32_t dirty_count = 0;
    DirtyRect dirty[MAX_DIRTY_RECTS];
};

/** Every frame committed after a number that the ring still holds, oldest
 *  first. *lapped*: some frame after that number is no longer in the ring
 *  (the writer came round) -- what it changed is not known. */
struct FrameChanges {
    uint64_t counter = 0;      // frames committed when this was read: the number to ask after next
    bool lapped = false;
    uint32_t count = 0;
    FrameChange entries[RING_SIZE];
};

class ShmFrameReader {
public:
    // *wake_dir*: the folder its writer, in another process, was given.
    explicit ShmFrameReader(std::string name, std::string wake_dir = "")
        : name_(std::move(name)), wake_dir_(std::move(wake_dir)) {}
    ~ShmFrameReader() { close(); }
    ShmFrameReader(const ShmFrameReader&) = delete;
    ShmFrameReader& operator=(const ShmFrameReader&) = delete;

    /** Map the ring, refusing one of another layout (fail closed: a ring this
     *  reader cannot read is not read). */
    bool open() {
        if (shm_ptr_) return true;
#ifdef __APPLE__
        int fd = shm_open(name_.c_str(), O_RDONLY, 0);
        if (fd < 0) { error_ = "no ring " + name_; return false; }
        struct stat st{};
        if (fstat(fd, &st) != 0) { error_ = "the ring cannot be measured"; ::close(fd); return false; }
        size_t size = static_cast<size_t>(st.st_size);
        if (size < header_bytes()) { error_ = "the ring is smaller than its header"; ::close(fd); return false; }
        void* p = mmap(nullptr, size, PROT_READ, MAP_SHARED, fd, 0);
        if (p == MAP_FAILED) { error_ = std::string("mmap: ") + std::strerror(errno); ::close(fd); return false; }
        auto* h = static_cast<const RingHeader*>(p);
        uint32_t magic = h->magic.load(std::memory_order_acquire);
        std::string why;
        if (magic != RING_MAGIC) why = "the ring is not of this layout (no magic: a writer of another version)";
        else if (h->version != RING_VERSION) why = "the ring is of layout version " + std::to_string(h->version)
                                                    + ", this reader reads " + std::to_string(RING_VERSION);
        else if (h->header_size != header_bytes() || h->slot_count != RING_SIZE
                 || h->slot_meta_size != sizeof(SlotMeta)) why = "the ring's header does not match this reader's";
        else if (h->channels == 0 || h->frame_size != h->width * h->height * h->channels) why = "the ring's frame size is inconsistent";
        else if (size < static_cast<size_t>(h->header_size) + static_cast<size_t>(h->frame_size) * h->slot_count)
            why = "the ring is smaller than its slots";
        if (!why.empty()) { error_ = why; munmap(p, size); ::close(fd); return false; }
        shm_fd_ = fd; shm_ptr_ = p; shm_size_ = size;
        error_.clear();
        return true;
#else
        error_ = "shared memory rings need macOS";
        return false;
#endif
    }

    /** Frames committed so far (0 before the first). */
    uint64_t counter() const {
        return shm_ptr_ ? header()->frame_counter.load(std::memory_order_acquire) : 0;
    }

    /** The newest content filter the capture source confirmed (0: none said). */
    uint64_t filter_epoch() const {
        return shm_ptr_ ? header()->filter_epoch.load(std::memory_order_acquire) : 0;
    }

    /** Frames refused while a change of the content filter was in flight. */
    uint64_t quarantined() const {
        return shm_ptr_ ? header()->quarantined.load(std::memory_order_acquire) : 0;
    }

    /**
     * Copy the newest committed frame into *dst* -- BGRA as written, or RGB
     * (alpha dropped) when *to_rgb* -- only when it is newer than *after*.
     * Returns false when there is none newer, or when every attempt (one per
     * slot) found the writer in the slot it read: a torn frame is never returned.
     */
    bool read_latest(uint8_t* dst, size_t dst_size, bool to_rgb, uint64_t after, ReadMeta* out) {
        if (!shm_ptr_) return false;
        const auto* h = header();
        const size_t pixels = static_cast<size_t>(h->width) * h->height;
        const size_t need = to_rgb ? pixels * 3 : static_cast<size_t>(h->frame_size);
        if (dst_size < need || (to_rgb && h->channels != 4)) return false;
        for (uint32_t attempt = 1; attempt <= h->slot_count; attempt++) {
            uint64_t counter = h->frame_counter.load(std::memory_order_acquire);
            if (counter == 0 || counter <= after) return false;
            uint32_t idx = h->latest_index.load(std::memory_order_acquire);
            if (idx >= h->slot_count) return false;
            const SlotMeta& meta = h->slots[idx];
            uint64_t before = meta.seq.load(std::memory_order_acquire);
            if (before & 1u) continue;                            // being written: read the newest again
            const uint8_t* src = static_cast<const uint8_t*>(shm_ptr_) + h->header_size
                                 + static_cast<size_t>(idx) * h->frame_size;
            if (to_rgb) {
                for (size_t i = 0; i < pixels; i++) {             // BGRA -> RGB, one pass
                    dst[i * 3 + 0] = src[i * 4 + 2];
                    dst[i * 3 + 1] = src[i * 4 + 1];
                    dst[i * 3 + 2] = src[i * 4 + 0];
                }
            } else {
                std::memcpy(dst, src, h->frame_size);
            }
            ReadMeta read;
            read.counter = counter;
            read.content_seq = h->content_seq.load(std::memory_order_acquire);
            read.capture_ns = meta.capture_ns;
            read.display_time_ns = meta.display_time_ns;
            read.filter_epoch = meta.filter_epoch;
            read.slot = idx;
            read.status = meta.status;
            read.flags = meta.flags;
            read.attempts = attempt;
            read.content_x = meta.content_x; read.content_y = meta.content_y;
            read.content_w = meta.content_w; read.content_h = meta.content_h;
            read.content_scale = meta.content_scale; read.scale_factor = meta.scale_factor;
            read.width = meta.width; read.height = meta.height;
            read.source_width = meta.source_width; read.source_height = meta.source_height;
            read.dirty_count = meta.dirty_count < MAX_DIRTY_RECTS ? meta.dirty_count : MAX_DIRTY_RECTS;
            for (uint32_t i = 0; i < read.dirty_count; i++) read.dirty[i] = meta.dirty[i];
            std::atomic_thread_fence(std::memory_order_acquire);
            if (meta.seq.load(std::memory_order_relaxed) == before) {
                if (out) *out = read;
                return true;
            }
        }
        return false;
    }

    /**
     * What every frame committed after *after* said -- its number, status,
     * flags, scales and changed regions -- read from the slots' metadata
     * under each slot's seqlock, no pixel copied. A frame no longer in the
     * ring (overwritten, or being overwritten now) is not guessed: *lapped*
     * says some change since *after* is unaccounted for. False when the ring
     * is not open.
     */
    bool changes_since(uint64_t after, FrameChanges* out) const {
        if (!shm_ptr_ || !out) return false;
        const auto* h = header();
        FrameChanges got;
        uint64_t counter = h->frame_counter.load(std::memory_order_acquire);
        got.counter = counter;
        if (counter > after) {
            uint64_t slots = h->slot_count;
            uint64_t first = after + 1;
            if (counter - after > slots) {                  // older than the ring holds
                got.lapped = true;
                first = counter - slots + 1;
            }
            for (uint64_t n = first; n <= counter; n++) {
                const SlotMeta& meta = h->slots[(n - 1) % slots];
                uint64_t before = meta.seq.load(std::memory_order_acquire);
                FrameChange c;
                c.counter = meta.counter;
                c.capture_ns = meta.capture_ns;
                c.display_time_ns = meta.display_time_ns;
                c.filter_epoch = meta.filter_epoch;
                c.status = meta.status;
                c.flags = meta.flags;
                c.content_x = meta.content_x; c.content_y = meta.content_y;
                c.content_w = meta.content_w; c.content_h = meta.content_h;
                c.content_scale = meta.content_scale; c.scale_factor = meta.scale_factor;
                c.width = meta.width; c.height = meta.height;
                c.source_width = meta.source_width; c.source_height = meta.source_height;
                c.dirty_count = meta.dirty_count < MAX_DIRTY_RECTS ? meta.dirty_count : MAX_DIRTY_RECTS;
                for (uint32_t i = 0; i < c.dirty_count; i++) c.dirty[i] = meta.dirty[i];
                std::atomic_thread_fence(std::memory_order_acquire);
                bool whole = !(before & 1u) && meta.seq.load(std::memory_order_relaxed) == before;
                if (!whole || c.counter != n) { got.lapped = true; continue; }   // overwritten: not this frame
                got.entries[got.count++] = c;
            }
        }
        *out = got;
        return true;
    }

    /** The writer's last delivery from the capture source (0: none yet). */
    uint64_t heartbeat_ns() const {
        return shm_ptr_ ? header()->heartbeat_ns.load(std::memory_order_acquire) : 0;
    }

    /** Frames whose picture changed so far. */
    uint64_t content_seq() const {
        return shm_ptr_ ? header()->content_seq.load(std::memory_order_acquire) : 0;
    }

    /** Deliveries from the source so far, a frame written or not. */
    uint64_t beat_count() const {
        return shm_ptr_ ? header()->beat_count.load(std::memory_order_acquire) : 0;
    }

    /** The longest gap between two deliveries since this was last taken (ns;
     *  0: none since, or there is no channel to its writer). Taking it resets
     *  it: ONE reader of a ring takes it (the stream's liveness). */
    uint64_t take_beat_gap_max_ns() {
        if (wake_fd() < 0) return 0;
        return wake_->notes->beat_gap_max_ns.exchange(0, std::memory_order_acq_rel);
    }

    /** What the stream is doing (StreamState), as the source last said. */
    uint32_t stream_state() const {
        return shm_ptr_ ? header()->stream_state.load(std::memory_order_acquire) : STATE_STOPPED;
    }

    /** The source's error code with the last stop (0: none). */
    int32_t last_error_code() const {
        return shm_ptr_ ? header()->last_error_code.load(std::memory_order_acquire) : 0;
    }

    /** Ask to be woken by the next delivery, a frame written or not (an
     *  on-demand liveness check). False when there is no channel to the writer. */
    bool probe() {
        if (wake_fd() < 0) return false;
        wake_->notes->probe.store(true, std::memory_order_release);
        return true;
    }

    /** The file descriptor to wait on for this ring's next frame: readable
     *  when one is committed, at end of file when the writer is gone. -1 when
     *  there is no channel to this ring's writer (last_error says so). */
    int wake_fd() {
        if (!wake_) find_wake();
        if (!wake_ || wake_->read_fd < 0) {
            error_ = "no writer of " + name_ + (wake_dir_.empty() ? " in this process" : " with a channel in " + wake_dir_)
                     + " to wait on";
            return -1;
        }
        return wake_->read_fd;
    }

    /** Take the wake: drain the channel and clear its flag -- BEFORE reading
     *  the ring, so a frame committed after the read wakes again. 1: awake;
     *  0: the writer is gone (end of file); -1: no channel. */
    int ack_wake() {
#ifdef __APPLE__
        if (wake_fd() < 0) return -1;                       // finds the channel when not yet looked up
        char sink[64];
        for (;;) {
            ssize_t got = ::read(wake_->read_fd, sink, sizeof(sink));
            if (got > 0) continue;
            if (got == 0) return 0;                         // the writer closed its end
            if (errno == EINTR) continue;
            break;                                          // EAGAIN: drained
        }
        wake_->pending.store(false, std::memory_order_release);
        return 1;
#else
        return -1;
#endif
    }

    void close() {
#ifdef __APPLE__
        wake_.reset();
        if (shm_ptr_) { munmap(shm_ptr_, shm_size_); shm_ptr_ = nullptr; }
        if (shm_fd_ >= 0) { ::close(shm_fd_); shm_fd_ = -1; }
#endif
    }

    bool is_open() const { return shm_ptr_ != nullptr; }
    const std::string& last_error() const { return error_; }
    uint32_t width() const { return shm_ptr_ ? header()->width : 0; }
    uint32_t height() const { return shm_ptr_ ? header()->height : 0; }
    uint32_t channels() const { return shm_ptr_ ? header()->channels : 0; }
    uint32_t frame_size() const { return shm_ptr_ ? header()->frame_size : 0; }
    uint32_t writer_pid() const { return shm_ptr_ ? header()->writer_pid : 0; }

private:
    const RingHeader* header() const { return static_cast<const RingHeader*>(shm_ptr_); }

    void find_wake() {
#ifdef __APPLE__
        if (!wake_dir_.empty()) {
            wake_ = open_shared_wake(WakePaths(wake_dir_, name_));
            return;
        }
#endif
        std::lock_guard<std::mutex> guard(wake_lock());
        auto found = wake_registry().find(name_);
        if (found != wake_registry().end()) wake_ = found->second.lock();
    }

    std::string name_;
    std::string wake_dir_;
    std::string error_;
    int shm_fd_ = -1;
    void* shm_ptr_ = nullptr;
    size_t shm_size_ = 0;
    std::shared_ptr<WakeChannel> wake_;
};

}}} // namespace jarvis::vision::shm

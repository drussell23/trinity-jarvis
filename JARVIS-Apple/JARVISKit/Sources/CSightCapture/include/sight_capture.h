//  sight_capture.h
//  The capture engine (fast_capture_stream.mm), as Swift calls it.
//
//  Everything here waits for the capture source (each at most its own limit):
//  call it from one queue, never the main one. Only quarantine never waits, and
//  may come from any thread.

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/// Whether this Mac can stream its screen at all. Asks for no permission.
bool sight_capture_available(void);

typedef struct sight_capture sight_capture;

/// Which windows may be captured: applications by bundle id, less some windows.
typedef struct {
    const char *const *applications;
    size_t application_count;
    const uint32_t *except_windows;
    size_t except_count;
} sight_scope;

typedef struct {
    const char *ring;
    const char *wake_dir;          // the folder of the ring's wake channel
    uint32_t window;               // a window's id; 0: the display
    uint32_t display;              // 0: the main one
    int32_t frames_per_second;
    bool skip_idle_frames;
    uint32_t list_timeout_ms;
} sight_plan;

/// A place in a picture, in points.
typedef struct {
    double x, y, width, height;
} sight_box;

/// A picture's pixels, there only while *changed* runs.
typedef struct sight_picture sight_picture;

/// What a new picture changed.
typedef struct {
    uint64_t epoch;                // the filter it was captured under
    uint64_t shown_ns;             // when it was shown, on the ring's clock
    double width, height;          // the picture, in points
    const sight_box *boxes;
    size_t box_count;
    bool whole;                    // more than the boxes say: treat all of it as changed
    const sight_picture *picture;
} sight_change;

/// The exact hash of a place in the picture; 0 when the picture has none of it.
uint64_t sight_picture_hash(const sight_picture *picture, sight_box place);
/// Whether the place differs from the picture last kept by at most *levels* (the source's own noise).
bool sight_picture_is_noise(const sight_picture *picture, sight_box place, int32_t levels);
/// The place was told of: later pictures are compared with this one.
void sight_picture_keep(const sight_picture *picture, sight_box place);

/// Called on the engine's queues. *kept*: the ring has its first picture under
/// a filter (its epoch). *changed*: a new picture is in the ring, *kept* first. *stopped*: the source ended the stream. *said*: words.
typedef struct {
    void *context;
    void (*kept)(void *context, uint64_t epoch);
    void (*changed)(void *context, const sight_change *change);
    void (*stopped)(void *context, uint32_t state);
    void (*said)(void *context, const char *words);
} sight_events;

/// How a start or a change of the filter ended.
typedef enum : uint32_t {
    SIGHT_APPLIED = 0,
    SIGHT_NOT_PERMITTED = 1,
    SIGHT_USER_STOPPED = 2,
    SIGHT_NOTHING_SHOWN = 3,       // no running application is in the scope
    SIGHT_ERROR = 4,
} sight_outcome;

/// What a stream's state (the ring's StreamState) means as an outcome.
sight_outcome sight_outcome_of(uint32_t state);

/// A stream, not started: nothing is captured yet. End it with sight_capture_close.
sight_capture *sight_capture_open(const sight_plan *plan, sight_events events);

/// The running applications a filter can name, each told to *each*. The next
/// filter is built from this same answer. False: the source did not say (*said*
/// has the words).
bool sight_capture_applications(sight_capture *capture, void *context,
                                void (*each)(void *context, const char *bundle, int32_t pid));

/// Start under *scope*; its *epoch* when applied.
sight_outcome sight_capture_start(sight_capture *capture, const sight_scope *scope, uint64_t *epoch);
sight_outcome sight_capture_rescope(sight_capture *capture, const sight_scope *scope, uint32_t timeout_ms,
                                    uint64_t *epoch);
bool sight_capture_set_rate(sight_capture *capture, int32_t frames_per_second, uint32_t timeout_ms);
void sight_capture_quarantine(sight_capture *capture);
void sight_capture_seed(sight_capture *capture, uint64_t epoch);
/// Put a picture taken now in the ring, stamped with when it was asked for and when it came.
void sight_capture_take_now(sight_capture *capture);
/// Stops the stream and frees it. No event comes after it returns.
void sight_capture_close(sight_capture *capture);

#ifdef __cplusplus
}
#endif

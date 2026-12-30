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

/// Called on the engine's queues. *kept*: the ring has its first picture under
/// a filter (its epoch). *stopped*: the source ended the stream. *said*: words.
typedef struct {
    void *context;
    void (*kept)(void *context, uint64_t epoch);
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

//  sight_capture.mm
//  The C face of the capture engine: no C++ type crosses it.

#include "sight_capture.h"
#include "fast_capture_stream.h"
#include "frame_change.h"
#include "region_hash.h"

namespace vision = jarvis::vision;

struct sight_picture {
    vision::PictureView view;
    vision::PictureBaseline& told;
};

struct sight_capture {
    vision::CaptureStream stream;
    sight_events events;
    sight_capture(uint32_t window, const vision::StreamConfig& config, sight_events told)
        : stream(window, config), events(told) {}
};

namespace {

std::vector<std::string> applications_of(const sight_scope& scope) {
    return std::vector<std::string>(scope.applications, scope.applications + scope.application_count);
}

std::vector<uint32_t> windows_of(const sight_scope& scope) {
    return std::vector<uint32_t>(scope.except_windows, scope.except_windows + scope.except_count);
}

/// The changed regions of a picture in the ring are in its pixels: points.
void tell(const sight_events& events, vision::PictureBaseline& told, const vision::FrameChange& change) {
    const vision::shm::FrameInfo& info = change.info;
    sight_box boxes[vision::shm::MAX_DIRTY_RECTS];
    for (uint32_t i = 0; i < info.dirty_count; ++i) {
        const auto& d = info.dirty[i];
        boxes[i] = {d.x, d.y, d.w, d.h};
    }
    const sight_picture picture{{change.pixels, change.width, change.height, change.stride,
                                 (double)change.width / change.points_wide}, told};
    const bool whole = change.first || !info.dirty_given || info.dirty_overflow;
    const sight_change said{info.filter_epoch, info.display_time_ns ? info.display_time_ns : change.arrived_ns,
                            (double)change.points_wide, (double)change.points_high, boxes, info.dirty_count,
                            whole, &picture};
    events.changed(events.context, &said);
}

vision::StreamConfig config_of(const sight_plan& plan, sight_events events) {
    vision::StreamConfig config;
    config.shm_name = plan.ring;
    config.wake_dir = plan.wake_dir;
    config.display_id = plan.display;
    config.target_fps = plan.frames_per_second;
    config.skip_idle_frames = plan.skip_idle_frames;
    config.content_timeout_ms = plan.list_timeout_ms;
    config.kept_callback = [events](uint64_t epoch) { events.kept(events.context, epoch); };
    config.changed_callback = [events, told = std::make_shared<vision::PictureBaseline>()](
        const vision::FrameChange& change) { tell(events, *told, change); };
    config.stopped_callback = [events](uint32_t state) { events.stopped(events.context, state); };
    config.error_callback = [events](const std::string& words) { events.said(events.context, words.c_str()); };
    return config;
}

sight_outcome outcome_of(const vision::CaptureStream& stream, bool applied) {
    if (!applied) return sight_outcome_of(stream.failure_state());
    return stream.applications_shown() > 0 ? SIGHT_APPLIED : SIGHT_NOTHING_SHOWN;
}

}  // namespace

uint64_t sight_picture_hash(const sight_picture *picture, sight_box place) {
    return vision::region_hash(picture->view, place.x, place.y, place.width, place.height);
}

bool sight_picture_is_noise(const sight_picture *picture, sight_box place, int32_t levels) {
    return picture->told.is_noise(picture->view, place.x, place.y, place.width, place.height, levels);
}

void sight_picture_keep(const sight_picture *picture, sight_box place) {
    picture->told.keep(picture->view, place.x, place.y, place.width, place.height);
}

bool sight_capture_available(void) { return vision::is_screencapturekit_available(); }

sight_outcome sight_outcome_of(uint32_t state) {
    switch (state) {
        case vision::shm::STATE_PERMISSION_DENIED: return SIGHT_NOT_PERMITTED;
        case vision::shm::STATE_USER_STOPPED: return SIGHT_USER_STOPPED;
        default: return SIGHT_ERROR;
    }
}

sight_capture *sight_capture_open(const sight_plan *plan, sight_events events) {
    return new sight_capture(plan->window, config_of(*plan, events), events);
}

bool sight_capture_applications(sight_capture *capture, void *context,
                                void (*each)(void *context, const char *bundle, int32_t pid)) {
    try {
        for (const auto& [bundle, pid] : capture->stream.capturable_applications()) each(context, bundle.c_str(), pid);
        return true;
    } catch (const std::runtime_error& refused) {
        capture->events.said(capture->events.context, refused.what());
        return false;
    }
}

sight_outcome sight_capture_start(sight_capture *capture, const sight_scope *scope, uint64_t *epoch) {
    vision::StreamConfig config = capture->stream.get_config();
    config.capture_scope = applications_of(*scope);
    config.scope_except_windows = windows_of(*scope);
    capture->stream.update_config(config);           // not running: only kept
    sight_outcome outcome = outcome_of(capture->stream, capture->stream.start());
    *epoch = capture->stream.filter_epoch();
    return outcome;
}

sight_outcome sight_capture_rescope(sight_capture *capture, const sight_scope *scope, uint32_t timeout_ms,
                                    uint64_t *epoch) {
    *epoch = capture->stream.set_scope(applications_of(*scope), windows_of(*scope), timeout_ms);
    return outcome_of(capture->stream, *epoch != 0);
}

bool sight_capture_set_rate(sight_capture *capture, int32_t frames_per_second, uint32_t timeout_ms) {
    return capture->stream.set_frame_rate(frames_per_second, timeout_ms);
}

void sight_capture_quarantine(sight_capture *capture) { capture->stream.quarantine(); }

void sight_capture_seed(sight_capture *capture, uint64_t epoch) { capture->stream.seed(epoch); }

void sight_capture_take_now(sight_capture *capture) { capture->stream.take_now(); }

void sight_capture_close(sight_capture *capture) { delete capture; }

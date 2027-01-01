/** frame_change.h
 *  A new picture that went into the ring, as its writer tells of it.
 */
#pragma once

#include "shm_frame_bridge.h"

namespace jarvis::vision {

struct FrameChange {
    const shm::FrameInfo& info;      // its changed regions are in the ring's pixels (points)
    const uint8_t* pixels;           // as the source delivered it, BGRA; there only during the call
    uint32_t width, height, stride;  // of the delivered picture
    uint32_t points_wide, points_high;
    uint64_t arrived_ns;
    bool first;                      // the first picture under its filter
};

}  // namespace jarvis::vision

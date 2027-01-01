/** region_hash.h
 *  Whether a place in a picture is what it was.
 *
 *  Exactly: its hash (XXH3-64 of every pixel, with its size). Equal places give
 *  equal hashes and only this says "seen before".
 *
 *  Within the source's own noise: macOS delivers a settled window again about a
 *  second later, off by a level or two (measured 2026-12-11). PictureBaseline
 *  compares pixels with the picture last told of, not the one before, so a slow
 *  fade is told once it has gone further than noise.
 */
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <vector>

#define XXH_INLINE_ALL
#include "xxhash/xxhash.h"

namespace jarvis::vision {

/** A picture in memory, BGRA, and how many of its pixels make a point. Not owned. */
struct PictureView {
    const uint8_t* pixels;
    uint32_t width, height, stride;
    double per_point;
};

/** The pixels a place touches, within the picture; right and bottom are past the last. */
struct Span {
    uint32_t left, top, right, bottom;
    bool empty() const { return right <= left || bottom <= top; }
};

inline Span span_of(uint32_t width, uint32_t height, double scale, double x, double y, double w, double h) {
    auto within = [](double at, uint32_t limit) { return (uint32_t)std::clamp(at, 0.0, (double)limit); };
    return {within(std::floor(x * scale), width), within(std::floor(y * scale), height),
            within(std::ceil((x + w) * scale), width), within(std::ceil((y + h) * scale), height)};
}

/** The hash of the place at (*x*, *y*) of *w* by *h* points. 0: the picture has none of it. */
inline uint64_t region_hash(const PictureView& picture, double x, double y, double w, double h) {
    const Span s = span_of(picture.width, picture.height, picture.per_point, x, y, w, h);
    if (s.empty()) return 0;
    XXH3_state_t state;
    XXH3_64bits_reset(&state);
    const uint32_t shape[2] = {s.right - s.left, s.bottom - s.top};
    XXH3_64bits_update(&state, shape, sizeof shape);
    for (uint32_t row = s.top; row < s.bottom; ++row) {
        XXH3_64bits_update(&state, picture.pixels + (size_t)row * picture.stride + (size_t)s.left * 4,
                           (size_t)shape[0] * 4);
    }
    return XXH3_64bits_digest(&state);
}

/** The picture last told of, one pixel a point. One stream's, on its capture queue. */
class PictureBaseline {
public:
    /** Whether the place differs from the baseline by the source's noise alone: somewhere, and nowhere
     *  by more than *levels*. No difference at all is not noise: what changed lies between the pixels kept. */
    bool is_noise(const PictureView& picture, double x, double y, double w, double h, int levels) const {
        if (kept_.empty() || wide(picture) != wide_ || high(picture) != high_) return false;
        const Span s = span_of(wide_, high_, 1.0, x, y, w, h);
        int most = 0;
        for (uint32_t row = s.top; row < s.bottom && most <= levels; ++row) {
            for (uint32_t col = s.left; col < s.right; ++col) {
                const uint8_t *now = at(picture, col, row), *then = &kept_[index(col, row)];
                for (int c = 0; c < 4; ++c) most = std::max(most, std::abs(now[c] - then[c]));
            }
        }
        return most > 0 && most <= levels;
    }

    /** The place was told of: it is the baseline now. */
    void keep(const PictureView& picture, double x, double y, double w, double h) {
        if (wide(picture) != wide_ || high(picture) != high_ || kept_.empty()) {
            wide_ = wide(picture);
            high_ = high(picture);
            kept_.assign((size_t)wide_ * high_ * 4, 0);
        }
        const Span s = span_of(wide_, high_, 1.0, x, y, w, h);
        for (uint32_t row = s.top; row < s.bottom; ++row) {
            for (uint32_t col = s.left; col < s.right; ++col) {
                std::memcpy(&kept_[index(col, row)], at(picture, col, row), 4);
            }
        }
    }

private:
    std::vector<uint8_t> kept_;
    uint32_t wide_ = 0, high_ = 0;

    static uint32_t step(const PictureView& p) { return std::max(1u, (uint32_t)std::lround(p.per_point)); }
    static uint32_t wide(const PictureView& p) { return p.width / step(p); }
    static uint32_t high(const PictureView& p) { return p.height / step(p); }
    static const uint8_t* at(const PictureView& p, uint32_t col, uint32_t row) {
        return p.pixels + (size_t)row * step(p) * p.stride + (size_t)col * step(p) * 4;
    }
    size_t index(uint32_t col, uint32_t row) const { return ((size_t)row * wide_ + col) * 4; }
};

}  // namespace jarvis::vision

/**
 * capture_scope - what a stream may show, as its caller says it, and whether
 * a new scope hides something the old one showed. No platform types.
 *
 * Applications are bundle ids, any case. EVERYTHING ("*", never a bundle id)
 * is the whole desktop: every window, one without a named application too.
 * Who may ask for it is the caller's rule (backend/vision/capture_scope.py).
 */

#pragma once

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <string>
#include <unordered_set>
#include <utility>
#include <vector>

namespace jarvis { namespace vision { namespace scope {

inline const char* const EVERYTHING = "*";

class Scope {
public:
    Scope() = default;
    Scope(const std::vector<std::string>& applications, std::vector<uint32_t> except) : except_(std::move(except)) {
        for (const auto& name : applications) {
            if (name == EVERYTHING) everything_ = true;
            else if (!name.empty()) applications_.insert(lowered(name));
        }
    }

    bool everything() const { return everything_; }

    /** Whether *application* is in it; "" is one that cannot be named. */
    bool includes(const std::string& application) const {
        return everything_ || (!application.empty() && applications_.count(lowered(application)) > 0);
    }

    bool excepts(uint32_t window) const {
        return std::find(except_.begin(), except_.end(), window) != except_.end();
    }

    /** Whether it hides anything *before* may have shown: an application no
     *  longer in it, or a window newly left out. */
    bool narrows(const Scope& before) const {
        if (before.everything_ && !everything_) return true;
        for (const auto& name : before.applications_) {
            if (!includes(name)) return true;
        }
        for (uint32_t window : except_) {
            if (!before.excepts(window)) return true;
        }
        return false;
    }

private:
    static std::string lowered(std::string text) {
        std::transform(text.begin(), text.end(), text.begin(),
                       [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
        return text;
    }

    bool everything_ = false;
    std::unordered_set<std::string> applications_;       // lowercased
    std::vector<uint32_t> except_;
};

}}}  // namespace jarvis::vision::scope

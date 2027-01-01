/**
 * window_info - what is known of one window, for either capture module.
 */

#pragma once

#include <cstdint>
#include <string>
#include <unordered_map>

namespace jarvis {
namespace vision {

/**
 * Dynamic window information - no hardcoded values
 */
struct WindowInfo {
    uint32_t window_id = 0;
    std::string app_name;
    std::string window_title;
    std::string bundle_identifier;  // com.apple.Safari, etc.
    int x = 0, y = 0, width = 0, height = 0;
    bool is_visible = false;
    bool is_minimized = false;
    bool is_fullscreen = false;
    int layer = 0;  // Window layer/z-order
    float alpha = 1.0f;  // Window transparency
    std::unordered_map<std::string, std::string> metadata;  // Extensible metadata
};

} // namespace vision
} // namespace jarvis

/**
 * Python bindings for Fast Capture Streaming Engine
 * Uses pybind11 for seamless Python integration
 */

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <pybind11/numpy.h>
#include <pybind11/chrono.h>
#include <pybind11/functional.h>
#include <sstream>
#include <iomanip>

#include "fast_capture_stream.h"
#include "shm_frame_bridge.h"
#include "capture_filter_gate.h"
#include "capture_scope.h"

namespace py = pybind11;
using namespace jarvis::vision;

// Convert StreamFrame to Python dict with numpy array
py::dict stream_frame_to_dict(const StreamFrame& frame) {
    py::dict d;

    d["width"] = frame.width;
    d["height"] = frame.height;
    d["channels"] = frame.channels;
    d["format"] = frame.format;
    d["frame_number"] = frame.frame_number;
    d["timestamp"] = frame.timestamp;
    d["capture_latency_us"] = frame.capture_latency.count();
    d["gpu_accelerated"] = frame.gpu_accelerated;
    d["memory_used"] = frame.memory_used;

    // Convert image data to numpy array if raw format
    if (frame.format == "raw" && !frame.data.empty()) {
        // Create numpy array that takes ownership of the data (move, no copy)
        size_t expected = (size_t)frame.height * frame.width * frame.channels;
        if (frame.data.size() >= expected) {
            auto result = py::array_t<uint8_t>(
                {frame.height, frame.width, frame.channels},
                {frame.width * frame.channels, frame.channels, 1}  // strides
            );
            auto buf = result.request();
            std::memcpy(static_cast<uint8_t*>(buf.ptr), frame.data.data(), expected);
            d["image"] = result;
        }
    } else {
        // For compressed formats, return bytes
        d["image_data"] = py::bytes(reinterpret_cast<const char*>(frame.data.data()),
                                   frame.data.size());
    }

    return d;
}

// Module definition
PYBIND11_MODULE(fast_capture_stream, m) {
    m.doc() = "Fast Screen Capture Streaming Engine - Persistent 60 FPS ScreenCaptureKit Streams";

    // ===== Constants =====
    m.attr("VERSION") = "1.0.0";

    // ===== StreamFrame =====
    py::class_<StreamFrame>(m, "StreamFrame")
        .def(py::init<>())
        .def_readonly("width", &StreamFrame::width)
        .def_readonly("height", &StreamFrame::height)
        .def_readonly("channels", &StreamFrame::channels)
        .def_readonly("format", &StreamFrame::format)
        .def_readonly("frame_number", &StreamFrame::frame_number)
        .def_readonly("timestamp", &StreamFrame::timestamp)
        .def_readonly("capture_latency", &StreamFrame::capture_latency)
        .def_readonly("gpu_accelerated", &StreamFrame::gpu_accelerated)
        .def_readonly("memory_used", &StreamFrame::memory_used)
        .def("to_dict", &stream_frame_to_dict, "Convert to dictionary with numpy array");

    // ===== StreamConfig =====
    py::class_<StreamConfig>(m, "StreamConfig")
        .def(py::init<>())
        .def_readwrite("target_fps", &StreamConfig::target_fps,
                      "Target FPS (1-60)")
        .def_readwrite("max_buffer_size", &StreamConfig::max_buffer_size,
                      "Maximum frame buffer size (0 = unbounded)")
        .def_readwrite("output_format", &StreamConfig::output_format,
                      "Output format: 'raw', 'jpeg', 'png'")
        .def_readwrite("jpeg_quality", &StreamConfig::jpeg_quality,
                      "JPEG quality (1-100)")
        .def_readwrite("use_gpu_acceleration", &StreamConfig::use_gpu_acceleration,
                      "Enable GPU acceleration")
        .def_readwrite("drop_frames_on_overflow", &StreamConfig::drop_frames_on_overflow,
                      "Drop oldest frames if buffer full")
        .def_readwrite("capture_cursor", &StreamConfig::capture_cursor,
                      "Capture cursor in frames")
        .def_readwrite("capture_shadow", &StreamConfig::capture_shadow,
                      "Capture window shadows")
        .def_readwrite("resolution_scale", &StreamConfig::resolution_scale,
                      "Resolution scale (1.0 = native, 0.5 = half, 2.0 = retina)")
        .def_readwrite("display_id", &StreamConfig::display_id,
                      "Display capture: the CGDirectDisplayID (0 = the main display)")
        .def_readwrite("skip_idle_frames", &StreamConfig::skip_idle_frames,
                      "Frames with no new picture are not written to this stream's ring (its heartbeat still moves)")
        .def_readwrite("shm_name", &StreamConfig::shm_name,
                      "This stream's own shared-memory ring (POSIX shm name, at most 31 "
                      "characters); empty (the default): no ring, frames reach get_frame()")
        .def_readwrite("capture_scope", &StreamConfig::capture_scope,
                      "The applications this stream may capture (bundle ids); None: the stream does not start")
        .def_readwrite("scope_except_windows", &StreamConfig::scope_except_windows,
                      "Windows left out although their application is in the scope (window ids)")
        .def_readwrite("content_timeout_ms", &StreamConfig::content_timeout_ms,
                      "The longest the capture source may take to say what can be shared (ms)")
        .def("set_frame_callback", [](StreamConfig& self, py::function callback) {
            self.frame_callback = [callback](const StreamFrame& frame) {
                py::gil_scoped_acquire acquire;
                callback(stream_frame_to_dict(frame));
            };
        }, py::arg("callback"),
           "Set callback for each frame (called on capture thread)")
        .def("set_error_callback", [](StreamConfig& self, py::function callback) {
            self.error_callback = [callback](const std::string& error) {
                py::gil_scoped_acquire acquire;
                callback(error);
            };
        }, py::arg("callback"),
           "Set callback for errors");

    // ===== StreamStats =====
    py::class_<StreamStats>(m, "StreamStats")
        .def(py::init<>())
        .def_readonly("total_frames", &StreamStats::total_frames)
        .def_readonly("dropped_frames", &StreamStats::dropped_frames)
        .def_readonly("actual_fps", &StreamStats::actual_fps)
        .def_readonly("avg_latency_ms", &StreamStats::avg_latency_ms)
        .def_readonly("min_latency_ms", &StreamStats::min_latency_ms)
        .def_readonly("max_latency_ms", &StreamStats::max_latency_ms)
        .def_readonly("current_buffer_size", &StreamStats::current_buffer_size)
        .def_readonly("peak_buffer_size", &StreamStats::peak_buffer_size)
        .def_readonly("bytes_processed", &StreamStats::bytes_processed)
        .def_readonly("early_frames", &StreamStats::early_frames,
                      "Ring frames that arrived before their display time (the refresh they are shown at)")
        .def_readonly("stream_start_time", &StreamStats::stream_start_time)
        .def_readonly("is_active", &StreamStats::is_active)
        .def("__repr__", [](const StreamStats& s) {
            std::ostringstream oss;
            oss << "<StreamStats: "
                << s.total_frames << " frames, "
                << std::fixed << std::setprecision(1) << s.actual_fps << " FPS, "
                << std::setprecision(2) << s.avg_latency_ms << "ms latency, "
                << (s.is_active ? "ACTIVE" : "STOPPED") << ">";
            return oss.str();
        });

    // ===== CaptureStream =====
    py::class_<CaptureStream>(m, "CaptureStream")
        .def(py::init<uint32_t, const StreamConfig&>(),
             py::arg("window_id"),
             py::arg("config") = StreamConfig(),
             "Create a continuous capture stream for a window")

        // Stream control
        .def("start", &CaptureStream::start,
             "Start the capture stream")
        .def("stop", &CaptureStream::stop,
             "Stop the capture stream")
        .def("stream_state", &CaptureStream::stream_state,
             "What the stream's ring says it is doing (ring_layout()['states'])")
        .def("last_error", &CaptureStream::last_error,
             "Why the last start() failed, when it said why (\"\" otherwise)")
        .def("is_active", &CaptureStream::is_active,
             "Check if stream is active")

        // Frame access
        .def("get_frame", [](CaptureStream& self, int timeout_ms) -> py::object {
            auto frame = self.get_frame(std::chrono::milliseconds(timeout_ms));
            if (frame) {
                return stream_frame_to_dict(*frame);
            }
            return py::none();
        }, py::arg("timeout_ms") = 100,
           "Get latest frame (blocking with timeout)")

        .def("try_get_frame", [](CaptureStream& self) -> py::object {
            auto frame = self.try_get_frame();
            if (frame) {
                return stream_frame_to_dict(*frame);
            }
            return py::none();
        }, "Get latest frame (non-blocking)")

        .def("get_all_frames", [](CaptureStream& self) {
            auto frames = self.get_all_frames();
            py::list result;
            for (const auto& frame : frames) {
                result.append(stream_frame_to_dict(frame));
            }
            return result;
        }, "Get all available frames (drains buffer)")

        // Statistics
        .def("get_stats", &CaptureStream::get_stats,
             "Get stream statistics")
        .def("reset_stats", &CaptureStream::reset_stats,
             "Reset statistics")

        // Configuration
        .def("capturable_applications", [](CaptureStream& self) {
                std::vector<std::pair<std::string, int32_t>> applications;
                {
                    py::gil_scoped_release release;       // waits for the capture source's answer
                    applications = self.capturable_applications();
                }
                return applications;
            },
            "[(bundle id, pid)] of the applications the capture source can share now -- and what the next "
            "filter (start, set_scope) is built from; RuntimeError when the source does not say")
        .def("set_scope", [](CaptureStream& self, const std::vector<std::string>& bundle_ids,
                             const std::vector<uint32_t>& except_windows, uint32_t timeout_ms) {
                py::gil_scoped_release release;           // waits for the capture source's answer
                return self.set_scope(bundle_ids, except_windows, timeout_ms);
            },
            py::arg("bundle_ids"), py::arg("except_windows"), py::arg("timeout_ms"),
            "Change the running stream's capture scope; every frame is quarantined until the capture source "
            "confirms it. The change's epoch, or 0 (last_error() says why): the stream then delivers nothing")
        .def("set_frame_rate", &CaptureStream::set_frame_rate,
             py::arg("fps"), py::arg("timeout_ms"),
             py::call_guard<py::gil_scoped_release>(),
             "Change how often the running stream may deliver a frame, in place (no restart). "
             "False (last_error says why) when it is not running or the source refuses")
        .def("quarantine", &CaptureStream::quarantine,
             "Keep no frame from now on, until a later set_scope is confirmed. Never blocks")
        .def("take_now", &CaptureStream::take_now, py::call_guard<py::gil_scoped_release>(),
             "Put a picture taken now in the ring, stamped with when it was asked for (display_time_ns) and when "
             "it came (capture_ns). Wakes nobody. Never blocks for the picture")
        .def("filter_epoch", &CaptureStream::filter_epoch,
             "The newest change of the scope the capture source confirmed (0: none)")
        .def("quarantined", &CaptureStream::quarantined, "Frames quarantined so far")
        .def("update_config", &CaptureStream::update_config,
             py::arg("config"),
             "Update stream configuration (restarts stream)")
        .def("get_config", &CaptureStream::get_config,
             "Get current configuration")

        // Window info
        .def("get_window_id", &CaptureStream::get_window_id,
             "Get window ID being captured")
        .def("get_window_info", &CaptureStream::get_window_info,
             "Get window information")

        .def("__repr__", [](const CaptureStream& s) {
            std::ostringstream oss;
            oss << "<CaptureStream window_id=" << s.get_window_id()
                << " active=" << (s.is_active() ? "true" : "false") << ">";
            return oss.str();
        });

    // ===== StreamManager =====
    py::class_<StreamManager>(m, "StreamManager")
        .def(py::init<>(),
             "Create a stream manager for multiple concurrent streams")

        // Stream management
        .def("create_stream", &StreamManager::create_stream,
             py::arg("window_id"),
             py::arg("config") = StreamConfig(),
             "Create and start a new stream, returns stream ID")

        .def("create_stream_by_name", &StreamManager::create_stream_by_name,
             py::arg("app_name"),
             py::arg("window_title") = "",
             py::arg("config") = StreamConfig(),
             "Create stream from window name")

        .def("destroy_stream", &StreamManager::destroy_stream,
             py::arg("stream_id"),
             "Stop and destroy a stream")

        .def("destroy_all_streams", &StreamManager::destroy_all_streams,
             "Stop all streams")

        // Frame access
        .def("get_frame", [](StreamManager& self, const std::string& stream_id, int timeout_ms) -> py::object {
            auto frame = self.get_frame(stream_id, std::chrono::milliseconds(timeout_ms));
            if (frame) {
                return stream_frame_to_dict(*frame);
            }
            return py::none();
        }, py::arg("stream_id"), py::arg("timeout_ms") = 100,
           "Get frame from specific stream")

        .def("get_all_frames", [](StreamManager& self, int timeout_ms) {
            auto frames = self.get_all_frames(std::chrono::milliseconds(timeout_ms));
            py::dict result;
            for (const auto& [id, frame] : frames) {
                result[py::str(id)] = stream_frame_to_dict(frame);
            }
            return result;
        }, py::arg("timeout_ms") = 100,
           "Get frames from all active streams")

        // Stream info
        .def("get_active_stream_ids", &StreamManager::get_active_stream_ids,
             "Get list of active stream IDs")

        .def("get_stream_stats", &StreamManager::get_stream_stats,
             py::arg("stream_id"),
             "Get statistics for specific stream")

        .def("get_all_stats", &StreamManager::get_all_stats,
             "Get statistics for all streams")

        // Resource management
        .def("get_active_stream_count", &StreamManager::get_active_stream_count,
             "Get number of active streams")

        .def("get_total_memory_usage", &StreamManager::get_total_memory_usage,
             "Get total memory usage across all streams")

        .def("set_max_concurrent_streams", &StreamManager::set_max_concurrent_streams,
             py::arg("max"),
             "Set maximum number of concurrent streams")

        .def("__repr__", [](const StreamManager& m) {
            std::ostringstream oss;
            oss << "<StreamManager active_streams=" << m.get_active_stream_count() << ">";
            return oss.str();
        });

    // ===== Utility Functions =====
    m.def("is_screencapturekit_available", &is_screencapturekit_available,
          "Check if ScreenCaptureKit is available (requires macOS 12.3+)");

    // The gate itself, so its rule is tested as the stream runs it.
    py::class_<scope::FilterGate>(m, "FilterGate",
            "Which content filter a frame was captured under, and whether it may be kept (capture_filter_gate.h)")
        .def(py::init<>())
        .def("begin", &scope::FilterGate::begin,
             "A stream starts under a filter: its epoch, confirmed already (called before the source is started)")
        .def("request", &scope::FilterGate::request, "A change of the filter is asked for: its epoch. Shuts the gate")
        .def("confirm", &scope::FilterGate::confirm, py::arg("epoch"), py::arg("host_time"),
             "The source applied the filter of *epoch* at *host_time*; False when a newer change was asked for since")
        .def("admit", &scope::FilterGate::admit, py::arg("display_time"),
             "The epoch a frame displayed at *display_time* is kept under; 0: quarantined")
        .def("in_force", &scope::FilterGate::in_force, py::arg("epoch"),
             "Whether *epoch* is confirmed and nothing was asked for since: a picture taken through it may be kept")
        .def("requested", &scope::FilterGate::requested)
        .def("applied", &scope::FilterGate::applied)
        .def("quarantined", &scope::FilterGate::quarantined)
        .def("open", &scope::FilterGate::open, "Whether the newest change is confirmed");

    py::class_<scope::Scope>(m, "CaptureScope",
            "What a stream may show, and whether that hides something shown before (capture_scope.h)")
        .def(py::init<const std::vector<std::string>&, std::vector<uint32_t>>(),
             py::arg("applications"), py::arg("except_windows"))
        .def("everything", &scope::Scope::everything, "Whether it is the whole desktop")
        .def("includes", &scope::Scope::includes, py::arg("application"),
             "Whether that application is in it (\"\": one that cannot be named)")
        .def("excepts", &scope::Scope::excepts, py::arg("window"))
        .def("narrows", &scope::Scope::narrows, py::arg("before"), "Whether it hides anything *before* may have shown");

    m.def("get_recommended_fps", &get_recommended_fps,
          py::arg("width"),
          py::arg("height"),
          py::arg("gpu_available") = true,
          "Get recommended FPS based on window size and capabilities");

    m.def("estimate_stream_memory", &estimate_stream_memory,
          py::arg("config"),
          py::arg("width"),
          py::arg("height"),
          "Estimate memory usage for stream configuration");

    // ===== The shared-memory frame ring (shm_frame_bridge.h: its one layout) =====
    namespace shm = jarvis::vision::shm;

    py::class_<shm::ShmFrameReader>(m, "RingReader",
        "Reads a frame ring: refuses one of another layout, and returns only whole frames (seqlock), copied")
        .def(py::init<std::string, std::string>(), py::arg("name"), py::arg("wake_dir") = "")
        .def("open", &shm::ShmFrameReader::open, "Map the ring; False (with last_error) when it cannot be read")
        .def("close", &shm::ShmFrameReader::close)
        .def("counter", &shm::ShmFrameReader::counter, "Frames committed so far")
        .def("heartbeat_ns", &shm::ShmFrameReader::heartbeat_ns,
             "The writer's last delivery from the capture source, on its steady clock (0: none yet)")
        .def("content_seq", &shm::ShmFrameReader::content_seq, "Frames whose picture changed so far")
        .def("filter_epoch", &shm::ShmFrameReader::filter_epoch,
             "The newest content filter the capture source confirmed (0: none said)")
        .def("quarantined", &shm::ShmFrameReader::quarantined,
             "Frames refused while a change of the content filter was in flight")
        .def("beat_count", &shm::ShmFrameReader::beat_count, "Deliveries from the source so far, a frame written or not")
        .def("take_beat_gap_max_ns", &shm::ShmFrameReader::take_beat_gap_max_ns,
             "The longest gap between two deliveries since last taken (ns); taking it resets it")
        .def("stream_state", &shm::ShmFrameReader::stream_state, "What the stream is doing (ring_layout()['states'])")
        .def("last_error_code", &shm::ShmFrameReader::last_error_code, "The source's error code with the last stop (0: none)")
        .def("probe", &shm::ShmFrameReader::probe,
             "Be woken by the next delivery, a frame written or not (False: no channel to the writer)")
        .def("wake_fd", &shm::ShmFrameReader::wake_fd,
             "The fd to wait on for the next frame (readable on a commit, end of file when the writer is gone); "
             "-1 when there is no channel to the writer (in this process, or in wake_dir)")
        .def("ack_wake", &shm::ShmFrameReader::ack_wake,
             "Take the wake before reading: 1 awake, 0 the writer is gone, -1 no channel")
        .def_property_readonly("is_open", &shm::ShmFrameReader::is_open)
        .def_property_readonly("last_error", &shm::ShmFrameReader::last_error)
        .def_property_readonly("width", &shm::ShmFrameReader::width)
        .def_property_readonly("height", &shm::ShmFrameReader::height)
        .def_property_readonly("channels", &shm::ShmFrameReader::channels)
        .def_property_readonly("frame_size", &shm::ShmFrameReader::frame_size)
        .def_property_readonly("writer_pid", &shm::ShmFrameReader::writer_pid)
        .def("read_latest", [](shm::ShmFrameReader& reader, uint64_t after, bool rgb) -> py::object {
                if (!reader.is_open()) return py::none();
                py::ssize_t h = reader.height(), w = reader.width();
                py::ssize_t c = rgb ? 3 : static_cast<py::ssize_t>(reader.channels());
                py::array_t<uint8_t> out({h, w, c});
                uint8_t* dst = out.mutable_data();
                size_t size = static_cast<size_t>(out.size());
                shm::ReadMeta meta;
                bool ok;
                {
                    py::gil_scoped_release release;       // the copy holds no Python state
                    ok = reader.read_latest(dst, size, rgb, after, &meta);
                }
                if (!ok) return py::none();
                py::dict info;
                info["counter"] = meta.counter;
                info["content_seq"] = meta.content_seq;
                info["capture_ns"] = meta.capture_ns;
                info["display_time_ns"] = meta.display_time_ns;
                info["filter_epoch"] = meta.filter_epoch;
                info["slot"] = meta.slot;
                info["status"] = meta.status;
                info["flags"] = meta.flags;
                info["attempts"] = meta.attempts;
                info["status_given"] = (meta.flags & shm::FLAG_STATUS_GIVEN) != 0;
                info["dirty_given"] = (meta.flags & shm::FLAG_DIRTY_GIVEN) != 0;
                info["dirty_overflow"] = (meta.flags & shm::FLAG_DIRTY_OVERFLOW) != 0;
                info["content_rect"] = py::make_tuple(meta.content_x, meta.content_y, meta.content_w, meta.content_h);
                info["content_scale"] = meta.content_scale;
                info["size"] = py::make_tuple(meta.width, meta.height);
                info["source_size"] = py::make_tuple(meta.source_width, meta.source_height);
                info["scale_factor"] = meta.scale_factor;
                py::list dirty;
                for (uint32_t i = 0; i < meta.dirty_count; i++) {
                    const auto& r = meta.dirty[i];
                    dirty.append(py::make_tuple(r.x, r.y, r.w, r.h));
                }
                info["dirty"] = dirty;
                return py::make_tuple(out, info);
            },
            py::arg("after") = 0, py::arg("rgb") = false,
            "(frame, info) for the newest whole frame committed after *after* -- BGRA, or RGB when *rgb* -- "
            "or None when there is none newer")
        .def("changes_since", [](const shm::ShmFrameReader& reader, uint64_t after) -> py::object {
                shm::FrameChanges got;
                bool ok;
                {
                    py::gil_scoped_release release;       // a read of the slots' metadata only
                    ok = reader.changes_since(after, &got);
                }
                if (!ok) return py::none();
                py::list entries;
                for (uint32_t k = 0; k < got.count; k++) {
                    const auto& c = got.entries[k];
                    py::dict e;
                    e["counter"] = c.counter;
                    e["capture_ns"] = c.capture_ns;
                    e["display_time_ns"] = c.display_time_ns;
                    e["filter_epoch"] = c.filter_epoch;
                    e["status"] = c.status;
                    e["flags"] = c.flags;
                    e["status_given"] = (c.flags & shm::FLAG_STATUS_GIVEN) != 0;
                    e["dirty_given"] = (c.flags & shm::FLAG_DIRTY_GIVEN) != 0;
                    e["dirty_overflow"] = (c.flags & shm::FLAG_DIRTY_OVERFLOW) != 0;
                    e["changed"] = (c.flags & shm::FLAG_PICTURE_CHANGED) != 0;
                    e["content_rect"] = py::make_tuple(c.content_x, c.content_y, c.content_w, c.content_h);
                    e["content_scale"] = c.content_scale;
                    e["scale_factor"] = c.scale_factor;
                    e["size"] = py::make_tuple(c.width, c.height);
                    e["source_size"] = py::make_tuple(c.source_width, c.source_height);
                    py::list dirty;
                    for (uint32_t i = 0; i < c.dirty_count; i++) {
                        const auto& r = c.dirty[i];
                        dirty.append(py::make_tuple(r.x, r.y, r.w, r.h));
                    }
                    e["dirty"] = dirty;
                    entries.append(e);
                }
                py::dict out;
                out["counter"] = got.counter;
                out["lapped"] = got.lapped;
                out["changes"] = entries;
                return out;
            },
            py::arg("after") = 0,
            "{counter, lapped, changes}: what every frame committed after *after* said (no pixel copied), "
            "oldest first; lapped when some of them are no longer in the ring; None when it is not open");

    py::class_<shm::ShmFrameWriter>(m, "RingWriter",
        "Writes a frame ring it owns (a capture stream's own; here for tests of the ring)")
        .def(py::init<std::string, std::string>(), py::arg("name"), py::arg("wake_dir") = "")
        .def("open", &shm::ShmFrameWriter::open, py::arg("width"), py::arg("height"), py::arg("channels") = 4,
             "Create the ring exclusively; False (with last_error) when another live writer holds it")
        .def("close", &shm::ShmFrameWriter::close)
        .def_property_readonly("is_open", &shm::ShmFrameWriter::is_open)
        .def_property_readonly("last_error", &shm::ShmFrameWriter::last_error)
        .def("write_delivered", [](shm::ShmFrameWriter& writer, py::array_t<uint8_t, py::array::c_style> pixels,
                                   uint32_t width, uint64_t timestamp_ns, uint64_t filter_epoch, py::list dirty) {
                if (pixels.ndim() != 2 || static_cast<uint64_t>(pixels.shape(1)) < static_cast<uint64_t>(width) * 4) {
                    throw std::invalid_argument("rows of at least width * 4 bytes");
                }
                shm::FrameInfo info;
                info.filter_epoch = filter_epoch;
                for (auto item : dirty) {
                    auto r = item.cast<std::tuple<double, double, double, double>>();
                    shm::add_dirty(info, std::get<0>(r), std::get<1>(r), std::get<2>(r), std::get<3>(r));
                }
                return writer.write_delivered(pixels.data(), width, static_cast<uint32_t>(pixels.shape(0)),
                                              static_cast<uint32_t>(pixels.shape(1)), timestamp_ns, info);
             },
             py::arg("pixels"), py::arg("width"), py::arg("timestamp_ns"), py::arg("filter_epoch"),
             py::arg("dirty") = py::list(),
             "A frame as a capture source delivers it (rows of bytes, padding included); False: of another size")
        .def("write", [](shm::ShmFrameWriter& writer, py::buffer pixels, uint64_t timestamp_ns, py::object status,
                         py::object dirty, py::object source_size, py::object content_rect, float content_scale,
                         float scale_factor, uint64_t display_time_ns, uint64_t filter_epoch, uint64_t asked_ns) {
                py::buffer_info view = pixels.request();
                auto* data = static_cast<const uint8_t*>(view.ptr);
                auto size = static_cast<uint32_t>(view.size * view.itemsize);
                // What the source said, put as the capture stream puts it: the
                // regions and the change through the ONE rule (add_dirty,
                // picture_changed), so a test of this writer tests the stream's.
                shm::FrameInfo info;
                info.source_width = writer.width();
                info.source_height = writer.height();
                if (!source_size.is_none()) {
                    auto wh = source_size.cast<py::tuple>();
                    info.source_width = wh[0].cast<uint32_t>(); info.source_height = wh[1].cast<uint32_t>();
                }
                if (!content_rect.is_none()) {
                    auto r = content_rect.cast<py::tuple>();
                    info.content_x = r[0].cast<float>(); info.content_y = r[1].cast<float>();
                    info.content_w = r[2].cast<float>(); info.content_h = r[3].cast<float>();
                }
                info.content_scale = content_scale;
                info.scale_factor = scale_factor;
                info.display_time_ns = display_time_ns;
                info.filter_epoch = filter_epoch;
                if (!status.is_none()) { info.status = status.cast<uint32_t>(); info.status_given = true; }
                if (!dirty.is_none()) {
                    info.dirty_given = true;
                    for (auto entry : dirty) {
                        auto rect = entry.cast<py::tuple>();
                        shm::add_dirty(info, rect[0].cast<double>(), rect[1].cast<double>(),
                                       rect[2].cast<double>(), rect[3].cast<double>());
                    }
                }
                info.changed = shm::picture_changed(info, writer.has_picture());
                if (asked_ns != 0) shm::taken_on_request(info, asked_ns, writer.has_picture());
                py::gil_scoped_release release;
                writer.write_frame(data, size, timestamp_ns, &info);
            },
            py::arg("pixels"), py::arg("timestamp_ns") = 0, py::arg("status") = py::none(),
            py::arg("dirty") = py::none(), py::arg("source_size") = py::none(),
            py::arg("content_rect") = py::none(), py::arg("content_scale") = 0.0f, py::arg("scale_factor") = 0.0f,
            py::arg("display_time_ns") = 0, py::arg("filter_epoch") = 0, py::arg("asked_ns") = 0,
            "Commit one tight frame of the ring's size, with what the source said of it (the stream's rule for "
            "a change applies)")
        .def("deliveries", [](const shm::ShmFrameWriter& writer) {
                const auto& said = writer.deliveries();
                py::dict out;
                out["committed"] = writer.committed();
                bool any = said.timed.load() > 0;
                out["timed"] = said.timed.load();
                out["early"] = said.early.load();
                out["latency_sum_ns"] = said.latency_sum_ns.load();
                out["latency_min_ns"] = any ? said.latency_min_ns.load() : 0;
                out["latency_max_ns"] = any ? said.latency_max_ns.load() : 0;
                return out;
            },
            "What its deliveries have been: frames committed, how long after its display time each timed one "
            "arrived (ns, signed), and how many arrived before it")
        .def("set_filter", &shm::ShmFrameWriter::set_filter, py::arg("applied_epoch"), py::arg("quarantined"),
             "What the stream's filter gate says: the newest filter confirmed, and the frames refused so far")
        .def("beat", &shm::ShmFrameWriter::beat, py::arg("now_ns"),
             "The capture source delivered (a frame written or not): the heartbeat moves")
        .def("set_state", &shm::ShmFrameWriter::set_state, py::arg("state"), py::arg("error_code") = 0,
             "What the stream is doing now; readers are woken to see it")
        .def_property_readonly("state", &shm::ShmFrameWriter::state);

    m.def("state_of_stop", &shm::state_of_stop, py::arg("sck_domain"), py::arg("code"),
          "The state a stream's stop with this error puts it in (the native stream's own rule)");
    m.def("ring_clock_ns", &shm::steady_now_ns,
          "The ring's clock now, in ns: what capture times, display times and the heartbeat are stamped on "
          "(on macOS, the clock time.monotonic_ns() reads)");
    m.def("host_time_ns", &shm::host_time_ns, py::arg("host_time"),
          "A host time as the capture source gives it (macOS: mach absolute time, in ticks) on the ring's clock, "
          "in ns");

    m.def("ring_layout", []() {
            py::dict layout;
            layout["magic"] = shm::RING_MAGIC;
            layout["version"] = shm::RING_VERSION;
            layout["slot_count"] = shm::RING_SIZE;
            layout["max_dirty_rects"] = shm::MAX_DIRTY_RECTS;
            py::dict flags;
            flags["dirty_overflow"] = shm::FLAG_DIRTY_OVERFLOW;
            flags["status_given"] = shm::FLAG_STATUS_GIVEN;
            flags["dirty_given"] = shm::FLAG_DIRTY_GIVEN;
            flags["picture_changed"] = shm::FLAG_PICTURE_CHANGED;
            layout["flags"] = flags;
            py::dict states;
            states["starting"] = static_cast<uint32_t>(shm::STATE_STARTING);
            states["active"] = static_cast<uint32_t>(shm::STATE_ACTIVE);
            states["inactive"] = static_cast<uint32_t>(shm::STATE_INACTIVE);
            states["user_stopped"] = static_cast<uint32_t>(shm::STATE_USER_STOPPED);
            states["permission_denied"] = static_cast<uint32_t>(shm::STATE_PERMISSION_DENIED);
            states["stopped_error"] = static_cast<uint32_t>(shm::STATE_STOPPED_ERROR);
            states["stopped"] = static_cast<uint32_t>(shm::STATE_STOPPED);
            layout["states"] = states;
            layout["header_struct_size"] = sizeof(shm::RingHeader);
            layout["header_bytes"] = shm::header_bytes();
            layout["slot_meta_size"] = sizeof(shm::SlotMeta);
            py::dict offsets;
            offsets["magic"] = offsetof(shm::RingHeader, magic);
            offsets["version"] = offsetof(shm::RingHeader, version);
            offsets["writer_pid"] = offsetof(shm::RingHeader, writer_pid);
            offsets["frame_counter"] = offsetof(shm::RingHeader, frame_counter);
            offsets["latest_index"] = offsetof(shm::RingHeader, latest_index);
            offsets["heartbeat_ns"] = offsetof(shm::RingHeader, heartbeat_ns);
            offsets["content_seq"] = offsetof(shm::RingHeader, content_seq);
            offsets["beat_count"] = offsetof(shm::RingHeader, beat_count);
            offsets["stream_state"] = offsetof(shm::RingHeader, stream_state);
            offsets["last_error_code"] = offsetof(shm::RingHeader, last_error_code);
            offsets["filter_epoch"] = offsetof(shm::RingHeader, filter_epoch);
            offsets["quarantined"] = offsetof(shm::RingHeader, quarantined);
            offsets["slots"] = offsetof(shm::RingHeader, slots);
            offsets["slot_seq"] = offsetof(shm::SlotMeta, seq);          // within each slot's meta
            py::dict slot;                                                // each field's offset in a slot's meta
            slot["seq"] = offsetof(shm::SlotMeta, seq);
            slot["counter"] = offsetof(shm::SlotMeta, counter);
            slot["capture_ns"] = offsetof(shm::SlotMeta, capture_ns);
            slot["display_time_ns"] = offsetof(shm::SlotMeta, display_time_ns);
            slot["filter_epoch"] = offsetof(shm::SlotMeta, filter_epoch);
            slot["width"] = offsetof(shm::SlotMeta, width);
            slot["height"] = offsetof(shm::SlotMeta, height);
            slot["source_width"] = offsetof(shm::SlotMeta, source_width);
            slot["source_height"] = offsetof(shm::SlotMeta, source_height);
            slot["status"] = offsetof(shm::SlotMeta, status);
            slot["flags"] = offsetof(shm::SlotMeta, flags);
            slot["content_x"] = offsetof(shm::SlotMeta, content_x);
            slot["content_scale"] = offsetof(shm::SlotMeta, content_scale);
            slot["scale_factor"] = offsetof(shm::SlotMeta, scale_factor);
            slot["dirty_count"] = offsetof(shm::SlotMeta, dirty_count);
            slot["dirty"] = offsetof(shm::SlotMeta, dirty);
            layout["slot_offsets"] = slot;
            layout["offsets"] = offsets;
            layout["v1_writer_pid_offset"] = shm::V1_WRITER_PID_OFFSET;
            return layout;
        },
        "The frame ring's layout as this extension was compiled (shm_frame_bridge.h)");
}

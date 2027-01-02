"""
Fast Screen Capture Streaming Engine - Persistent 60 FPS ScreenCaptureKit Streams
"""
from __future__ import annotations
import collections.abc
import datetime
import typing
__all__: list[str] = ['CaptureScope', 'CaptureStream', 'FilterGate', 'RingReader', 'RingWriter', 'StreamConfig', 'StreamFrame', 'StreamManager', 'StreamStats', 'VERSION', 'estimate_stream_memory', 'get_recommended_fps', 'host_time_ns', 'is_screencapturekit_available', 'ring_clock_ns', 'ring_layout', 'state_of_stop']
class CaptureScope:
    """
    What a stream may show, and whether that hides something shown before (capture_scope.h)
    """
    def __init__(self, applications: collections.abc.Sequence[str], except_windows: collections.abc.Sequence[typing.SupportsInt | typing.SupportsIndex]) -> None:
        ...
    def everything(self) -> bool:
        """
        Whether it is the whole desktop
        """
    def excepts(self, window: typing.SupportsInt | typing.SupportsIndex) -> bool:
        ...
    def includes(self, application: str) -> bool:
        """
        Whether that application is in it ("": one that cannot be named)
        """
    def narrows(self, before: CaptureScope) -> bool:
        """
        Whether it hides anything *before* may have shown
        """
class StreamFrame:
    def __init__(self) -> None:
        ...
    def to_dict(self) -> dict:
        """
        Convert to dictionary with numpy array
        """
    @property
    def capture_latency(self) -> datetime.timedelta:
        ...
    @property
    def channels(self) -> int:
        ...
    @property
    def format(self) -> str:
        ...
    @property
    def frame_number(self) -> int:
        ...
    @property
    def gpu_accelerated(self) -> bool:
        ...
    @property
    def height(self) -> int:
        ...
    @property
    def memory_used(self) -> int:
        ...
    @property
    def timestamp(self) -> datetime.timedelta:
        ...
    @property
    def width(self) -> int:
        ...
class StreamConfig:
    def __init__(self) -> None:
        ...
    def set_error_callback(self, callback: collections.abc.Callable) -> None:
        """
        Set callback for errors
        """
    def set_frame_callback(self, callback: collections.abc.Callable) -> None:
        """
        Set callback for each frame (called on capture thread)
        """
    @property
    def capture_cursor(self) -> bool:
        """
        Capture cursor in frames
        """
    @capture_cursor.setter
    def capture_cursor(self, arg0: bool) -> None:
        ...
    @property
    def capture_shadow(self) -> bool:
        """
        Capture window shadows
        """
    @capture_shadow.setter
    def capture_shadow(self, arg0: bool) -> None:
        ...
    @property
    def drop_frames_on_overflow(self) -> bool:
        """
        Drop oldest frames if buffer full
        """
    @drop_frames_on_overflow.setter
    def drop_frames_on_overflow(self, arg0: bool) -> None:
        ...
    @property
    def jpeg_quality(self) -> int:
        """
        JPEG quality (1-100)
        """
    @jpeg_quality.setter
    def jpeg_quality(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
    @property
    def max_buffer_size(self) -> int:
        """
        Maximum frame buffer size (0 = unbounded)
        """
    @max_buffer_size.setter
    def max_buffer_size(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
    @property
    def output_format(self) -> str:
        """
        Output format: 'raw', 'jpeg', 'png'
        """
    @output_format.setter
    def output_format(self, arg0: str) -> None:
        ...
    @property
    def capture_scope(self) -> list[str] | None:
        """
        The applications this stream may capture (bundle ids); None: the stream does not start
        """
    @capture_scope.setter
    def capture_scope(self, arg0: collections.abc.Sequence[str] | None) -> None:
        ...
    @property
    def scope_except_windows(self) -> list[int]:
        """
        Windows left out although their application is in the scope (window ids)
        """
    @scope_except_windows.setter
    def scope_except_windows(self, arg0: collections.abc.Sequence[typing.SupportsInt | typing.SupportsIndex]) -> None:
        ...
    @property
    def content_timeout_ms(self) -> int:
        """
        The longest the capture source may take to say what can be shared (ms)
        """
    @content_timeout_ms.setter
    def content_timeout_ms(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
    @property
    def skip_idle_frames(self) -> bool:
        """
        Write only frames whose picture changed (ScreenCaptureKit's own status and changed regions)
        """
    @skip_idle_frames.setter
    def skip_idle_frames(self, arg0: bool) -> None:
        ...
    @property
    def resolution_scale(self) -> float:
        """
        Resolution scale (1.0 = native, 0.5 = half, 2.0 = retina)
        """
    @resolution_scale.setter
    def resolution_scale(self, arg0: typing.SupportsFloat | typing.SupportsIndex) -> None:
        ...
    @property
    def target_fps(self) -> int:
        """
        Target FPS (1-60)
        """
    @target_fps.setter
    def target_fps(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
    @property
    def use_gpu_acceleration(self) -> bool:
        """
        Enable GPU acceleration
        """
    @use_gpu_acceleration.setter
    def use_gpu_acceleration(self, arg0: bool) -> None:
        ...
class StreamStats:
    def __init__(self) -> None:
        ...
    def __repr__(self) -> str:
        ...
    @property
    def actual_fps(self) -> float:
        ...
    @property
    def avg_latency_ms(self) -> float:
        ...
    @property
    def bytes_processed(self) -> int:
        ...
    @property
    def early_frames(self) -> int:
        """
        Ring frames that arrived before their display time (the refresh they are shown at)
        """
    @property
    def current_buffer_size(self) -> int:
        ...
    @property
    def dropped_frames(self) -> int:
        ...
    @property
    def is_active(self) -> bool:
        ...
    @property
    def max_latency_ms(self) -> float:
        ...
    @property
    def min_latency_ms(self) -> float:
        ...
    @property
    def peak_buffer_size(self) -> int:
        ...
    @property
    def stream_start_time(self) -> datetime.timedelta:
        ...
    @property
    def total_frames(self) -> int:
        ...
class CaptureStream:
    def __init__(self, window_id: typing.SupportsInt | typing.SupportsIndex, config: StreamConfig = ...) -> None:
        """
        Create a continuous capture stream for a window
        """
    def __repr__(self) -> str:
        ...
    def get_all_frames(self) -> list:
        """
        Get all available frames (drains buffer)
        """
    def get_config(self) -> StreamConfig:
        """
        Get current configuration
        """
    def get_frame(self, timeout_ms: typing.SupportsInt | typing.SupportsIndex = 100) -> typing.Any:
        """
        Get latest frame (blocking with timeout)
        """
    def get_stats(self) -> StreamStats:
        """
        Get stream statistics
        """
    def get_window_id(self) -> int:
        """
        Get window ID being captured
        """
    def get_window_info(self) -> ...:
        """
        Get window information
        """
    def is_active(self) -> bool:
        """
        Check if stream is active
        """
    def last_error(self) -> str:
        """
        Why the last start() failed, when it said why ("" otherwise)
        """
    def stream_state(self) -> int:
        """
        What the stream's ring says it is doing (ring_layout()['states'])
        """
    def capturable_applications(self) -> list[tuple[str, int]]:
        """
        [(bundle id, pid)] of the applications the capture source can share now -- and what the next filter (start, set_scope) is built from; RuntimeError when the source does not say
        """
    def set_scope(self, bundle_ids: collections.abc.Sequence[str], except_windows: collections.abc.Sequence[typing.SupportsInt | typing.SupportsIndex], timeout_ms: typing.SupportsInt | typing.SupportsIndex) -> int:
        """
        Change the running stream's capture scope; every frame is quarantined until the capture source confirms it. The change's epoch, or 0 (last_error() says why): the stream then delivers nothing
        """
    def set_frame_rate(self, fps: typing.SupportsInt | typing.SupportsIndex, timeout_ms: typing.SupportsInt | typing.SupportsIndex) -> bool:
        """
        Change how often the running stream may deliver a frame, in place (no restart). False (last_error says why) when it is not running or the source refuses
        """
    def quarantine(self) -> int:
        """
        Keep no frame from now on, until a later set_scope is confirmed. Never blocks
        """
    def filter_epoch(self) -> int:
        """
        The newest change of the scope the capture source confirmed (0: none)
        """
    def take_now(self) -> None:
        """
        Put a picture taken now in the ring, stamped with when it was asked for (display_time_ns) and when it came (capture_ns). Wakes nobody. Never blocks for the picture
        """
    def quarantined(self) -> int:
        """
        Frames quarantined so far
        """
    def reset_stats(self) -> None:
        """
        Reset statistics
        """
    def start(self) -> bool:
        """
        Start the capture stream
        """
    def stop(self) -> None:
        """
        Stop the capture stream
        """
    def try_get_frame(self) -> typing.Any:
        """
        Get latest frame (non-blocking)
        """
    def update_config(self, config: StreamConfig) -> None:
        """
        Update stream configuration (restarts stream)
        """
class StreamManager:
    def __init__(self) -> None:
        """
        Create a stream manager for multiple concurrent streams
        """
    def __repr__(self) -> str:
        ...
    def create_stream(self, window_id: typing.SupportsInt | typing.SupportsIndex, config: StreamConfig = ...) -> str:
        """
        Create and start a new stream, returns stream ID
        """
    def create_stream_by_name(self, app_name: str, window_title: str = '', config: StreamConfig = ...) -> str:
        """
        Create stream from window name
        """
    def destroy_all_streams(self) -> None:
        """
        Stop all streams
        """
    def destroy_stream(self, stream_id: str) -> None:
        """
        Stop and destroy a stream
        """
    def get_active_stream_count(self) -> int:
        """
        Get number of active streams
        """
    def get_active_stream_ids(self) -> list[str]:
        """
        Get list of active stream IDs
        """
    def get_all_frames(self, timeout_ms: typing.SupportsInt | typing.SupportsIndex = 100) -> dict:
        """
        Get frames from all active streams
        """
    def get_all_stats(self) -> dict[str, StreamStats]:
        """
        Get statistics for all streams
        """
    def get_frame(self, stream_id: str, timeout_ms: typing.SupportsInt | typing.SupportsIndex = 100) -> typing.Any:
        """
        Get frame from specific stream
        """
    def get_stream_stats(self, stream_id: str) -> StreamStats:
        """
        Get statistics for specific stream
        """
    def get_total_memory_usage(self) -> int:
        """
        Get total memory usage across all streams
        """
    def set_max_concurrent_streams(self, max: typing.SupportsInt | typing.SupportsIndex) -> None:
        """
        Set maximum number of concurrent streams
        """
class FilterGate:
    """
    Which content filter a frame was captured under, and whether it may be kept (capture_filter_gate.h)
    """
    def __init__(self) -> None:
        ...
    def admit(self, display_time: typing.SupportsInt | typing.SupportsIndex) -> int:
        """
        The epoch a frame displayed at *display_time* is kept under; 0: quarantined
        """
    def applied(self) -> int:
        ...
    def begin(self) -> int:
        """
        A stream starts under a filter: its epoch, confirmed already (called before the source is started)
        """
    def confirm(self, epoch: typing.SupportsInt | typing.SupportsIndex, host_time: typing.SupportsInt | typing.SupportsIndex) -> bool:
        """
        The source applied the filter of *epoch* at *host_time*; False when a newer change was asked for since
        """
    def open(self) -> bool:
        """
        Whether the newest change is confirmed
        """
    def quarantined(self) -> int:
        ...
    def request(self) -> int:
        """
        A change of the filter is asked for: its epoch. Shuts the gate
        """
    def requested(self) -> int:
        ...
class RingReader:
    """
    Reads a frame ring: refuses one of another layout, and returns only whole frames (seqlock), copied
    """
    def __init__(self, name: str) -> None:
        ...
    def close(self) -> None:
        ...
    def filter_epoch(self) -> int:
        """
        The newest content filter the capture source confirmed (0: none said)
        """
    def quarantined(self) -> int:
        """
        Frames refused while a change of the content filter was in flight
        """
    def counter(self) -> int:
        """
        Frames committed so far
        """
    def changes_since(self, after: typing.SupportsInt | typing.SupportsIndex = 0) -> typing.Any:
        """
        {counter, lapped, changes}: what every frame committed after *after* said (no pixel copied), oldest first; lapped when some of them are no longer in the ring; None when it is not open
        """
    def ack_wake(self) -> int:
        """
        Take the wake before reading: 1, 0 at end of file (the writer is gone), -1 with no channel
        """
    def beat_count(self) -> int:
        """
        Deliveries from the source so far, a frame written or not
        """
    def content_seq(self) -> int:
        """
        Frames whose picture changed so far
        """
    def heartbeat_ns(self) -> int:
        """
        The writer's last delivery from the source (ring_clock_ns); 0 before the first
        """
    def last_error_code(self) -> int:
        """
        The source's error code with the last stop (0: none)
        """
    def open(self) -> bool:
        """
        Map the ring; False (with last_error) when it cannot be read
        """
    def probe(self) -> bool:
        """
        Be woken by the next delivery, a frame written or not (False: the writer is not in this process)
        """
    def read_latest(self, after: typing.SupportsInt | typing.SupportsIndex = 0, rgb: bool = False) -> typing.Any:
        """
        (frame, info) for the newest whole frame committed after *after* -- BGRA, or RGB when *rgb* -- or None when there is none newer
        """
    def stream_state(self) -> int:
        """
        What the stream is doing (ring_layout()['states'])
        """
    def take_beat_gap_max_ns(self) -> int:
        """
        The longest gap between two deliveries since last taken (ns); taking it resets it
        """
    def wake_fd(self) -> int:
        """
        The fd readable when a frame is committed (EOF when the writer is gone); -1 with last_error when its writer is not in this process
        """
    @property
    def channels(self) -> int:
        ...
    @property
    def frame_size(self) -> int:
        ...
    @property
    def height(self) -> int:
        ...
    @property
    def is_open(self) -> bool:
        ...
    @property
    def last_error(self) -> str:
        ...
    @property
    def width(self) -> int:
        ...
    @property
    def writer_pid(self) -> int:
        ...
class RingWriter:
    """
    Writes a frame ring it owns (a capture stream's own; here for tests of the ring)
    """
    def __init__(self, name: str) -> None:
        ...
    def close(self) -> None:
        ...
    def open(self, width: typing.SupportsInt | typing.SupportsIndex, height: typing.SupportsInt | typing.SupportsIndex, channels: typing.SupportsInt | typing.SupportsIndex = 4) -> bool:
        """
        Create the ring exclusively; False (with last_error) when another live writer holds it
        """
    def beat(self, now_ns: typing.SupportsInt | typing.SupportsIndex) -> None:
        """
        The capture source delivered (a frame written or not): the heartbeat moves
        """
    def deliveries(self) -> dict:
        """
        What its deliveries have been: frames committed, how long after its display time each timed one arrived (ns, signed), and how many arrived before it
        """
    def set_filter(self, applied_epoch: typing.SupportsInt | typing.SupportsIndex, quarantined: typing.SupportsInt | typing.SupportsIndex) -> None:
        """
        What the stream's filter gate says: the newest filter confirmed, and the frames refused so far
        """
    def set_state(self, state: typing.SupportsInt | typing.SupportsIndex, error_code: typing.SupportsInt | typing.SupportsIndex = 0) -> None:
        """
        What the stream is doing now; readers are woken to see it
        """
    def write(self, pixels: collections.abc.Buffer, timestamp_ns: typing.SupportsInt | typing.SupportsIndex = 0, status: typing.Any = None, dirty: typing.Any = None, source_size: typing.Any = None, content_rect: typing.Any = None, content_scale: typing.SupportsFloat = 0.0, scale_factor: typing.SupportsFloat = 0.0, display_time_ns: typing.SupportsInt | typing.SupportsIndex = 0, filter_epoch: typing.SupportsInt | typing.SupportsIndex = 0, asked_ns: typing.SupportsInt | typing.SupportsIndex = 0) -> None:
        """
        Commit one tight frame of the ring's size, with what the source said of it (the stream's rule for a change applies)
        """
    @property
    def is_open(self) -> bool:
        ...
    @property
    def last_error(self) -> str:
        ...
    @property
    def state(self) -> int:
        ...
def estimate_stream_memory(config: StreamConfig, width: typing.SupportsInt | typing.SupportsIndex, height: typing.SupportsInt | typing.SupportsIndex) -> int:
    """
    Estimate memory usage for stream configuration
    """
def get_recommended_fps(width: typing.SupportsInt | typing.SupportsIndex, height: typing.SupportsInt | typing.SupportsIndex, gpu_available: bool = True) -> int:
    """
    Get recommended FPS based on window size and capabilities
    """
def host_time_ns(host_time: typing.SupportsInt | typing.SupportsIndex) -> int:
    """
    A host time as the capture source gives it (macOS: mach absolute time, in ticks) on the ring's clock, in ns
    """
def is_screencapturekit_available() -> bool:
    """
    Check if ScreenCaptureKit is available (requires macOS 12.3+)
    """
def state_of_stop(sck_domain: bool, code: typing.SupportsInt | typing.SupportsIndex) -> int:
    """
    The state a stream's stop with this error puts it in (the native stream's own rule)
    """
def ring_clock_ns() -> int:
    """
    The clock the ring's heartbeat is stamped on (steady, ns)
    """
def ring_layout() -> dict:
    """
    The frame ring's layout as this extension was compiled (shm_frame_bridge.h)
    """
VERSION: str = '1.0.0'

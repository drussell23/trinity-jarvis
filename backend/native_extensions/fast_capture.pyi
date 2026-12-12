"""
Fast Screen Capture Engine for JARVIS Vision System
"""
from __future__ import annotations
import collections.abc
import datetime
import typing
__all__: list[str] = ['CaptureConfig', 'FastCaptureEngine', 'PerformanceMetrics', 'VERSION', 'WindowInfo', 'create_app_filter', 'create_size_filter', 'detect_optimal_format', 'estimate_capture_time', 'estimate_memory_usage']
class WindowInfo:
    app_name: str
    bundle_identifier: str
    is_fullscreen: bool
    is_minimized: bool
    is_visible: bool
    window_title: str
    def __init__(self) -> None:
        ...
    def __repr__(self) -> str:
        ...
    @property
    def alpha(self) -> float:
        ...
    @alpha.setter
    def alpha(self, arg0: typing.SupportsFloat | typing.SupportsIndex) -> None:
        ...
    @property
    def height(self) -> int:
        ...
    @height.setter
    def height(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
    @property
    def layer(self) -> int:
        ...
    @layer.setter
    def layer(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
    @property
    def metadata(self) -> dict[str, str]:
        ...
    @metadata.setter
    def metadata(self, arg0: collections.abc.Mapping[str, str]) -> None:
        ...
    @property
    def width(self) -> int:
        ...
    @width.setter
    def width(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
    @property
    def window_id(self) -> int:
        ...
    @window_id.setter
    def window_id(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
    @property
    def x(self) -> int:
        ...
    @x.setter
    def x(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
    @property
    def y(self) -> int:
        ...
    @y.setter
    def y(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
class CaptureConfig:
    capture_cursor: bool
    capture_metadata: bool
    capture_only_visible: bool
    capture_shadow: bool
    include_color_profile: bool
    maintain_aspect_ratio: bool
    output_format: str
    parallel_capture: bool
    use_gpu_acceleration: bool
    def __init__(self) -> None:
        ...
    def set_custom_filter(self, arg0: collections.abc.Callable) -> None:
        ...
    @property
    def exclude_apps(self) -> list[str]:
        ...
    @exclude_apps.setter
    def exclude_apps(self, arg0: collections.abc.Sequence[str]) -> None:
        ...
    @property
    def include_apps(self) -> list[str]:
        ...
    @include_apps.setter
    def include_apps(self, arg0: collections.abc.Sequence[str]) -> None:
        ...
    @property
    def jpeg_quality(self) -> int:
        ...
    @jpeg_quality.setter
    def jpeg_quality(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
    @property
    def max_height(self) -> int:
        ...
    @max_height.setter
    def max_height(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
    @property
    def max_threads(self) -> int:
        ...
    @max_threads.setter
    def max_threads(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
    @property
    def max_width(self) -> int:
        ...
    @max_width.setter
    def max_width(self, arg0: typing.SupportsInt | typing.SupportsIndex) -> None:
        ...
class PerformanceMetrics:
    def __repr__(self) -> str:
        ...
    @property
    def avg_capture_time_ms(self) -> float:
        ...
    @property
    def avg_cpu_usage(self) -> float:
        ...
    @property
    def avg_time_per_app(self) -> dict[str, float]:
        ...
    @property
    def bytes_processed(self) -> int:
        ...
    @property
    def captures_per_app(self) -> dict[str, int]:
        ...
    @property
    def failed_captures(self) -> int:
        ...
    @property
    def gpu_captures(self) -> int:
        ...
    @property
    def last_capture_time(self) -> datetime.timedelta:
        ...
    @property
    def max_capture_time_ms(self) -> float:
        ...
    @property
    def min_capture_time_ms(self) -> float:
        ...
    @property
    def p95_capture_time_ms(self) -> float:
        ...
    @property
    def p99_capture_time_ms(self) -> float:
        ...
    @property
    def peak_memory_usage(self) -> int:
        ...
    @property
    def start_time(self) -> datetime.timedelta:
        ...
    @property
    def successful_captures(self) -> int:
        ...
    @property
    def total_captures(self) -> int:
        ...
class FastCaptureEngine:
    def __init__(self) -> None:
        ...
    def capture_all_windows(self, config: CaptureConfig = ...) -> list:
        """
        Capture all windows
        """
    def capture_frontmost_window(self, config: CaptureConfig = ...) -> dict:
        """
        Capture the frontmost window
        """
    def capture_visible_windows(self, config: CaptureConfig = ...) -> list:
        """
        Capture only visible windows
        """
    def capture_window(self, window_id: typing.SupportsInt | typing.SupportsIndex, config: CaptureConfig = ...) -> dict:
        """
        Capture a single window by ID
        """
    def capture_window_by_name(self, app_name: str, window_title: str = '', config: CaptureConfig = ...) -> dict:
        """
        Capture a window by app name and optional window title
        """
    def capture_windows_by_app(self, app_name: str, config: CaptureConfig = ...) -> list:
        """
        Capture all windows from a specific application
        """
    def enable_metrics(self, enable: bool) -> None:
        """
        Enable or disable metrics collection
        """
    def find_window(self, app_name: str, window_title: str = '') -> typing.Any:
        """
        Find a specific window
        """
    def get_all_windows(self) -> list[WindowInfo]:
        """
        Get information about all windows
        """
    def get_default_config(self) -> CaptureConfig:
        """
        Get default capture configuration
        """
    def get_frontmost_window(self) -> typing.Any:
        """
        Get the frontmost window
        """
    def get_metrics(self) -> PerformanceMetrics:
        """
        Get performance metrics
        """
    def get_visible_windows(self) -> list[WindowInfo]:
        """
        Get information about visible windows only
        """
    def get_windows_by_app(self, app_name: str) -> list[WindowInfo]:
        """
        Get windows for a specific application
        """
    def reset_metrics(self) -> None:
        """
        Reset performance metrics
        """
    def set_capture_callback(self, callback: collections.abc.Callable) -> None:
        """
        Set callback for capture events
        """
    def set_default_config(self, config: CaptureConfig) -> None:
        """
        Set default capture configuration
        """
    def set_error_callback(self, callback: collections.abc.Callable) -> None:
        """
        Set callback for error events
        """
def create_app_filter(apps: collections.abc.Sequence[str]) -> collections.abc.Callable:
    """
    Create a filter for specific applications
    """
def create_size_filter(min_width: typing.SupportsInt | typing.SupportsIndex, min_height: typing.SupportsInt | typing.SupportsIndex) -> collections.abc.Callable:
    """
    Create a filter for minimum window size
    """
def detect_optimal_format(width: typing.SupportsInt | typing.SupportsIndex, height: typing.SupportsInt | typing.SupportsIndex, has_transparency: bool) -> str:
    """
    Detect optimal image format based on characteristics
    """
def estimate_capture_time(width: typing.SupportsInt | typing.SupportsIndex, height: typing.SupportsInt | typing.SupportsIndex, config: CaptureConfig) -> float:
    """
    Estimate capture time for given dimensions
    """
def estimate_memory_usage(width: typing.SupportsInt | typing.SupportsIndex, height: typing.SupportsInt | typing.SupportsIndex, format: str) -> int:
    """
    Estimate memory usage for given dimensions and format
    """
VERSION: str = '1.0.0'

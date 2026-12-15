"""
Native AirPlay Control Module
==============================

Production-grade native control for AirPlay displays.

Author: JARVIS Contributors
Date: 2025-10-15
"""

from .native_airplay_controller import (
    NativeAirPlayController,
    ConnectionResult,
    ConnectionMethod,
    get_native_controller,
)

__all__ = [
    "NativeAirPlayController",
    "ConnectionResult",
    "ConnectionMethod",
    "get_native_controller",
]

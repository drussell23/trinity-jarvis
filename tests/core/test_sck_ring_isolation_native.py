"""The built capture extension: a stream that names no ring writes none.

Run against the extension built from this tree's sources (native_products);
nothing is captured -- no stream is started.
"""
from __future__ import annotations

import importlib

import pytest

from tests import native_products

pytestmark = pytest.mark.native("fast-capture-stream")


def _extension():
    native_products.product("fast-capture-stream")
    return importlib.import_module("backend.native_extensions.fast_capture_stream")


def test_a_new_stream_config_names_no_ring():
    assert _extension().StreamConfig().shm_name == ""


def test_the_streaming_wrapper_hands_the_native_stream_no_ring():
    _extension()
    from backend.native_extensions.macos_sck_stream import StreamingConfig

    assert StreamingConfig().to_native_config().shm_name == ""


def test_a_ring_a_caller_names_is_kept():
    from backend.vision.shm_frame_reader import ring_name

    config = _extension().StreamConfig()
    config.shm_name = ring_name(display_id=21).decode()
    assert config.shm_name == "/jarvis_frame_bridge.21"

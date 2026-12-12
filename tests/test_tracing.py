# [Ouroboros] Modified by Ouroboros (op=op-01a16919-) at 2026-10-23 14:14 UTC
# Reason: `backend/core/tracing.py` has no corresponding test module. CREATE `tests/test_tracing.py` containing focused tests for 

import asyncio
import os
import threading
from unittest.mock import patch, MagicMock

import pytest

from backend.core.tracing import (
    SpanStatus,
    TraceContext,
    Span,
    Tracer,
    get_tracer,
    start_span,
    current_trace_id,
    current_trace,
    trace_id,
    inject_trace,
    extract_trace,
    inject_headers,
    extract_headers,
    traced,
)


class TestTraceContext:
    """Verify TraceContext behavior."""

    def test_new_root_creates_unique_ids(self):
        ctx1 = TraceContext.new_root("test")
        ctx2 = TraceContext.new_root("test")
        assert ctx1.trace_id != ctx2.trace_id
        assert ctx1.span_id != ctx2.span_id

    def test_create_child_shares_trace_id(self):
        parent = TraceContext.new_root("parent")
        child = parent.create_child("child")
        assert child.trace_id == parent.trace_id
        assert child.parent_span_id == parent.span_id

    def test_to_dict_serializes_correctly(self):
        ctx = TraceContext.new_root("test", attributes={"key": "value"})
        data = ctx.to_dict()
        assert data["trace_id"] == ctx.trace_id
        assert data["span_id"] == ctx.span_id
        assert data["operation_name"] == "test"
        assert data["attributes"] == {"key": "value"}

    def test_from_dict_deserializes_correctly(self):
        data = {
            "trace_id": "abc123",
            "span_id": "def456",
            "parent_span_id": "ghi789",
            "operation_name": "test_op",
            "wall_time": 123.456,
            "attributes": {"key": "value"},
            "baggage": {"bag": "item"}
        }
        ctx = TraceContext.from_dict(data)
        assert ctx.trace_id == "abc123"
        assert ctx.span_id == "def456"
        assert ctx.parent_span_id == "ghi789"
        assert ctx.operation_name == "test_op"
        assert ctx.wall_time == 123.456
        assert ctx.attributes == {"key": "value"}
        assert ctx.baggage == {"bag": "item"}

    def test_to_log_dict_formats_correctly(self):
        ctx = TraceContext.new_root("test")
        log_dict = ctx.to_log_dict()
        assert log_dict["trace_id"] == ctx.trace_id
        assert log_dict["span_id"] == ctx.span_id
        assert log_dict["operation"] == "test"
        assert log_dict["service"] == "jarvis-body"

    def test_stamp_message_adds_tracing_fields(self):
        ctx = TraceContext.new_root("test")
        msg = {"type": "command"}
        stamped = ctx.stamp_message(msg)
        assert stamped["_trace_id"] == ctx.trace_id
        assert stamped["_span_id"] == ctx.span_id
        assert stamped["_trace_op"] == "test"


class TestSpan:
    """Verify Span behavior."""

    def test_span_starts_with_unset_status(self):
        ctx = TraceContext.new_root("test")
        span = Span(ctx)
        assert span.status == SpanStatus.UNSET

    def test_span_sets_error_status(self):
        ctx = TraceContext.new_root("test")
        span = Span(ctx)
        try:
            raise ValueError("test error")
        except ValueError as e:
            span.set_error(e)
        assert span.status == SpanStatus.ERROR
        assert "test error" in span.status_description
        assert span.context.attributes["error.type"] == "ValueError"


    def test_span_duration_ms(self):
        ctx = TraceContext.new_root("test")
        span = Span(ctx)
        # Before finishing, duration should be None
        assert span.duration_ms is None
        # After finishing
        span.end_time = ctx.start_time + 1.0  # 1 second later
        assert abs(span.duration_ms - 1000.0) < 10.0  # Within 10ms tolerance




class TestTracer:
    """Verify Tracer behavior."""

    def test_get_tracer_returns_singleton(self):
        tracer1 = get_tracer()
        tracer2 = get_tracer()
        assert tracer1 is tracer2

    def test_start_span_creates_new_root_when_no_current_span(self):
        tracer = get_tracer()
        with tracer.start_span("test") as span:
            assert span.context.operation_name == "test"
            assert span.context.parent_span_id is None

    def test_start_span_creates_child_when_current_span_exists(self):
        tracer = get_tracer()
        with tracer.start_span("parent") as parent:
            with tracer.start_span("child") as child:
                assert child.context.parent_span_id == parent.context.span_id
                assert child.context.trace_id == parent.context.trace_id

    def test_inject_and_extract_trace_context(self):
        tracer = get_tracer()
        
        # Create a trace context
        with tracer.start_span("test") as span:
            carrier = {}
            tracer.inject(carrier)
            
            # Extract it back
            extracted = tracer.extract(carrier)
            assert extracted is not None
            assert extracted.trace_id == span.context.trace_id
            assert extracted.span_id == span.context.span_id




    def test_extract_trace_function(self):
        msg = {
            "_trace_id": "abc123",
            "_span_id": "def456",
            "_trace_op": "test_op"
        }
        ctx = extract_trace(msg)
        assert ctx is not None
        assert ctx.trace_id == "abc123"
        assert ctx.span_id == "def456"
        assert ctx.operation_name == "test_op"


class TestTracedDecorator:
    """Verify @traced decorator behavior."""

    def test_traced_decorator_starts_span(self):
        tracer = get_tracer()
        
        @traced("decorated_test")
        async def test_func():
            return "done"
        
        result = asyncio.run(test_func())
        assert result == "done"

    def test_traced_decorator_with_error(self):
        tracer = get_tracer()
        
        @traced("error_test")
        async def error_func():
            raise ValueError("test error")
        
        with pytest.raises(ValueError):
            asyncio.run(error_func())

    def test_traced_decorator_with_timeout(self):
        tracer = get_tracer()
        
        @traced("timeout_test")
        async def timeout_func():
            await asyncio.sleep(1.0)
            return "done"
        
        with pytest.raises(asyncio.TimeoutError):
            asyncio.run(asyncio.wait_for(timeout_func(), timeout=0.1))


class TestContextPropagation:
    """Verify context propagation through async/await and threads."""

    def test_current_trace_id_returns_none_when_no_context(self):
        assert current_trace_id() is None

    def test_current_trace_id_returns_trace_id(self):
        tracer = get_tracer()
        with tracer.start_span("test") as span:
            trace_id = current_trace_id()
            assert trace_id == span.context.trace_id

    def test_current_trace_returns_none_when_no_context(self):
        assert current_trace() is None


    def test_trace_id_function(self):
        tracer = get_tracer()
        with tracer.start_span("test") as span:
            tid = trace_id()
            assert tid == span.context.trace_id


class TestEnvironmentVariables:
    """Verify environment variable handling."""



# [Ouroboros] Modified by Ouroboros (op=op-01a16c64-) at 2026-10-24 05:36 UTC
# Reason: `backend/core/resilience/correlation_context.py` has no corresponding test module. CREATE `tests/test_correlation_contex

import asyncio
import os
import threading
from unittest.mock import patch, MagicMock
import pytest
from backend.core.resilience.correlation_context import (
    CorrelationContext,
    SpanInfo,
    get_current_context,
    set_current_context,
    get_current_correlation_id,
    get_correlated_logger,
    inject_correlation,
    extract_correlation,
    correlate,
    with_correlation,
)


class TestSpanInfo:
    """Verify SpanInfo behavior."""

    def test_duration_ms(self):
        span = SpanInfo(
            span_id="span123",
            operation="test_op",
            start_time=100.0,
            end_time=105.0,
        )
        assert span.duration_ms == 5000.0

    def test_duration_ms_none_when_no_end_time(self):
        span = SpanInfo(
            span_id="span123",
            operation="test_op",
            start_time=100.0,
        )
        assert span.duration_ms is None

    def test_to_dict(self):
        span = SpanInfo(
            span_id="span123",
            operation="test_op",
            start_time=100.0,
            end_time=105.0,
            status="success",
            error_message="test error",
            metadata={"key": "value"},
        )
        result = span.to_dict()
        assert result["span_id"] == "span123"
        assert result["operation"] == "test_op"
        assert result["start_time"] == 100.0
        assert result["end_time"] == 105.0
        assert result["duration_ms"] == 5000.0
        assert result["status"] == "success"
        assert result["error_message"] == "test error"
        assert result["metadata"] == {"key": "value"}
        assert result["children"] == []


class TestCorrelationContext:
    """Verify CorrelationContext behavior."""


    def test_generate_id_with_prefix(self):
        prefix = "test"
        id1 = CorrelationContext.generate_id(prefix)
        assert id1.startswith("test-")

    def test_create_new_context(self):
        ctx = CorrelationContext.create("test_operation", source_repo="test_repo")
        assert ctx.correlation_id is not None
        assert ctx.source_repo == "test_repo"
        assert ctx.root_span.operation == "test_operation"
        assert ctx.current_span is not None
        assert ctx.current_span == ctx.root_span

    def test_create_with_parent_context(self):
        parent = CorrelationContext.create("parent_op")
        child = CorrelationContext.create("child_op", parent=parent)
        assert child.parent_id == parent.correlation_id
        assert child.source_repo == "jarvis"
        assert child.root_span.operation == "child_op"

    def test_create_with_timeout(self):
        ctx = CorrelationContext.create("test_op", timeout=10.0)
        assert ctx.request_deadline is not None
        assert ctx.request_deadline > asyncio.get_event_loop().time()

    def test_create_inherits_baggage_from_parent(self):
        parent = CorrelationContext.create("parent")
        parent.set_baggage("test_key", "test_value")
        child = CorrelationContext.create("child", parent=parent)
        assert child.get_baggage("test_key") == "test_value"

    def test_from_dict(self):
        data = {
            "correlation_id": "abc123",
            "parent_id": "def456",
            "source_repo": "test_repo",
            "source_component": "test_component",
            "created_at": 123.456,
            "baggage": {"key": "value"},
            "request_deadline": 456.789,
        }
        ctx = CorrelationContext.from_dict(data)
        assert ctx.correlation_id == "abc123"
        assert ctx.parent_id == "def456"
        assert ctx.source_repo == "test_repo"
        assert ctx.source_component == "test_component"
        assert ctx.created_at == 123.456
        assert ctx.baggage == {"key": "value"}
        assert ctx.request_deadline == 456.789

    def test_to_dict(self):
        ctx = CorrelationContext.create("test_op")
        ctx.set_baggage("test_key", "test_value")
        data = ctx.to_dict()
        assert data["correlation_id"] == ctx.correlation_id
        assert data["parent_id"] is None
        assert data["source_repo"] == "jarvis"
        assert data["source_component"] is None
        assert data["baggage"] == {"test_key": "test_value"}
        assert data["request_deadline"] is None

    def test_to_headers(self):
        ctx = CorrelationContext.create("test_op")
        ctx.set_baggage("test_key", "test_value")
        headers = ctx.to_headers()
        assert headers["X-Correlation-ID"] == ctx.correlation_id
        assert headers["X-Source-Repo"] == "jarvis"
        assert headers["X-Baggage-test_key"] == "test_value"

    def test_from_headers(self):
        headers = {
            "X-Correlation-ID": "abc123",
            "X-Parent-Correlation-ID": "def456",
            "X-Source-Repo": "test_repo",
            "X-Source-Component": "test_component",
            "X-Baggage-test_key": "test_value",
        }
        ctx = CorrelationContext.from_headers(headers)
        assert ctx.correlation_id == "abc123"
        assert ctx.parent_id == "def456"
        assert ctx.source_repo == "test_repo"
        assert ctx.source_component == "test_component"
        assert ctx.baggage["test_key"] == "test_value"

    def test_remaining_time(self):
        ctx = CorrelationContext.create("test_op", timeout=5.0)
        remaining = ctx.remaining_time
        assert remaining is not None
        assert remaining > 0
        assert remaining <= 5.0

    def test_is_expired(self):
        ctx = CorrelationContext.create("test_op", timeout=-1.0)  # Already expired
        assert ctx.is_expired is True

    def test_set_and_get_baggage(self):
        ctx = CorrelationContext.create("test_op")
        ctx.set_baggage("test_key", "test_value")
        assert ctx.get_baggage("test_key") == "test_value"
        assert ctx.get_baggage("nonexistent", "default") == "default"

    def test_start_span(self):
        ctx = CorrelationContext.create("parent_op")
        span = ctx.start_span("child_op")
        assert span.operation == "child_op"
        assert span.span_id is not None
        assert len(ctx.root_span.children) == 1
        assert ctx.current_span == span

    def test_end_span(self):
        ctx = CorrelationContext.create("parent_op")
        span = ctx.start_span("child_op")
        ctx.end_span(span, status="success", error="test error")
        assert span.end_time is not None
        assert span.status == "success"
        assert span.error_message == "test error"

    def test_span_context_manager(self):
        ctx = CorrelationContext.create("parent_op")
        with ctx.span("child_op") as span:
            assert span.operation == "child_op"
            assert ctx.current_span == span
        assert span.end_time is not None

    def test_get_trace(self):
        ctx = CorrelationContext.create("test_op")
        trace = ctx.get_trace()
        assert trace is not None
        assert trace["operation"] == "test_op"

    def test_get_trace_none_when_no_root_span(self):
        ctx = CorrelationContext.create("test_op")
        ctx.root_span = None
        trace = ctx.get_trace()
        assert trace is None


class TestContextManagement:
    """Verify context management functions."""

    def test_get_current_context(self):
        # Should return None by default
        assert get_current_context() is None

    def test_set_current_context(self):
        ctx = CorrelationContext.create("test")
        set_current_context(ctx)
        assert get_current_context() is ctx


    def test_get_current_correlation_id_with_context(self):
        ctx = CorrelationContext.create("test")
        set_current_context(ctx)
        assert get_current_correlation_id() == ctx.correlation_id


class TestCorrelationFunctions:
    """Verify correlation utility functions."""

    def test_inject_correlation(self):
        data = {}
        ctx = CorrelationContext.create("test")
        with ctx.span("inner"):
            result = inject_correlation(data)
            assert "_correlation" in result


    def test_with_correlation_context_manager(self):
        with with_correlation("test_op"):
            current_ctx = get_current_context()
            assert current_ctx is not None
            assert current_ctx.root_span.operation == "test_op"

    def test_correlate_decorator(self):
        @correlate(operation="decorated_test")
        async def test_func():
            return "done"
        
        result = asyncio.run(test_func())
        assert result == "done"

    def test_correlate_decorator_with_error(self):
        @correlate(operation="error_test")
        async def error_func():
            raise ValueError("test error")
        
        with pytest.raises(ValueError):
            asyncio.run(error_func())

    def test_get_correlated_logger(self):
        logger = get_correlated_logger("test_logger")
        assert logger is not None
        assert hasattr(logger, "process")

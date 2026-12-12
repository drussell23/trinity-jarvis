# [Ouroboros] Modified by Ouroboros (op=op-01a16957-) at 2026-10-23 15:22 UTC
# Reason: `backend/core/trinity_observability.py` has no corresponding test module. CREATE `tests/test_trinity_observability.py` c

from __future__ import annotations
import asyncio
import json
import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from backend.core.trinity_observability import (
    ObservabilityConfig,
    SpanKind,
    SpanStatus,
    SpanContext,
    Span,
    DistributedTracer,
    MetricType,
    MetricSample,
    HistogramBucket,
    Counter,
    Gauge,
    Histogram,
    MetricsCollector,
    LogLevel,
    LogEntry,
    CentralizedLogger,
    ProfileSample,
    FlameNode,
    PerformanceProfiler,
    ErrorFingerprint,
    ErrorEvent,
    ErrorGroup,
    ErrorAggregator,
)

class TestTrinityObservability:
    def test_import_smoke(self):
        """Verify the module can be imported without errors."""
        assert True  # If we reach here, import succeeded

    def test_observability_config_defaults(self):
        """Test ObservabilityConfig default values."""
        config = ObservabilityConfig()
        assert config.tracing_enabled is True
        assert config.metrics_enabled is True
        assert config.logging_enabled is True
        assert config.profiling_enabled is True
        assert config.error_aggregation_enabled is True
        assert config.health_check_interval == 5.0
        assert config.node_id.startswith("jarvis-")

    def test_span_context_generate(self):
        """Test SpanContext.generate()."""
        ctx = SpanContext.generate()
        assert len(ctx.trace_id) == 48  # 32 hex chars + 16 hex chars
        assert len(ctx.span_id) == 16  # 16 hex chars
        assert ctx.trace_flags == 1

    def test_span_context_from_traceparent_valid(self):
        """Test SpanContext.from_traceparent with valid input."""
        traceparent = "00-12345678901234567890123456789012-1234567890123456-01"
        ctx = SpanContext.from_traceparent(traceparent)
        assert ctx is not None
        assert ctx.trace_id == "12345678901234567890123456789012"
        assert ctx.span_id == "1234567890123456"
        assert ctx.trace_flags == 1

    def test_span_context_from_traceparent_invalid(self):
        """Test SpanContext.from_traceparent with invalid input."""
        traceparent = "invalid-traceparent"
        ctx = SpanContext.from_traceparent(traceparent)
        assert ctx is None

    def test_span_context_to_traceparent(self):
        """Test SpanContext.to_traceparent()."""
        ctx = SpanContext(
            trace_id="12345678901234567890123456789012",
            span_id="1234567890123456",
            trace_flags=1
        )
        traceparent = ctx.to_traceparent()
        assert traceparent == "00-12345678901234567890123456789012-1234567890123456-01"

    def test_span_context_is_sampled(self):
        """Test SpanContext.is_sampled property."""
        ctx = SpanContext.generate()
        assert ctx.is_sampled is True  # Default trace_flags=1

        ctx.trace_flags = 0
        assert ctx.is_sampled is False

    def test_span_duration_ms(self):
        """Test Span.duration_ms property."""
        span = Span(
            context=SpanContext.generate(),
            name="test-span",
            kind=SpanKind.INTERNAL
        )
        
        # Test active span (no end_time)
        duration = span.duration_ms
        assert isinstance(duration, float)
        assert duration > 0

        # Test ended span
        span.end()
        duration = span.duration_ms
        assert isinstance(duration, float)

    def test_span_to_dict(self):
        """Test Span.to_dict()."""
        ctx = SpanContext.generate()
        span = Span(
            context=ctx,
            name="test-span",
            kind=SpanKind.INTERNAL,
            attributes={"key": "value"}
        )

        span_dict = span.to_dict()
        assert span_dict["trace_id"] == ctx.trace_id
        assert span_dict["span_id"] == ctx.span_id
        assert span_dict["name"] == "test-span"
        assert span_dict["kind"] == "internal"
        assert span_dict["attributes"] == {"key": "value"}
        assert span_dict["status"] == "unset"

    @pytest.mark.asyncio
    async def test_distributed_tracer_start_stop(self):
        """Test DistributedTracer start and stop."""
        config = ObservabilityConfig()
        tracer = DistributedTracer(config)
        
        await tracer.start()
        assert tracer._running is True
        
        await tracer.stop()
        assert tracer._running is False

    @pytest.mark.asyncio
    async def test_distributed_tracer_sampling(self):
        """Test DistributedTracer sampling logic."""
        config = ObservabilityConfig(trace_sample_rate=0.0)  # 0% sampling
        tracer = DistributedTracer(config)
        
        trace_id = "12345678901234567890123456789012"
        sampled = tracer._should_sample(trace_id)
        assert sampled is False

    @pytest.mark.asyncio
    async def test_distributed_tracer_span_context_propagation(self):
        """Test DistributedTracer context propagation."""
        config = ObservabilityConfig()
        tracer = DistributedTracer(config)
        
        await tracer.start()
        
        # Start a span
        async with tracer.start_span("test-span") as span:
            assert span is not None
            assert span.name == "test-span"
            
            # Test current trace ID
            trace_id = tracer.get_current_trace_id()
            assert trace_id == span.context.trace_id
        
        await tracer.stop()


    def test_gauge_operations(self):
        """Test Gauge operations."""
        gauge = Gauge("test_gauge", "A test gauge", ["env"])
        
        # Test set
        gauge.set(10.0, env="prod")
        samples = gauge.get_samples()
        assert len(samples) == 1
        assert samples[0].value == 10.0
        
        # Test inc and dec
        gauge.inc(5.0, env="prod")
        samples = gauge.get_samples()
        assert samples[0].value == 15.0
        
        gauge.dec(3.0, env="prod")
        samples = gauge.get_samples()
        assert samples[0].value == 12.0

    def test_histogram_operations(self):
        """Test Histogram operations."""
        histogram = Histogram("test_histogram", "A test histogram", ["env"], buckets=[0.5, 1.0, 2.0])
        
        # Test observe
        histogram.observe(0.7, env="prod")
        samples = histogram.get_samples()
        assert len(samples) >= 1  # At least one sample for the histogram

    def test_centralized_logger_smoke(self):
        """Test CentralizedLogger basic functionality."""
        config = ObservabilityConfig()
        logger = CentralizedLogger(config)
        
        # Just test it can be instantiated without errors
        assert logger is not None

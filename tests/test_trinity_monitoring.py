# [Ouroboros] Modified by Ouroboros (op=op-01a16306-) at 2026-10-22 09:55 UTC
# Reason: `backend/core/trinity_monitoring.py` has no corresponding test module. CREATE `tests/test_trinity_monitoring.py` contain

import asyncio
import json
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.trinity_monitoring import (
    Alert,
    AlertManager,
    AlertRule,
    AlertSeverity,
    DistributedTracer,
    HealthCheck,
    HealthMonitor,
    HealthStatus,
    Metric,
    MetricType,
    MetricsCollector,
    MonitoringConfig,
    RepoType,
    TraceSpan,
    TrinityMonitoring,
)


class TestMonitoringConfig:
    def test_default_values(self):
        """Test that default configuration values are set correctly."""
        assert MonitoringConfig.METRICS_PATH == str(Path.home() / ".jarvis" / "trinity" / "metrics")
        assert MonitoringConfig.TRACES_PATH == str(Path.home() / ".jarvis" / "trinity" / "traces")
        assert MonitoringConfig.METRICS_INTERVAL == 10.0
        assert MonitoringConfig.HEALTH_CHECK_INTERVAL == 30.0
        assert MonitoringConfig.AGGREGATION_INTERVAL == 60.0
        assert MonitoringConfig.METRICS_RETENTION_HOURS == 168
        assert MonitoringConfig.TRACES_RETENTION_HOURS == 24
        assert MonitoringConfig.ALERT_COOLDOWN_SECONDS == 300.0
        assert MonitoringConfig.DASHBOARD_PORT == 9090


class TestMetric:
    def test_to_dict(self):
        """Test Metric to_dict method."""
        metric = Metric(
            name="test_metric",
            value=42.0,
            metric_type=MetricType.COUNTER,
            labels={"env": "test"},
            repo=RepoType.JARVIS
        )
        result = metric.to_dict()
        assert result["name"] == "test_metric"
        assert result["value"] == 42.0
        assert result["type"] == "counter"
        assert result["labels"] == {"env": "test"}
        assert result["repo"] == "jarvis"


class TestHealthCheck:
    def test_to_dict(self):
        """Test HealthCheck to_dict method."""
        check = HealthCheck(
            component="test_component",
            repo=RepoType.PRIME,
            status=HealthStatus.HEALTHY,
            latency_ms=100.0,
            message="Test message",
            details={"key": "value"}
        )
        result = check.to_dict()
        assert result["component"] == "test_component"
        assert result["repo"] == "prime"
        assert result["status"] == "healthy"
        assert result["latency_ms"] == 100.0
        assert result["message"] == "Test message"
        assert result["details"] == {"key": "value"}


class TestTraceSpan:
    def test_to_dict(self):
        """Test TraceSpan to_dict method."""
        span = TraceSpan(
            trace_id="test_trace",
            span_id="test_span",
            operation="test_operation",
            repo=RepoType.REACTOR,
            tags={"tag1": "value1"}
        )
        result = span.to_dict()
        assert result["trace_id"] == "test_trace"
        assert result["span_id"] == "test_span"
        assert result["operation"] == "test_operation"
        assert result["repo"] == "reactor"
        assert result["tags"] == {"tag1": "value1"}


class TestAlert:
    def test_to_dict(self):
        """Test Alert to_dict method."""
        alert = Alert(
            name="test_alert",
            severity=AlertSeverity.ERROR,
            message="Test alert message",
            repo=RepoType.JARVIS,
            component="test_component",
            metric_name="test_metric",
            metric_value=100.0,
            threshold=50.0
        )
        result = alert.to_dict()
        assert result["name"] == "test_alert"
        assert result["severity"] == "error"
        assert result["message"] == "Test alert message"
        assert result["repo"] == "jarvis"
        assert result["component"] == "test_component"
        assert result["metric_name"] == "test_metric"
        assert result["metric_value"] == 100.0
        assert result["threshold"] == 50.0


class TestMetricsCollector:
    async def test_record_and_get_metrics(self):
        """Test recording and retrieving metrics."""
        collector = MetricsCollector()
        metric1 = Metric(name="test_metric", value=10.0, repo=RepoType.JARVIS)
        metric2 = Metric(name="test_metric", value=20.0, repo=RepoType.PRIME)

        await collector.record(metric1)
        await collector.record(metric2)

        # Get all metrics
        all_metrics = await collector.get_metrics()
        assert len(all_metrics) == 2

        # Filter by repo
        jarvis_metrics = await collector.get_metrics(repo=RepoType.JARVIS)
        assert len(jarvis_metrics) == 1
        assert jarvis_metrics[0].value == 10.0

        # Filter by name
        filtered_metrics = await collector.get_metrics(name_filter="test_metric")
        assert len(filtered_metrics) == 2

    async def test_get_summary(self):
        """Test getting metrics summary."""
        collector = MetricsCollector()
        metric1 = Metric(name="cpu_usage", value=80.0, metric_type=MetricType.GAUGE, repo=RepoType.JARVIS)
        metric2 = Metric(name="memory_usage", value=60.0, metric_type=MetricType.GAUGE, repo=RepoType.JARVIS)

        await collector.record(metric1)
        await collector.record(metric2)

        summary = await collector.get_summary()
        assert "gauges" in summary
        assert "counters" in summary
        assert "histograms" in summary



class TestDistributedTracer:
    def test_start_trace(self):
        """Test starting a trace."""
        tracer = DistributedTracer(RepoType.JARVIS)
        span = tracer.start_trace("test_operation")
        assert span.trace_id is not None
        assert span.span_id is not None
        assert span.operation == "test_operation"
        assert span.repo == RepoType.JARVIS

    async def test_finish_span(self):
        """Test finishing a span."""
        tracer = DistributedTracer(RepoType.JARVIS)
        span = tracer.start_trace("test_operation")
        await tracer.finish_span(span, "ok")
        assert span.end_time is not None
        assert span.duration_ms > 0
        assert span.status == "ok"

    async def test_get_trace(self):
        """Test getting a trace."""
        tracer = DistributedTracer(RepoType.JARVIS)
        span = tracer.start_trace("test_operation")
        await tracer.finish_span(span)
        
        trace = await tracer.get_trace(span.trace_id)
        assert trace is not None
        assert len(trace) == 1
        assert trace[0].span_id == span.span_id



class TestHealthMonitor:

    async def test_get_overall_status(self):
        """Test getting overall system health status."""
        monitor = HealthMonitor()
        
        # Test healthy state
        check1 = HealthCheck(component="comp1", repo=RepoType.JARVIS, status=HealthStatus.HEALTHY)
        await monitor.record_check(check1)
        
        status, details = await monitor.get_overall_status()
        assert status == HealthStatus.HEALTHY
        assert "All components healthy" in details["message"]

        # Test degraded state
        check2 = HealthCheck(component="comp2", repo=RepoType.JARVIS, status=HealthStatus.DEGRADED)
        await monitor.record_check(check2)
        
        status, details = await monitor.get_overall_status()
        assert status == HealthStatus.DEGRADED

        # Test unhealthy state
        check3 = HealthCheck(component="comp3", repo=RepoType.JARVIS, status=HealthStatus.UNHEALTHY)
        await monitor.record_check(check3)
        
        status, details = await monitor.get_overall_status()
        assert status == HealthStatus.UNHEALTHY


class TestAlertManager:
    def test_add_rule(self):
        """Test adding an alert rule."""
        manager = AlertManager()
        rule = AlertRule(
            name="test_rule",
            metric_name="cpu_usage",
            condition="gt",
            threshold=80.0,
            severity=AlertSeverity.WARNING
        )
        manager.add_rule(rule)
        
        # Test that rules are stored
        assert len(manager._rules) == 1

    def test_add_handler(self):
        """Test adding an alert handler."""
        manager = AlertManager()
        handler = MagicMock()
        manager.add_handler(handler)
        
        # Test that handlers are stored
        assert len(manager._handlers) == 1

    async def test_evaluate(self):
        """Test evaluating metrics against rules."""
        manager = AlertManager()
        rule = AlertRule(
            name="test_rule",
            metric_name="cpu_usage",
            condition="gt",
            threshold=80.0,
            severity=AlertSeverity.WARNING
        )
        manager.add_rule(rule)
        
        # Test with no metrics
        alerts = await manager.evaluate([])
        assert len(alerts) == 0

    async def test_get_active_alerts(self):
        """Test getting active alerts."""
        manager = AlertManager()
        alert = Alert(name="test_alert", severity=AlertSeverity.WARNING)
        manager._active_alerts[alert.alert_id] = alert
        
        alerts = await manager.get_active_alerts()
        assert len(alerts) == 1

    async def test_acknowledge_and_resolve(self):
        """Test acknowledging and resolving alerts."""
        manager = AlertManager()
        alert = Alert(name="test_alert", severity=AlertSeverity.WARNING)
        manager._active_alerts[alert.alert_id] = alert
        
        # Test acknowledge
        result = await manager.acknowledge(alert.alert_id)
        assert result is True
        assert manager._active_alerts[alert.alert_id].acknowledged is True
        
        # Test resolve
        result = await manager.resolve(alert.alert_id)
        assert result is True
        assert alert.alert_id not in manager._active_alerts


class TestTrinityMonitoring:
    async def test_create(self):
        """Test creating TrinityMonitoring instance."""
        monitoring = await TrinityMonitoring.create(RepoType.JARVIS)
        assert monitoring is not None
        assert monitoring.local_repo == RepoType.JARVIS







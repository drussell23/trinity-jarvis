"""
JARVIS Neural Mesh - Production Agents

Expose agent classes without eagerly importing the
entire agent fleet. This keeps focused imports like
`backend.neural_mesh.agents.google_workspace_agent` from pulling in unrelated
modules such as visual monitoring.
"""

from __future__ import annotations

from importlib import import_module
from typing import Dict, Tuple

_EXPORTS: Dict[str, Tuple[str, str]] = {
    "MemoryAgent": (".memory_agent", "MemoryAgent"),
    "HealthMonitorAgent": (".health_monitor_agent", "HealthMonitorAgent"),
    "ContextTrackerAgent": (".context_tracker_agent", "ContextTrackerAgent"),
    "ErrorAnalyzerAgent": (".error_analyzer_agent", "ErrorAnalyzerAgent"),
    "PatternRecognitionAgent": (".pattern_recognition_agent", "PatternRecognitionAgent"),
    "WebSearchAgent": (".web_search_agent", "WebSearchAgent"),
    "AccessibilityResolver": (".accessibility_resolver", "AccessibilityResolver"),
    "get_accessibility_resolver": (".accessibility_resolver", "get_accessibility_resolver"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    """Import agent exports on demand to avoid package-wide side effects."""
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module_name, attr_name = target
    module = import_module(module_name, __name__)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value

"""
JARVIS agent library: the agents the task router builds (``agent_bindings``)
and the core they share.

- Agent Communication Bus: async message passing between agents
- Shared Knowledge Graph: searchable collective memory
- Agent Registry: service discovery and health
- Multi-Agent Orchestrator: workflow coordination and task decomposition
- Base Agent: the one interface every agent implements

Every agent runs standalone (``BaseNeuralMeshAgent.initialize()`` with no
bus): the router instantiates it from its binding and calls it. The mesh
runtime that once started a coordinator, a JARVIS bridge, crews and health
monitors at boot -- and registered no agent the senses use -- was removed
2026-12-16 (it cost the 16 GB Mac boot time and memory for nothing).

All exports are loaded on first access.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

# Only import for type checking, not at runtime
if TYPE_CHECKING:
    from .data_models import (
        MessageType,
        MessagePriority,
        AgentMessage,
        KnowledgeEntry,
        KnowledgeRelationship,
        KnowledgeType,
        AgentInfo,
        AgentStatus,
        WorkflowTask,
        WorkflowResult,
        ExecutionStrategy,
        HealthStatus,
    )
    from .communication.agent_communication_bus import AgentCommunicationBus
    from .knowledge.shared_knowledge_graph import SharedKnowledgeGraph
    from .registry.agent_registry import AgentRegistry
    from .orchestration.multi_agent_orchestrator import MultiAgentOrchestrator
    from .base.base_neural_mesh_agent import BaseNeuralMeshAgent
    from .config import NeuralMeshConfig


__version__ = "3.0.0"  # mesh runtime removed; agent library + core
__author__ = "JARVIS AI System"

# =============================================================================
# HYPER-SPEED LAZY LOADING SYSTEM v8.0
# =============================================================================
# All imports are JIT-loaded on first access, reducing import time by 50x.
# This is critical for fast startup as neural_mesh imports many heavy modules.
# =============================================================================

_lazy_modules = {
    # Data Models (lightweight, but defer anyway for consistency)
    "MessageType": (".data_models", "MessageType"),
    "MessagePriority": (".data_models", "MessagePriority"),
    "AgentMessage": (".data_models", "AgentMessage"),
    "KnowledgeEntry": (".data_models", "KnowledgeEntry"),
    "KnowledgeRelationship": (".data_models", "KnowledgeRelationship"),
    "KnowledgeType": (".data_models", "KnowledgeType"),
    "AgentInfo": (".data_models", "AgentInfo"),
    "AgentStatus": (".data_models", "AgentStatus"),
    "WorkflowTask": (".data_models", "WorkflowTask"),
    "WorkflowResult": (".data_models", "WorkflowResult"),
    "ExecutionStrategy": (".data_models", "ExecutionStrategy"),
    "HealthStatus": (".data_models", "HealthStatus"),

    # Core Components (heavy - defer loading)
    "AgentCommunicationBus": (".communication.agent_communication_bus", "AgentCommunicationBus"),
    "SharedKnowledgeGraph": (".knowledge.shared_knowledge_graph", "SharedKnowledgeGraph"),
    "AgentRegistry": (".registry.agent_registry", "AgentRegistry"),
    "MultiAgentOrchestrator": (".orchestration.multi_agent_orchestrator", "MultiAgentOrchestrator"),
    "BaseNeuralMeshAgent": (".base.base_neural_mesh_agent", "BaseNeuralMeshAgent"),
    "NeuralMeshConfig": (".config", "NeuralMeshConfig"),

}

_loaded_modules = {}


def __getattr__(name: str):
    """
    Lazy import handler - imports modules only when accessed.

    This is the core of the v8.0 Hyper-Speed optimization.
    Instead of loading all modules at import time, we defer
    until the exact moment the module is needed.
    """
    if name in _lazy_modules:
        if name not in _loaded_modules:
            module_path, attr_name = _lazy_modules[name]
            import importlib
            module = importlib.import_module(module_path, package=__name__)
            _loaded_modules[name] = getattr(module, attr_name)
        return _loaded_modules[name]

    raise AttributeError(f"module 'neural_mesh' has no attribute '{name}'")


__all__ = list(_lazy_modules)

"""
JARVIS API Clients - Trinity Cross-Repo Integration.
=====================================================

Provides async clients for external service integration:
- ReactorCoreClient: Training pipeline trigger (the "Ignition Key")
- TrinityBaseClient: Base class with circuit breaker, retry, DLQ

Author: JARVIS Trinity v81.0
"""

from backend.clients.reactor_core_client import (
    ReactorCoreClient,
    ReactorCoreConfig,
    TrainingPriority,
    TrainingJob,
    PipelineStage,
    get_reactor_client,
    initialize_reactor_client,
    shutdown_reactor_client,
    check_and_trigger_training,
)

from backend.clients.trinity_base_client import (
    TrinityBaseClient,
    ClientConfig,
    CircuitBreakerConfig,
    CircuitBreaker,
    CircuitState,
    RetryConfig,
    RetryPolicy,
    DeadLetterQueue,
    DLQEntry,
    RequestDeduplicator,
)

__all__ = [
    # Reactor-Core Client
    "ReactorCoreClient",
    "ReactorCoreConfig",
    "TrainingPriority",
    "TrainingJob",
    "PipelineStage",
    "get_reactor_client",
    "initialize_reactor_client",
    "shutdown_reactor_client",
    "check_and_trigger_training",
    # Base Client Components
    "TrinityBaseClient",
    "ClientConfig",
    "CircuitBreakerConfig",
    "CircuitBreaker",
    "CircuitState",
    "RetryConfig",
    "RetryPolicy",
    "DeadLetterQueue",
    "DLQEntry",
    "RequestDeduplicator",
]

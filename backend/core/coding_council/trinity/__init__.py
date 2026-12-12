"""
Heartbeat validation shared across the Trinity repositories.

The Coding Council's own transports, message queue and repository sync lived
here beside it; they served its engine and went with it. The heartbeat
validator is used by the startup orchestrator and stays.
"""
from .heartbeat_validator import (
    HeartbeatValidator,
    HeartbeatStatus,
    ComponentHealth,
    acquire_shared_heartbeat_validator,
    release_shared_heartbeat_validator,
    get_shared_heartbeat_validator_refcount,
)

__all__ = [
    "HeartbeatValidator",
    "HeartbeatStatus",
    "ComponentHealth",
    "acquire_shared_heartbeat_validator",
    "release_shared_heartbeat_validator",
    "get_shared_heartbeat_validator_refcount",
]

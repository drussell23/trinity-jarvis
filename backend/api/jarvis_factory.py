"""
Factory for creating JARVIS instances with proper dependency injection
"""
import logging
from typing import Optional, Any

logger = logging.getLogger(__name__)

# Global reference to app state
_app_state: Optional[Any] = None

def set_app_state(app_state: Any):
    """Set the app state for dependency injection"""
    global _app_state
    _app_state = app_state
    logger.info("App state set for JARVIS factory")

def get_app_state():
    """Get the app state for accessing shared resources"""
    return _app_state

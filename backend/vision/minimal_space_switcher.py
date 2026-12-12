#!/usr/bin/env python3
"""
Minimal Disruption Space Switching for JARVIS
Provides controlled, user-permitted space switching with minimal visual disruption
"""

import asyncio
import subprocess
import time
import logging
from typing import Optional, Dict, Any, Tuple, Callable, List
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
import os
from pathlib import Path

logger = logging.getLogger(__name__)

class SwitchMethod(Enum):
    """Available space switching methods"""
    CONTROL_ARROW = "control_arrow"      # Control+Arrow keys
    CONTROL_NUMBER = "control_number"    # Control+Number
    MISSION_CONTROL = "mission_control"  # Via Mission Control
    SWIPE_GESTURE = "swipe_gesture"      # Trackpad gesture (if available)
    NAVIGATOR = "navigator"              # yabai_space_detector's navigator: SIP-safe, each step confirmed

@dataclass
class SwitchRequest:
    """Request to switch spaces"""
    target_space: int
    reason: str
    requester: str
    priority: int = 5  # 1-10, higher is more important
    max_wait_time: float = 5.0
    require_permission: bool = True
    callback: Optional[Callable] = None

@dataclass 
class SwitchResult:
    """Result of space switch attempt"""
    success: bool
    method_used: Optional[SwitchMethod]
    duration: float
    permission_granted: bool
    error: Optional[str] = None
    screenshot_captured: bool = False

class SpaceSwitchPermission:
    """Manages user permissions for space switching"""
    
    def __init__(self):
        self.permission_cache = {}  # reason -> (granted, timestamp)
        self.cache_duration = timedelta(minutes=5)
        self.always_allow_reasons = {
            'user_explicit',
            'emergency',
            'scheduled_task'
        }
        self.always_deny_reasons = {
            'background_scan',
            'low_priority'
        }
        
    async def request_permission(self, request: SwitchRequest) -> bool:
        """Request permission to switch spaces"""
        
        # Check cache first
        if request.reason in self.permission_cache:
            granted, timestamp = self.permission_cache[request.reason]
            if datetime.now() - timestamp < self.cache_duration:
                return granted
                
        # Check always allow/deny lists
        if request.reason in self.always_allow_reasons:
            return True
        if request.reason in self.always_deny_reasons:
            return False
            
        # High priority requests get different handling
        if request.priority >= 8:
            return await self._request_urgent_permission(request)
        else:
            return await self._request_normal_permission(request)
            
    async def _request_urgent_permission(self, request: SwitchRequest) -> bool:
        """Handle urgent permission requests"""
        # For urgent requests, use system notification
        script = f'''
        display dialog "JARVIS needs to briefly switch to Desktop {request.target_space} to {request.reason}. This is marked as urgent." ¬
            buttons {{"Deny", "Allow"}} default button "Allow" ¬
            with title "JARVIS Space Switch Request" ¬
            giving up after {int(request.max_wait_time)}
        '''
        
        try:
            result = subprocess.run(
                ['osascript', '-e', script],
                capture_output=True,
                text=True,
                timeout=request.max_wait_time + 1
            )
            
            granted = 'Allow' in result.stdout or 'gave up' in result.stdout
            self.permission_cache[request.reason] = (granted, datetime.now())
            return granted
            
        except Exception as e:
            logger.error(f"Failed to request permission: {e}")
            return False
            
    async def _request_normal_permission(self, request: SwitchRequest) -> bool:
        """Handle normal permission requests"""
        # For normal requests, could use less intrusive notification
        # For now, simplified version
        logger.info(f"Permission request for space switch: {request.reason}")
        
        # In production, this would integrate with your UI
        # For now, check environment variable for testing
        if os.getenv('JARVIS_AUTO_APPROVE_SPACE_SWITCH', 'false').lower() == 'true':
            return True
            
        return False

class MinimalSpaceSwitcher:
    """Switches Spaces -- with permission -- through ONE navigator
    (``yabai_space_detector._switch_to_space_sip_compliant_async``: SIP-safe,
    every step confirmed by the Space in view changing). The Space in view is
    READ each time, never tracked: this class used to start at "Space 1",
    press Ctrl+Number (switched off on most Macs: the keystroke "succeeded"
    and nothing moved) or click Mission Control at a guessed point, sleep, and
    report success -- so a capture of the Space in view was labelled as the
    one asked for."""

    def __init__(self, navigator: Any = None):
        self.permission_manager = SpaceSwitchPermission()
        self.switching = False
        self.switch_history = []
        self._navigator = navigator

    def _nav(self) -> Any:
        if self._navigator is None:
            try:
                from .yabai_space_detector import get_yabai_detector
            except ImportError:
                from yabai_space_detector import get_yabai_detector
            self._navigator = get_yabai_detector()
        return self._navigator

    async def current_space(self) -> Optional[int]:
        """The Space in view on the focused display, or None (unknown)."""
        return await self._nav()._get_active_space_index_async()

    async def switch_to_space(self, request: SwitchRequest) -> SwitchResult:
        """Go to *request.target_space* and confirm arriving."""
        start_time = time.time()
        if await self.current_space() == request.target_space:
            return SwitchResult(success=True, method_used=None, duration=0, permission_granted=True,
                                error="Already on target space")
        if self.switching:
            return SwitchResult(success=False, method_used=None, duration=0, permission_granted=False,
                                error="Another switch in progress")
        permission_granted = True
        if request.require_permission:
            permission_granted = await self.permission_manager.request_permission(request)
            if not permission_granted:
                return SwitchResult(success=False, method_used=None, duration=time.time() - start_time,
                                    permission_granted=False, error="Permission denied")
        try:
            self.switching = True
            arrived, how = await self._nav()._switch_to_space_sip_compliant_async(request.target_space)
            if arrived:
                self.switch_history.append({"to": request.target_space, "timestamp": datetime.now(),
                                            "reason": request.reason, "how": how})
                if request.callback:
                    await request.callback()
            return SwitchResult(success=arrived, method_used=SwitchMethod.NAVIGATOR if arrived else None,
                                duration=time.time() - start_time, permission_granted=permission_granted,
                                error=None if arrived else how)
        except Exception as e:
            logger.error(f"Error during space switch: {e}")
            return SwitchResult(success=False, method_used=None, duration=time.time() - start_time,
                                permission_granted=permission_granted, error=str(e))
        finally:
            self.switching = False

    async def quick_capture_and_return(self, target_space: int, capture_callback: Callable) -> Optional[Any]:
        """Go to *target_space*, capture (only once there), come back. None
        when it could not get there -- or could not tell where "back" is."""
        original_space = await self.current_space()
        if original_space is None:
            logger.warning("[SPACE_SWITCH] The Space in view is unknown: not leaving it")
            return None
        switch_result = await self.switch_to_space(SwitchRequest(
            target_space=target_space, reason="quick_capture", requester="vision_system", priority=7,
            require_permission=True, max_wait_time=3.0))
        if not switch_result.success:
            logger.info(f"[SPACE_SWITCH] Not captured: Space {target_space} not reached ({switch_result.error})")
            return None
        try:
            return await capture_callback()
        except Exception as e:
            logger.error(f"Error during quick capture: {e}")
            return None
        finally:
            back = await self.switch_to_space(SwitchRequest(
                target_space=original_space, reason="return_from_capture", requester="vision_system",
                priority=9, require_permission=False))
            if not back.success:
                logger.warning(f"[SPACE_SWITCH] Could not return to Space {original_space}: {back.error}")


# Integration helper for vision system
class SpaceCaptureIntegration:
    """Integrates space switching with screenshot capture"""
    
    def __init__(self, switcher: MinimalSpaceSwitcher, capture_func: Callable):
        self.switcher = switcher
        self.capture_func = capture_func
        
    async def capture_space(self, 
                          space_id: int, 
                          reason: str,
                          cache_callback: Optional[Callable] = None) -> Optional[Any]:
        """Capture screenshot from specific space"""
        
        async def capture_and_cache():
            # Capture screenshot
            screenshot = await self.capture_func()
            
            # Cache if callback provided
            if cache_callback and screenshot:
                await cache_callback(space_id, screenshot)
                
            return screenshot
            
        # Use quick capture method
        return await self.switcher.quick_capture_and_return(
            space_id,
            capture_and_cache
        )
        
    async def update_all_spaces(self, 
                              space_ids: List[int],
                              priority: int = 3) -> Dict[int, Any]:
        """Update screenshots for multiple spaces"""
        
        results = {}
        
        for space_id in space_ids:
            # Lower priority for bulk updates
            request = SwitchRequest(
                target_space=space_id,
                reason="bulk_space_update",
                requester="cache_system",
                priority=priority,
                require_permission=True
            )
            
            result = await self.capture_space(
                space_id,
                f"update_space_{space_id}"
            )
            
            if result:
                results[space_id] = result
                
        return results
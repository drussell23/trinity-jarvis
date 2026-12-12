#!/usr/bin/env python3
"""
Dynamic App Controller for JARVIS
Dynamically discovers and controls all macOS applications without hardcoding
"""

import os
import logging
import asyncio
from typing import Dict, List, Optional, Tuple, Any
import re
from pathlib import Path
import plistlib
from difflib import get_close_matches

logger = logging.getLogger(__name__)

class DynamicAppController:
    """Dynamically detects and controls applications using system APIs"""
    
    # Singleton instance for fast reuse
    _instance = None
    _initialized = False
    
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance
    
    def __init__(self):
        # Only initialize once (singleton pattern)
        if DynamicAppController._initialized:
            return
        DynamicAppController._initialized = True
        
        self.detected_apps_cache = {}
        self.installed_apps_cache = {}
        self.app_bundle_ids = {}
        self.last_vision_scan = None
        self.last_scan_time = None
        # The installed apps are scanned OFF the event loop, once
        # (:meth:`ensure_scanned`) -- never in the constructor: it read every
        # .app's Info.plist on the loop of whoever built it first, the command
        # processor at boot (0.63 s wedged, 2026-11-25 13:17).
        self._scanned = False
        self._scan_task: Optional["asyncio.Task[None]"] = None

    async def ensure_scanned(self) -> None:
        """The installed apps, scanned once on a worker thread (one scan in
        flight for every asker). NEVER raises."""
        if self._scanned:
            return
        if self._scan_task is None or self._scan_task.done():
            self._scan_task = asyncio.get_running_loop().create_task(self._scan_off_loop())
        await asyncio.shield(self._scan_task)

    async def _scan_off_loop(self) -> None:
        from backend.core.async_offload import call_off_loop
        try:
            await call_off_loop(self._scan_installed_applications_fast)
            self._scanned = True
        except Exception as exc:  # noqa: BLE001 -- the next ask scans again
            logger.debug("installed apps not scanned: %s", exc)

    def _ensure_scanned_sync(self) -> None:
        """For a synchronous lookup: on the event loop's thread, start the
        scan and answer from what is known (never wait); on any other thread,
        scan in place."""
        if self._scanned:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._scan_installed_applications_fast()
            self._scanned = True
            return
        if self._scan_task is None or self._scan_task.done():
            self._scan_task = loop.create_task(self._scan_off_loop())
    
    def _scan_installed_applications_fast(self):
        """Fast scan - directories only, no system_profiler (which takes 5-10s)"""
        logger.info("Fast scanning for installed applications...")
        self.installed_apps_cache = {}
        self.app_bundle_ids = {}
        
        # Directories to scan for applications
        app_directories = [
            "/Applications",
            "/System/Applications",
            "/System/Applications/Utilities",
            os.path.expanduser("~/Applications"),
            "/Applications/Utilities",
        ]
        
        for directory in app_directories:
            if os.path.exists(directory):
                self._scan_directory(directory)
        
        # Skip system_profiler - it takes 5-10 seconds and is rarely needed
        # The directory scan covers 99% of use cases
        
        logger.info(f"Fast scan found {len(self.installed_apps_cache)} applications")
    
    def _scan_directory(self, directory: str):
        """Scan a directory for .app bundles"""
        try:
            for item in os.listdir(directory):
                if item.endswith('.app'):
                    app_path = os.path.join(directory, item)
                    app_name = item[:-4]  # Remove .app extension
                    
                    # Get bundle info if available
                    info_plist = os.path.join(app_path, "Contents", "Info.plist")
                    if os.path.exists(info_plist):
                        try:
                            with open(info_plist, 'rb') as f:
                                plist = plistlib.load(f)
                                bundle_id = plist.get('CFBundleIdentifier', '')
                                display_name = plist.get('CFBundleDisplayName', app_name)
                                
                                self.app_bundle_ids[app_name.lower()] = bundle_id
                                # Store with various name formats
                                self.installed_apps_cache[display_name.lower()] = {
                                    'name': display_name,
                                    'path': app_path,
                                    'bundle_id': bundle_id,
                                    'actual_name': app_name
                                }
                        except Exception as e:
                            logger.debug(f"Could not read plist for {app_name}: {e}")
                    
                    # Store basic info
                    self.installed_apps_cache[app_name.lower()] = {
                        'name': app_name,
                        'path': app_path,
                        'bundle_id': '',
                        'actual_name': app_name
                    }
                    
                    # Also store without spaces
                    name_no_space = app_name.replace(" ", "").lower()
                    self.installed_apps_cache[name_no_space] = self.installed_apps_cache[app_name.lower()]
                    
        except Exception as e:
            logger.error(f"Error scanning directory {directory}: {e}")
    
    def find_app_by_name(self, search_name: str) -> Optional[Dict[str, str]]:
        """Find app using intelligent matching"""
        self._ensure_scanned_sync()
        search_lower = search_name.lower().strip()
        
        # Direct match in installed apps
        if search_lower in self.installed_apps_cache:
            return self.installed_apps_cache[search_lower]
        
        # Try without spaces
        search_no_space = search_lower.replace(" ", "")
        if search_no_space in self.installed_apps_cache:
            return self.installed_apps_cache[search_no_space]
        
        # Handle special cases and common variations first
        variations = self._generate_name_variations(search_name)
        for variation in variations:
            if variation.lower() in self.installed_apps_cache:
                return self.installed_apps_cache[variation.lower()]
        
        # Try exact word boundary matching to avoid "spotify" matching "spotlight"
        for app_key, app_info in self.installed_apps_cache.items():
            # Check if search term is a complete word in the app name
            app_words = app_key.split()
            search_words = search_lower.split()
            
            # Check if all search words are in app words
            if all(word in app_words for word in search_words):
                return app_info
            
            # Check if search is exact match for start of app name
            if app_key.startswith(search_lower + " ") or app_key == search_lower:
                return app_info
        
        # Try fuzzy matching
        all_names = list(self.installed_apps_cache.keys())
        matches = get_close_matches(search_lower, all_names, n=3, cutoff=0.7)
        
        if matches:
            # Prefer matches that start with the search term
            for match in matches:
                if match.startswith(search_lower):
                    return self.installed_apps_cache[match]
            return self.installed_apps_cache[matches[0]]
        
        # Try partial matching as last resort
        for app_key, app_info in self.installed_apps_cache.items():
            if search_lower in app_key or search_no_space in app_key:
                return app_info
        
        return None
    
    def find_app_by_fuzzy_name(self, search_name: str) -> Optional[Dict[str, str]]:
        """Legacy method - redirects to find_app_by_name"""
        return self.find_app_by_name(search_name)
    
    def _generate_name_variations(self, name: str) -> List[str]:
        """Generate common name variations"""
        variations = [name]
        
        # Handle common patterns
        if name.lower() == "code":
            variations.extend(["Visual Studio Code", "VSCode"])
        elif name.lower() in ["discord", "discord app"]:
            variations.append("Discord")
        elif name.lower() == "whatsapp":
            variations.extend(["WhatsApp", "WhatsApp Desktop"])
        elif name.lower() == "chrome":
            variations.append("Google Chrome")
        elif name.lower() == "zoom":
            variations.extend(["zoom.us", "Zoom"])
        elif name.lower() == "spotify":
            variations.append("Spotify")
        
        # Add variations with/without spaces
        if " " in name:
            variations.append(name.replace(" ", ""))
        else:
            # Try to add spaces at capital letters
            spaced = re.sub(r'([a-z])([A-Z])', r'\1 \2', name)
            variations.append(spaced)
        
        return variations
    
    async def close_app_intelligently(self, search_name: str) -> Tuple[bool, str]:
        """Close the app *search_name* names -- quit it: the one quit
        (core.desktop_close.quit_target), asked to quit as its own Quit menu
        would, verified, never forced; JARVIS's own processes and the
        operating system's are left alone."""
        from backend.core.desktop_close import quit_target

        outcome = await quit_target(search_name)
        return outcome.ok, outcome.describe()
    
    async def open_app_intelligently(self, search_name: str) -> Tuple[bool, str]:
        """Open the app *search_name* names: the one opener (core.desktop_open),
        as its close is the one close. This ran an ``osascript`` and an
        ``open`` as blocking processes on the event loop, and on a miss a
        rescan through a method that does not exist."""
        from backend.core.desktop_open import open_app

        outcome = await open_app(search_name)
        return outcome.ok, outcome.describe()
    
    def update_from_vision(self, vision_data: Dict[str, Any]):
        """Update detected apps from vision system"""
        if "applications" in vision_data:
            self.detected_apps_cache = {
                app: True for app in vision_data["applications"]
            }
            self.last_vision_scan = vision_data.get("timestamp")
    
    def get_app_suggestions(self, partial_name: str) -> List[str]:
        """Get app name suggestions for partial matches"""
        self._ensure_scanned_sync()
        partial_lower = partial_name.lower()
        suggestions = []
        
        # Get all app names that contain the partial string
        for key, app_info in self.installed_apps_cache.items():
            if partial_lower in key or partial_lower in app_info['name'].lower():
                if app_info['name'] not in suggestions:
                    suggestions.append(app_info['name'])
        
        # Sort by similarity
        return sorted(suggestions, key=lambda x: len(x))[:5]
    
# Singleton instance
_dynamic_controller = None

def get_dynamic_app_controller() -> DynamicAppController:
    """Get or create the dynamic app controller instance"""
    global _dynamic_controller
    if _dynamic_controller is None:
        _dynamic_controller = DynamicAppController()
    return _dynamic_controller
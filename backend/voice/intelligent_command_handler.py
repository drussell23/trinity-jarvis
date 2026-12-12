#!/usr/bin/env python3
"""
Intelligent Command Handler for JARVIS
Uses Swift classifier for intelligent command routing without hardcoding
"""

import os
import asyncio
import logging
import re
import sys
from typing import Dict, Any, Optional, Tuple, List
from datetime import datetime, timedelta
from collections import deque, Counter
from enum import Enum

# =====================================================================
# ROOT CAUSE FIX: Robust Import Path Setup
# =====================================================================
# Ensure backend directory is in Python path for absolute imports
# This fixes "attempted relative import with no known parent package"
# =====================================================================
_current_dir = os.path.dirname(os.path.abspath(__file__))
_backend_dir = os.path.dirname(_current_dir)  # backend/
_project_root = os.path.dirname(_backend_dir)  # project root

# Add paths if not already present
for _path in [_backend_dir, _project_root]:
    if _path not in sys.path:
        sys.path.insert(0, _path)

logger = logging.getLogger(__name__)

# Import Swift bridge with fallback
try:
    from backend.swift_bridge.python_bridge import IntelligentCommandRouter
    SWIFT_ROUTER_AVAILABLE = True
except ImportError as e:
    logger.warning(f"Swift IntelligentCommandRouter not available: {e}")
    SWIFT_ROUTER_AVAILABLE = False
    IntelligentCommandRouter = None

# Import existing components with robust fallbacks
ClaudeCommandInterpreter = None
CommandCategory = None
try:
    from system_control import ClaudeCommandInterpreter, CommandCategory
except ImportError:
    try:
        from backend.system_control import ClaudeCommandInterpreter, CommandCategory
    except ImportError as e:
        logger.warning(f"ClaudeCommandInterpreter not available: {e}")

ClaudeVisionChatbot = None
try:
    from chatbots.claude_vision_chatbot import ClaudeVisionChatbot
except ImportError:
    try:
        from backend.chatbots.claude_vision_chatbot import ClaudeVisionChatbot
    except ImportError as e:
        logger.warning(f"ClaudeVisionChatbot not available: {e}")

# v32.6: Import GhostPersistenceManager for "bring back windows" command
GhostPersistenceManager = None
GHOST_PERSISTENCE_AVAILABLE = False
try:
    from vision.ghost_persistence_manager import (
        GhostPersistenceManager,
        get_persistence_manager,
    )
    GHOST_PERSISTENCE_AVAILABLE = True
except ImportError:
    try:
        from backend.vision.ghost_persistence_manager import (
            GhostPersistenceManager,
            get_persistence_manager,
        )
        GHOST_PERSISTENCE_AVAILABLE = True
    except ImportError as e:
        logger.warning(f"GhostPersistenceManager not available: {e}")

# v66.0: Import rapidfuzz for intelligent app name matching
# Allows "Chrome" to match "Google Chrome", "Terminal" to match "Terminal.app", etc.
RAPIDFUZZ_AVAILABLE = False
try:
    from rapidfuzz import fuzz as rapidfuzz_fuzz
    from rapidfuzz import process as rapidfuzz_process
    RAPIDFUZZ_AVAILABLE = True
except ImportError as e:
    logger.warning(f"Rapidfuzz not available for fuzzy matching: {e}")
    rapidfuzz_fuzz = None
    rapidfuzz_process = None

# v67.0: Import AppLibrary for dynamic macOS Spotlight integration (CEREBRO PROTOCOL)
# Replaces hardcoded alias lists with live system queries via mdfind
APP_LIBRARY_AVAILABLE = False
AppLibrary = None
get_app_library = None
try:
    from system.app_library import AppLibrary, get_app_library
    APP_LIBRARY_AVAILABLE = True
except ImportError:
    try:
        from backend.system.app_library import AppLibrary, get_app_library
        APP_LIBRARY_AVAILABLE = True
    except ImportError as e:
        logger.warning(f"AppLibrary (v67.0 Cerebro) not available: {e}")

# v69.0: Import CryostasisManager for process freezing/thawing
# Required for thaw-before-operations integration
CRYOSTASIS_AVAILABLE = False
get_cryostasis_manager = None
try:
    from system.cryostasis_manager import get_cryostasis_manager
    CRYOSTASIS_AVAILABLE = True
except ImportError:
    try:
        from backend.system.cryostasis_manager import get_cryostasis_manager
        CRYOSTASIS_AVAILABLE = True
    except ImportError as e:
        logger.debug(f"CryostasisManager (v69.0) not available: {e}")

# PROJECT TRINITY: Import ReactorCoreBridge for cross-repo communication
# Enables J-Prime (Mind) -> Reactor Core (Nerves) -> JARVIS (Body) command flow
TRINITY_AVAILABLE = False
get_reactor_bridge = None
TrinityIntent = None
TrinitySource = None
try:
    from system.reactor_bridge import get_reactor_bridge, TrinityIntent, TrinitySource
    TRINITY_AVAILABLE = True
except ImportError:
    try:
        from backend.system.reactor_bridge import get_reactor_bridge, TrinityIntent, TrinitySource
        TRINITY_AVAILABLE = True
    except ImportError as e:
        logger.debug(f"ReactorCoreBridge (Project Trinity) not available: {e}")

# v77.2: Import Coding Council integration for code evolution commands
CODING_COUNCIL_AVAILABLE = False
get_voice_evolution_handler = None
CommandClassifier = None
try:
    from core.coding_council.integration import (
        get_voice_evolution_handler,
        CommandClassifier,
    )
    CODING_COUNCIL_AVAILABLE = True
except ImportError:
    try:
        from backend.core.coding_council.integration import (
            get_voice_evolution_handler,
            CommandClassifier,
        )
        CODING_COUNCIL_AVAILABLE = True
    except ImportError as e:
        logger.debug(f"Coding Council integration not available: {e}")

class ResponseStyle(Enum):
    """
    Response style variations based on time of day and context.
    Enables natural, time-aware communication that adapts to user's environment.
    """
    SUBDUED = "subdued"           # Late night/early morning (quiet, minimal)
    ENERGETIC = "energetic"       # Morning (enthusiastic, upbeat)
    PROFESSIONAL = "professional" # Work hours (efficient, focused)
    RELAXED = "relaxed"           # Evening (calm, conversational)
    ENCOURAGING = "encouraging"   # Error recovery (supportive, helpful)

#: Is this actually asking about the weather? THE classifier (whole words;
#: an ambiguous word needs a question around it) lives with the weather
#: service -- every route asks the same one.
from backend.core.weather import is_weather_query as _is_weather_query  # noqa: E402


class IntelligentCommandHandler:
    """
    Handles commands using Swift-based intelligent classification
    No hardcoding - learns and adapts dynamically

    ROOT CAUSE FIX v6.0.0:
    - Lazy initialization for all heavy components
    - Non-blocking constructor (instant return)
    - Components initialized on first use with timeout protection
    """

    def __init__(self, user_name: str = "Sir", vision_analyzer: Optional[Any] = None):
        self.user_name = user_name
        self._vision_analyzer = vision_analyzer

        # ===========================================================
        # FAST CONSTRUCTOR - No heavy initialization here
        # ===========================================================
        # All potentially slow components use lazy loading with:
        # - First-use initialization
        # - Timeout protection
        # - Graceful fallbacks
        # ===========================================================

        # Swift router - fast init, can stay synchronous
        self.router = None
        if SWIFT_ROUTER_AVAILABLE and IntelligentCommandRouter is not None:
            try:
                self.router = IntelligentCommandRouter()
                logger.info("Swift IntelligentCommandRouter initialized successfully")
            except Exception as e:
                logger.warning(f"Failed to initialize Swift router: {e}")

        # Store API key but defer handler creation
        self.api_key = os.getenv("ANTHROPIC_API_KEY")

        # ===========================================================
        # LAZY-LOADED COMPONENTS - Initialized on first use
        # ===========================================================
        self._command_interpreter = None
        self._command_interpreter_initialized = False

        self._claude_chatbot = None
        self._claude_chatbot_initialized = False

        # Enabled with an API key, or where a command needs none: watching an
        # app on JARVIS's own display (ghost_watch), which runs on macOS -- the
        # platform the retired visual monitor agent's binding declared, so this
        # is true exactly where it was.
        self.enabled = bool(self.api_key) or sys.platform.startswith("darwin")

        if not self.enabled:
            logger.warning("Intelligent command handling limited - no API key or handlers unavailable")


        # Track command history for learning
        self.command_history = []
        self.max_history = 100

        # ===================================================================
        # Phase 2: Real-Time Interaction Intelligence (v7.0)
        # ===================================================================

        # Conversation history for context-aware responses
        self.conversation_history = deque(maxlen=20)  # Last 20 interactions
        self.conversation_stats = {
            'total_interactions': 0,
            'topics_discussed': set(),           # Track discussed topics
            'last_interaction_time': None,       # Detect long gaps
            'interaction_frequency': 0.0,        # Interactions per hour
            'repeated_questions_count': 0,       # Track repetitions
        }

        # Interaction pattern learning
        self.interaction_patterns = {
            'frequent_commands': Counter(),      # Command frequency tracking
            'preferred_apps': set(),             # Apps user opens often
            'typical_workflows': [],             # Sequential command patterns
            'error_recovery_patterns': [],       # How user recovers from errors
            'command_milestones': {},            # Track command usage milestones
        }

        # Interaction milestones (for encouraging messages)
        self.interaction_milestones = [10, 25, 50, 100, 250, 500, 1000]
        self.last_interaction_milestone = 0

        # Response style tracking
        self.last_response_style = None
        self.style_switch_count = 0

    @property
    def command_interpreter(self):
        """Lazy-loaded command interpreter with timeout protection"""
        if not self._command_interpreter_initialized:
            self._command_interpreter_initialized = True
            if self.api_key and ClaudeCommandInterpreter is not None:
                try:
                    self._command_interpreter = ClaudeCommandInterpreter(self.api_key)
                    logger.info("ClaudeCommandInterpreter initialized (lazy)")
                except Exception as e:
                    logger.warning(f"Failed to initialize ClaudeCommandInterpreter: {e}")
        return self._command_interpreter

    @property
    def claude_chatbot(self):
        """Lazy-loaded Claude chatbot with timeout protection"""
        if not self._claude_chatbot_initialized:
            self._claude_chatbot_initialized = True
            if self.api_key and ClaudeVisionChatbot is not None:
                try:
                    self._claude_chatbot = ClaudeVisionChatbot(
                        self.api_key, vision_analyzer=self._vision_analyzer
                    )
                    logger.info("ClaudeVisionChatbot initialized (lazy)")
                except Exception as e:
                    logger.warning(f"Failed to initialize ClaudeVisionChatbot: {e}")
        return self._claude_chatbot

    def _parse_watch_command(self, text: str) -> Optional[Dict[str, Any]]:
        """
        Parse voice commands for God Mode surveillance using intelligent pattern detection.

        ROOT CAUSE FIX v9.0.0 - Intelligent Pattern Detection:
        - Multi-tier semantic pattern matching
        - Dynamic app name resolution with fuzzy matching
        - Learned pattern adaptation from successful commands
        - Confidence scoring for parse quality
        - No hardcoded app lists - discovers apps dynamically

        Patterns detected (semantic categories):
        1. Direct surveillance: "watch [app] for [trigger]"
        2. Multi-space surveillance: "watch all [app] windows for [trigger]"
        3. Notification requests: "notify me when [app] shows [trigger]"
        4. Inverse syntax: "watch for [trigger] in [app]"
        5. Keep-an-eye patterns: "keep an eye on [app] for [trigger]"
        6. Conditional surveillance: "when [app] shows [trigger], let me know"

        Returns:
            Dict with:
                - app_name: Application to watch (e.g., "Terminal", "Chrome")
                - trigger_text: Text to detect (e.g., "Build Complete")
                - all_spaces: True if should watch across all spaces (God Mode)
                - max_duration: Optional timeout in seconds
                - confidence: Parse confidence score (0.0-1.0)
            Or None if not a surveillance command
        """
        text_lower = text.lower().strip()
        original_text = text.strip()

        # =====================================================================
        # TIER 1: SURVEILLANCE INTENT DETECTION
        # =====================================================================
        # Semantic categories of surveillance verbs and phrases

        # Primary surveillance verbs (high confidence)
        primary_surveillance = [
            r'\bwatch\b', r'\bmonitor\b', r'\bsurveillance\b'
        ]

        # Secondary surveillance verbs (medium confidence)
        secondary_surveillance = [
            r'\btrack\b', r'\bobserve\b', r'\bscan\b',
            r'\bkeep\s+(?:an?\s+)?eye\s+on\b', r'\bkeep\s+watching\b',
            r'\bstay\s+alert\s+(?:for|to)\b'
        ]

        # Notification-style patterns (high confidence - implies surveillance)
        notification_patterns = [
            r'\bnotify\s+me\s+when\b', r'\balert\s+me\s+when\b',
            r'\btell\s+me\s+when\b', r'\blet\s+me\s+know\s+when\b',
            r'\bwarn\s+me\s+when\b', r'\bping\s+me\s+when\b',
            r'\bheads?\s+up\s+when\b', r'\bgive\s+me\s+a\s+heads?\s+up\s+when\b'
        ]

        # Conditional patterns (inverted syntax)
        conditional_patterns = [
            r'\bwhen\s+.+?\s+(?:shows?|says?|displays?|appears?).+?(?:notify|alert|tell|let)\s+me\b',
            r'\bif\s+.+?\s+(?:shows?|says?|displays?).+?(?:notify|alert|tell)\s+me\b'
        ]

        # Check for surveillance intent
        has_primary = any(re.search(p, text_lower) for p in primary_surveillance)
        has_secondary = any(re.search(p, text_lower) for p in secondary_surveillance)
        has_notification = any(re.search(p, text_lower) for p in notification_patterns)
        has_conditional = any(re.search(p, text_lower) for p in conditional_patterns)

        # Calculate base confidence
        if has_primary:
            base_confidence = 0.9
        elif has_notification:
            base_confidence = 0.88
        elif has_conditional:
            base_confidence = 0.85
        elif has_secondary:
            base_confidence = 0.75
        else:
            # No surveillance intent detected
            return None

        # =====================================================================
        # TIER 2: GOD MODE (MULTI-SPACE) DETECTION
        # =====================================================================
        # Semantic patterns indicating cross-space surveillance

        god_mode_patterns = [
            # Quantity-based: all/every/each + plural
            r'\b(?:all|every|each)\s+(?:\w+\s+)?(?:windows?|tabs?|instances?|spaces?)\b',
            # Explicit cross-space
            r'\bacross\s+(?:all\s+)?spaces?\b', r'\bevery\s+space\b',
            r'\ball\s+spaces?\b', r'\bon\s+all\s+(?:my\s+)?spaces?\b',
            # Universal quantifiers
            r'\beverywhere\b', r'\banywhereeverything\b',
            # Implicit multi-space (all instances of app)
            r'\ball\s+(?:the\s+)?(?:open\s+)?(\w+)\s+(?:windows?|tabs?)\b',
            r'\bevery\s+(?:open\s+)?(\w+)\s+(?:window|tab|instance)\b'
        ]

        all_spaces = any(re.search(p, text_lower) for p in god_mode_patterns)

        # Boost confidence for God Mode detection
        if all_spaces:
            base_confidence = min(0.95, base_confidence + 0.08)

        # =====================================================================
        # TIER 3: INTELLIGENT APP & TRIGGER EXTRACTION
        # =====================================================================
        # Multi-pattern extraction with fallback strategies

        app_name = None
        trigger_text = None
        extraction_method = None

        # Pattern Set A: Direct surveillance "watch/monitor [app] for/when [trigger]"
        pattern_direct = re.compile(
            r'(?:watch|monitor|track|observe|scan)\s+'
            r'(?:all\s+)?(?:the\s+)?(?:open\s+)?'
            r'(\w+(?:\s+\w+)?)\s*'
            r'(?:windows?|tabs?|instances?)?\s*'
            r'(?:across\s+all\s+spaces?\s*)?'
            r'(?:on\s+all\s+spaces?\s*)?'
            r'(?:for|when|until)\s+(.+)',
            re.IGNORECASE
        )

        match = pattern_direct.search(original_text)
        if match:
            app_name = match.group(1).strip()
            trigger_text = match.group(2).strip()
            extraction_method = 'direct'

        # Pattern Set B: Notification style "notify me when [app] shows [trigger]"
        if not app_name:
            pattern_notify = re.compile(
                r'(?:notify|alert|tell|warn|ping)\s+me\s+'
                r'(?:when|if)\s+(?:the\s+)?'
                r'(\w+(?:\s+\w+)?)\s+'
                r'(?:says?|shows?|displays?|has|contains?|reads?)\s+(.+)',
                re.IGNORECASE
            )
            match = pattern_notify.search(original_text)
            if match:
                app_name = match.group(1).strip()
                trigger_text = match.group(2).strip()
                extraction_method = 'notification'

        # Pattern Set C: Let me know style "let me know when [app] [verb] [trigger]"
        if not app_name:
            pattern_letmeknow = re.compile(
                r'let\s+me\s+know\s+(?:when|if)\s+(?:the\s+)?'
                r'(\w+(?:\s+\w+)?)\s+'
                r'(?:says?|shows?|displays?|has|contains?|reads?)\s+(.+)',
                re.IGNORECASE
            )
            match = pattern_letmeknow.search(original_text)
            if match:
                app_name = match.group(1).strip()
                trigger_text = match.group(2).strip()
                extraction_method = 'letmeknow'

        # Pattern Set D: Inverse syntax "watch for [trigger] in [app]"
        if not app_name:
            pattern_inverse = re.compile(
                r'(?:watch|monitor|look)\s+(?:out\s+)?(?:for|when)\s+'
                r'(.+?)\s+(?:in|on|from)\s+(?:the\s+)?'
                r'(\w+(?:\s+\w+)?)',
                re.IGNORECASE
            )
            match = pattern_inverse.search(original_text)
            if match:
                trigger_text = match.group(1).strip()
                app_name = match.group(2).strip()
                extraction_method = 'inverse'

        # Pattern Set E: Keep an eye pattern "keep an eye on [app] for [trigger]"
        if not app_name:
            pattern_keepeye = re.compile(
                r'keep\s+(?:an?\s+)?eye\s+on\s+(?:the\s+)?'
                r'(\w+(?:\s+\w+)?)\s+'
                r'(?:for|and\s+look\s+for|looking\s+for)\s+(.+)',
                re.IGNORECASE
            )
            match = pattern_keepeye.search(original_text)
            if match:
                app_name = match.group(1).strip()
                trigger_text = match.group(2).strip()
                extraction_method = 'keepeye'

        # Pattern Set F: Conditional/inverted "when [app] shows [trigger], tell me"
        if not app_name:
            pattern_conditional = re.compile(
                r'when\s+(?:the\s+)?(\w+(?:\s+\w+)?)\s+'
                r'(?:says?|shows?|displays?|has)\s+(.+?)'
                r'(?:,\s*)?(?:notify|alert|tell|let)\s+me',
                re.IGNORECASE
            )
            match = pattern_conditional.search(original_text)
            if match:
                app_name = match.group(1).strip()
                trigger_text = match.group(2).strip()
                extraction_method = 'conditional'

        # Extraction failed - return None
        if not app_name or not trigger_text:
            logger.debug(f"Could not extract app/trigger from: '{text}' (app={app_name}, trigger={trigger_text})")
            return None

        # =====================================================================
        # TIER 4: INTELLIGENT CLEANUP & NORMALIZATION
        # =====================================================================

        # Clean trigger text (remove quotes, duration prefixes, filler words)
        trigger_text = trigger_text.strip('"\'').strip()

        # Remove duration from trigger if it was included
        duration_prefix = re.compile(
            r'^(?:\d+\s+(?:second|minute|hour|min|sec|hr)s?\s+)?'
            r'(?:when\s+it\s+says?\s+)?',
            re.IGNORECASE
        )
        trigger_text = duration_prefix.sub('', trigger_text).strip()

        # Remove trailing punctuation
        trigger_text = re.sub(r'[.,!?]+$', '', trigger_text).strip()

        # Remove filler words (dynamically - not hardcoded list)
        common_fillers = {'please', 'jarvis', 'hey', 'ok', 'okay', 'now'}
        trigger_words = trigger_text.split()
        trigger_words = [w for w in trigger_words if w.lower() not in common_fillers]
        trigger_text = ' '.join(trigger_words)

        # App name normalization
        app_name = app_name.strip()

        # Remove common prefixes from app name
        app_prefixes = {'the', 'my', 'all', 'every', 'open'}
        app_words = app_name.split()
        while app_words and app_words[0].lower() in app_prefixes:
            app_words.pop(0)

        # Remove common suffixes from app name (window, windows, tab, tabs, instance, instances)
        app_suffixes = {'window', 'windows', 'tab', 'tabs', 'instance', 'instances', 'app', 'application'}
        while app_words and app_words[-1].lower() in app_suffixes:
            app_words.pop()

        app_name = ' '.join(app_words) if app_words else app_name

        # Capitalize app name properly (Terminal, Google Chrome, etc.)
        app_name = app_name.title()

        # =====================================================================
        # TIER 5: DURATION EXTRACTION
        # =====================================================================
        max_duration = None

        duration_patterns = [
            # "for X minutes/hours/seconds"
            (r'for\s+(\d+)\s+(second|minute|hour|min|sec|hr)s?', 1, 2),
            # "X minutes/hours" (standalone)
            (r'\b(\d+)\s+(second|minute|hour|min|sec|hr)s?\b', 1, 2),
        ]

        for pattern, amount_group, unit_group in duration_patterns:
            duration_match = re.search(pattern, text_lower, re.IGNORECASE)
            if duration_match:
                try:
                    amount = int(duration_match.group(amount_group))
                    unit = duration_match.group(unit_group).lower()

                    # Convert to seconds
                    if unit.startswith('sec'):
                        max_duration = amount
                    elif unit.startswith('min'):
                        max_duration = amount * 60
                    elif unit.startswith('hour') or unit.startswith('hr'):
                        max_duration = amount * 3600

                    break  # Use first matched duration
                except (ValueError, IndexError):
                    pass

        # =====================================================================
        # RESULT CONSTRUCTION
        # =====================================================================
        result = {
            'app_name': app_name,
            'trigger_text': trigger_text,
            'all_spaces': all_spaces,
            'max_duration': max_duration,
            'original_command': original_text,
            'confidence': base_confidence,
            'extraction_method': extraction_method,
            'is_god_mode': all_spaces
        }

        logger.info(f"📡 God Mode parse result: app='{app_name}', trigger='{trigger_text}', "
                   f"god_mode={all_spaces}, confidence={base_confidence:.2f}, method={extraction_method}")

        return result

    # =========================================================================
    # v66.0: FUZZY APP NAME MATCHING - Intelligent Natural Language Parsing
    # =========================================================================

    # Common app name aliases - maps user input to registered app names
    # This is dynamically extensible, not hardcoded behavior
    _APP_ALIASES: Dict[str, List[str]] = {
        'chrome': ['google chrome', 'chrome.app', 'chrome browser'],
        'safari': ['safari.app', 'safari browser', 'apple safari'],
        'firefox': ['mozilla firefox', 'firefox.app', 'firefox browser'],
        'terminal': ['terminal.app', 'apple terminal', 'macos terminal'],
        'code': ['visual studio code', 'vscode', 'vs code', 'code.app'],
        'slack': ['slack.app', 'slack technologies'],
        'discord': ['discord.app', 'discord client'],
        'figma': ['figma.app', 'figma design'],
        'spotify': ['spotify.app', 'spotify music'],
        'notion': ['notion.app', 'notion so'],
        'zoom': ['zoom.us', 'zoom.app', 'zoom client'],
        'teams': ['microsoft teams', 'teams.app', 'ms teams'],
        'outlook': ['microsoft outlook', 'outlook.app', 'ms outlook'],
        'word': ['microsoft word', 'word.app', 'ms word'],
        'excel': ['microsoft excel', 'excel.app', 'ms excel'],
        'finder': ['finder.app', 'apple finder'],
        'preview': ['preview.app', 'apple preview'],
        'notes': ['notes.app', 'apple notes'],
        'messages': ['messages.app', 'imessage', 'apple messages'],
        'mail': ['mail.app', 'apple mail'],
        'calendar': ['calendar.app', 'apple calendar'],
        'photos': ['photos.app', 'apple photos'],
        'music': ['music.app', 'apple music', 'itunes'],
        'arc': ['arc.app', 'arc browser', 'the browser company'],
        'brave': ['brave.app', 'brave browser'],
        'edge': ['microsoft edge', 'edge.app', 'ms edge'],
        'postman': ['postman.app', 'postman api'],
        'docker': ['docker.app', 'docker desktop'],
        'iterm': ['iterm.app', 'iterm2', 'iterm 2'],
        'warp': ['warp.app', 'warp terminal'],
        'cursor': ['cursor.app', 'cursor ide'],
    }

    def _fuzzy_match_app_name(
        self,
        user_input: str,
        registered_app: str,
        threshold: float = 0.75
    ) -> Tuple[bool, float]:
        """
        v66.0: Intelligent fuzzy matching for app names.

        Handles common variations like:
        - "Chrome" matches "Google Chrome"
        - "Terminal" matches "Terminal.app"
        - "VS Code" matches "Visual Studio Code"
        - Typos like "Chorme" match "Chrome"

        Args:
            user_input: What the user said (e.g., "Chrome")
            registered_app: The actual app name from system (e.g., "Google Chrome")
            threshold: Minimum match ratio (0.0 to 1.0)

        Returns:
            Tuple of (is_match: bool, confidence: float)
        """
        if not user_input or not registered_app:
            return False, 0.0

        # Normalize both strings
        norm_user = user_input.lower().strip()
        norm_reg = registered_app.lower().strip()

        # Remove common suffixes/prefixes for cleaner matching
        for suffix in ['.app', ' app', ' browser', ' client']:
            norm_reg = norm_reg.replace(suffix, '')
            norm_user = norm_user.replace(suffix, '')

        for prefix in ['google ', 'apple ', 'microsoft ', 'mozilla ', 'the ']:
            norm_reg = norm_reg.replace(prefix, '') if norm_reg.startswith(prefix) else norm_reg
            norm_user = norm_user.replace(prefix, '') if norm_user.startswith(prefix) else norm_user

        # =====================================================================
        # FAST PATH: Exact or substring match (no fuzzy needed)
        # =====================================================================
        if norm_user == norm_reg:
            return True, 1.0

        if norm_user in norm_reg or norm_reg in norm_user:
            return True, 0.95

        # =====================================================================
        # ALIAS MATCHING: Check known aliases
        # =====================================================================
        # Check if user_input is an alias for the registered app
        for canonical, aliases in self._APP_ALIASES.items():
            # If user said a canonical name or alias
            user_matches_canonical = (norm_user == canonical or
                                      any(norm_user in alias or alias in norm_user for alias in aliases))

            # If registered app matches canonical or alias
            reg_matches_canonical = (canonical in norm_reg or
                                     norm_reg == canonical or
                                     any(alias in norm_reg for alias in aliases))

            if user_matches_canonical and reg_matches_canonical:
                return True, 0.92

        # =====================================================================
        # FUZZY MATCHING: Use rapidfuzz for typos and variations
        # =====================================================================
        if RAPIDFUZZ_AVAILABLE and rapidfuzz_fuzz:
            # Try multiple fuzzy matching strategies
            ratios = [
                rapidfuzz_fuzz.ratio(norm_user, norm_reg) / 100.0,
                rapidfuzz_fuzz.partial_ratio(norm_user, norm_reg) / 100.0,
                rapidfuzz_fuzz.token_sort_ratio(norm_user, norm_reg) / 100.0,
                rapidfuzz_fuzz.token_set_ratio(norm_user, norm_reg) / 100.0,
            ]

            # Take the best match
            best_ratio = max(ratios)

            if best_ratio >= threshold:
                return True, best_ratio

        # =====================================================================
        # FALLBACK: Simple character overlap for basic matching
        # =====================================================================
        # Count matching characters (for when rapidfuzz is unavailable)
        matching_chars = sum(1 for c in norm_user if c in norm_reg)
        overlap_ratio = matching_chars / max(len(norm_user), 1)

        if overlap_ratio >= threshold:
            return True, overlap_ratio

        return False, 0.0

    def _find_best_app_match(
        self,
        user_input: str,
        available_apps: List[str],
        threshold: float = 0.75
    ) -> Optional[Tuple[str, float]]:
        """
        v66.0: Find the best matching app from a list of available apps.

        Args:
            user_input: What the user said (e.g., "Chrome")
            available_apps: List of app names to search through
            threshold: Minimum match ratio

        Returns:
            Tuple of (best_app_name, confidence) or None if no match
        """
        if not user_input or not available_apps:
            return None

        best_match = None
        best_confidence = 0.0

        for app in available_apps:
            is_match, confidence = self._fuzzy_match_app_name(user_input, app, threshold)
            if is_match and confidence > best_confidence:
                best_match = app
                best_confidence = confidence

        if best_match:
            logger.debug(
                f"[v66.0] Fuzzy match: '{user_input}' → '{best_match}' "
                f"(confidence: {best_confidence:.2f})"
            )
            return best_match, best_confidence

        return None

    # =========================================================================
    # v67.0: CEREBRO PROTOCOL - Dynamic App Resolution via macOS Spotlight
    # =========================================================================

    async def _resolve_app_with_cerebro_async(
        self,
        user_input: str,
        check_running: bool = True
    ) -> Optional[Dict[str, Any]]:
        """
        v67.0 CEREBRO PROTOCOL: Resolve app name using macOS Spotlight integration.

        This method replaces hardcoded alias lists with dynamic system queries.
        Benefits:
        - Install new app → JARVIS knows it instantly
        - Zero maintenance required
        - Handles ALL apps, not just ones in our alias list
        - Detects running vs installed state

        Args:
            user_input: What the user said (e.g., "Chrome", "VS Code", "Obsidian")
            check_running: Also check if app is currently running

        Returns:
            Dict with resolution result or None if not found:
            {
                'found': bool,
                'app_name': str,            # Display name (e.g., "Google Chrome")
                'bundle_name': str,         # Bundle name (e.g., "Google Chrome.app")
                'path': str,                # Full path
                'bundle_id': str,           # CFBundleIdentifier
                'is_running': bool,
                'window_count': int,
                'confidence': float,
                'resolution_method': str    # 'cache', 'spotlight', 'fuzzy_catalog'
            }
        """
        if not APP_LIBRARY_AVAILABLE or not get_app_library:
            logger.debug("[v67.0] Cerebro unavailable, skipping Spotlight resolution")
            return None

        try:
            library = get_app_library()
            result = await library.resolve_app_name_async(
                user_input,
                include_running_status=check_running
            )

            if result.found:
                logger.info(
                    f"[v67.0] 🧠 CEREBRO: '{user_input}' → '{result.app_name}' "
                    f"(method: {result.resolution_method}, {result.query_time_ms:.1f}ms)"
                )
                return {
                    'found': True,
                    'app_name': result.app_name,
                    'bundle_name': result.bundle_name,
                    'path': result.path,
                    'bundle_id': result.bundle_id,
                    'is_running': result.is_running,
                    'window_count': result.window_count,
                    'confidence': result.confidence,
                    'resolution_method': result.resolution_method
                }
            else:
                logger.debug(f"[v67.0] Cerebro: '{user_input}' not found in Spotlight")
                return None

        except Exception as e:
            logger.warning(f"[v67.0] Cerebro resolution error: {e}")
            return None

    async def _find_best_app_match_async(
        self,
        user_input: str,
        available_apps: Optional[List[str]] = None,
        threshold: float = 0.75
    ) -> Optional[Tuple[str, float, Dict[str, Any]]]:
        """
        v67.0: Enhanced app matching with Cerebro Protocol integration.

        Resolution order:
        1. v66 Alias lookup (fastest, in-memory)
        2. v66 Fuzzy match against available_apps (if provided)
        3. v67 Cerebro Spotlight query (dynamic, comprehensive)

        Args:
            user_input: What the user said
            available_apps: Optional list of known running apps to check first
            threshold: Minimum match ratio

        Returns:
            Tuple of (best_app_name, confidence, metadata) or None
            metadata includes 'is_running', 'path', 'resolution_method'
        """
        # =================================================================
        # STEP 1: Check v66 aliases + fuzzy match (fast, sync)
        # =================================================================
        if available_apps:
            match_result = self._find_best_app_match(user_input, available_apps, threshold)
            if match_result:
                app_name, confidence = match_result
                return app_name, confidence, {
                    'is_running': True,  # It's in available_apps, so it's running
                    'resolution_method': 'fuzzy_alias'
                }

        # =================================================================
        # STEP 2: Ask Cerebro (macOS Spotlight) for dynamic resolution
        # =================================================================
        cerebro_result = await self._resolve_app_with_cerebro_async(user_input)

        if cerebro_result and cerebro_result.get('found'):
            return (
                cerebro_result['app_name'],
                cerebro_result['confidence'],
                {
                    'is_running': cerebro_result.get('is_running', False),
                    'window_count': cerebro_result.get('window_count', 0),
                    'path': cerebro_result.get('path'),
                    'bundle_id': cerebro_result.get('bundle_id'),
                    'resolution_method': cerebro_result['resolution_method']
                }
            )

        return None

    def _build_app_not_running_response(
        self,
        app_name: str,
        path: Optional[str] = None
    ) -> str:
        """
        v67.0: Build a helpful response when app is installed but not running.

        This handles the edge case where the user says "bring back Chrome"
        but Chrome isn't actually open.
        """
        import random

        responses = [
            f"I know {app_name} is installed, but it isn't running right now, {self.user_name}. Would you like me to open it?",
            f"{app_name} isn't currently open. Shall I launch it for you?",
            f"I found {app_name} on your system, but it doesn't have any windows open. Want me to start it?",
            f"Hmm, {app_name} isn't running at the moment. I can open it if you'd like!",
        ]

        return random.choice(responses)

    def _parse_bring_back_command(self, text: str) -> Optional[Dict[str, Any]]:
        """
        v32.6: Parse "bring back windows" / "return windows from ghost display" commands.
        
        Detects variations like:
        - "bring back the Chrome windows"
        - "return my windows from ghost display"
        - "bring windows back to main display"
        - "return all windows"
        - "move windows back from ghost"
        
        Returns:
            Dict with app_name (optional) and action details, or None if not a match
        """
        text_lower = text.lower()
        
        # =====================================================================
        # PATTERN DETECTION - Natural language variations for window return
        # =====================================================================
        
        # Core action verbs for returning windows
        # v66.0: Enhanced with more natural language variations
        return_verbs = [
            'bring back', 'return', 'move back', 'get back',
            'restore', 'retrieve', 'recover', 'repatriate',
            'show me', 'give me back', 'put back', 'take back',
            'pull back', 'fetch', 'summon', 'recall',
            'unhide', 'reveal', 'display', 'surface'
        ]
        
        # Context words that indicate this is about the Ghost Display
        ghost_context = [
            'ghost', 'ghost display', 'ghost mode', 'ghost screen',
            'hidden', 'background', 'other space', 'other monitor'
        ]
        
        # Target words
        window_words = ['window', 'windows', 'app', 'apps', 'chrome', 'terminal', 'safari']
        
        # Destination words  
        destination_words = ['main', 'back', 'primary', 'current', 'my screen', 'my display', 'visible']
        
        # Check if this is a return windows command
        has_return_verb = any(verb in text_lower for verb in return_verbs)
        has_window_ref = any(word in text_lower for word in window_words)
        has_ghost_ref = any(ctx in text_lower for ctx in ghost_context)
        has_destination = any(dest in text_lower for dest in destination_words)
        
        # Must have a return verb + either (window ref or ghost ref)
        is_return_command = has_return_verb and (has_window_ref or has_ghost_ref or has_destination)
        
        if not is_return_command:
            return None
        
        # =====================================================================
        # EXTRACT APP NAME (Optional - if specified, return only that app's windows)
        # =====================================================================
        app_name = None
        
        # Common app names to look for
        app_patterns = [
            r'(?:bring|return|move|get|restore)\s+(?:back\s+)?(?:the\s+)?(\w+)\s+window',
            r'(\w+)\s+windows?\s+(?:back|from)',
            r'(?:my\s+)?(\w+)\s+(?:app|application)s?',
        ]
        
        for pattern in app_patterns:
            match = re.search(pattern, text_lower, re.IGNORECASE)
            if match:
                potential_app = match.group(1).strip()
                # Filter out non-app words
                if potential_app.lower() not in ['the', 'my', 'all', 'any', 'some', 'back', 'ghost']:
                    app_name = potential_app.title()
                    break
        
        # =====================================================================
        # CONFIDENCE CALCULATION
        # =====================================================================
        confidence = 0.5  # Base confidence
        
        if has_return_verb:
            confidence += 0.2
        if has_ghost_ref:
            confidence += 0.2  # Explicit ghost reference = higher confidence
        if has_destination:
            confidence += 0.1
        
        logger.info(
            f"📥 Bring Back command detected: app='{app_name or 'ALL'}', "
            f"confidence={confidence:.2f}, ghost_ref={has_ghost_ref}"
        )

        # v66.0: Include command_text for Boomerang Protocol integration
        return {
            'action': 'bring_back_windows',
            'app_name': app_name,  # None = all windows
            'confidence': confidence,
            'has_ghost_reference': has_ghost_ref,
            'original_command': text,
            'command_text': text,  # v66.0: For Boomerang voice command
        }

    def _format_hand_back_outcomes(
        self,
        outcomes: list,
        app_name: Optional[str] = None,
    ) -> str:
        """Format ghost_placement.hand_back() Placement list for voice reply."""
        placed = [o for o in outcomes if getattr(o, "ended", None) == "placed"]
        if placed:
            count = len(placed)
            unique_apps = {getattr(o, "app", "") for o in placed if getattr(o, "app", "")}
            display_name = app_name or (next(iter(unique_apps)) if len(unique_apps) == 1 else "")
            app_suffix = f" {display_name}" if display_name else ""
            return (
                f"Done! I've brought back {count}{app_suffix} "
                f"window{'s' if count > 1 else ''} from my Ghost Display, {self.user_name}."
            )
        for o in outcomes:
            if getattr(o, "summary", None):
                return str(o.summary)
        return "No windows needed returning from my Ghost Display."

    async def _execute_bring_back_command(self, params: Dict[str, Any]) -> str:
        """
        v32.6: Execute the "bring back windows from Ghost Display" command.
        
        Uses ghost_placement.hand_back first when JARVIS's display is active,
        falling back to GhostPersistenceManager for legacy stranded records.
        """
        import random
        
        app_name = params.get('app_name')

        if not params.get("_skip_ghost_hand_back"):
            try:
                from backend.core import ghost_geometry, ghost_placement

                if await ghost_geometry.current() is not None:
                    outcomes = await ghost_placement.hand_back(app_name)
                    if outcomes:
                        return self._format_hand_back_outcomes(outcomes, app_name)
            except Exception as exc:
                logger.warning(f"[GhostPlacement] hand_back failed, using fallback: {exc}")
        
        if not GHOST_PERSISTENCE_AVAILABLE:
            return (
                f"I apologize, {self.user_name}, but the window recovery system isn't available. "
                f"You may need to manually move the windows back."
            )
        
        try:
            # Get the persistence manager
            persistence_manager = get_persistence_manager()
            
            # Get all persisted window states
            all_states = await persistence_manager.get_all_window_states()
            
            if not all_states:
                return random.choice([
                    f"I don't have any windows tracked on the Ghost Display, {self.user_name}.",
                    f"All windows appear to be in their normal locations already, {self.user_name}.",
                    f"There are no windows to bring back from the Ghost Display.",
                ])
            
            # Filter by app name if specified
            if app_name:
                filtered_states = {
                    k: v for k, v in all_states.items()
                    if v.app_name.lower() == app_name.lower()
                }
                if not filtered_states:
                    return (
                        f"I don't have any {app_name} windows on the Ghost Display, {self.user_name}. "
                        f"I do have {len(all_states)} other windows I could bring back."
                    )
                all_states = filtered_states
            
            # Build list of stranded windows for repatriation
            from backend.vision.ghost_persistence_manager import ON_GHOST, UNKNOWN, StrandedWindowInfo
            
            windows_to_return = []
            cannot_tell = 0
            for window_id, state in all_states.items():
                # Where it is now (on the ghost display, elsewhere, closed -- or unknown)
                where = await persistence_manager.where_is(state.window_id)
                cannot_tell += where == UNKNOWN
                
                if where == ON_GHOST:
                    windows_to_return.append(StrandedWindowInfo(
                        window_id=state.window_id,
                        app_name=state.app_name,
                        original_space=state.original_space,
                        original_geometry=(
                            state.original_x,
                            state.original_y,
                            state.original_width,
                            state.original_height,
                        ),
                        time_stranded=state.teleported_at,
                        still_exists=True,
                        still_on_ghost=True,
                        repatriation_possible=True,
                    ))
            
            if not windows_to_return and cannot_tell:
                return (
                    f"I can't tell where the windows I moved are right now, {self.user_name} -- "
                    f"the screens may be asleep. I still have them on record; ask me again in a moment."
                )
            if not windows_to_return:
                return (
                    f"The windows I moved earlier are no longer on the Ghost Display, {self.user_name}. "
                    f"They may have been closed or moved manually."
                )
            
            # Perform repatriation (said once, by the reply below: the narration
            # this passed spoke only through the retired visual monitor agent).
            result = await persistence_manager.repatriate_stranded_windows(windows_to_return)
            
            # Build response
            success = result.get('success', 0)
            failed = result.get('failed', 0)
            total = result.get('total', 0)
            
            if success > 0 and failed == 0:
                app_suffix = f" {app_name}" if app_name else ""
                return random.choice([
                    f"Done, {self.user_name}! I've brought back {success}{app_suffix} window{'s' if success > 1 else ''} to their original spaces.",
                    f"All {success}{app_suffix} window{'s' if success > 1 else ''} have been returned to your main display{'s' if success > 1 else ''}, {self.user_name}.",
                    f"Search and rescue complete! {success} window{'s' if success > 1 else ''} safely returned.",
                ])
            elif success > 0 and failed > 0:
                return (
                    f"Partial success, {self.user_name}. I brought back {success} windows, "
                    f"but {failed} couldn't be moved - they may have been closed."
                )
            else:
                return (
                    f"I couldn't move the windows back, {self.user_name}. "
                    f"They may have been closed or the spaces changed."
                )
        
        except Exception as e:
            logger.error(f"Error in bring_back_command: {e}", exc_info=True)
            return (
                f"I encountered an error trying to bring back the windows, {self.user_name}. "
                f"Error: {str(e)[:100]}"
            )

    # =========================================================================
    # v66.0 COMMAND & CONTROL PROTOCOL - Enhanced Window Return
    # =========================================================================

    async def _execute_bring_back_command_v66(self, params: Dict[str, Any]) -> str:
        """
        v66.0 → v67.0 COMMAND & CONTROL PROTOCOL with CEREBRO Integration.

        This is the definitive "bring back windows" handler that integrates:
        1. v67 Cerebro Protocol (app resolution) - macOS Spotlight integration
        2. v63 Boomerang Protocol (primary) - async, parallel, intelligent
        3. v32.6 GhostPersistenceManager (fallback) - legacy support
        4. Direct yabai space switching (emergency fallback)

        Features:
        - Dynamic app resolution via Spotlight (no hardcoding)
        - "App installed but not running" edge case handling
        - Parallel window return for speed
        - Natural language app extraction
        - Robust error handling with recovery
        - Voice feedback throughout process
        """
        import random

        app_name = params.get('app_name')
        command_text = params.get('command_text', '')

        logger.info(f"[v67.0] 🪃 COMMAND & CONTROL + CEREBRO: Executing window return, app_filter={app_name}")

        # PROJECT TRINITY: Publish BRING_BACK_WINDOW event to Reactor Core
        # This notifies J-Prime (Mind) that window return operation is starting
        if TRINITY_AVAILABLE and get_reactor_bridge:
            try:
                bridge = get_reactor_bridge()
                if bridge.is_connected():
                    await bridge.publish_command_async(
                        intent=TrinityIntent.BRING_BACK_WINDOW,
                        payload={
                            "app_name": app_name,
                            "command_text": command_text,
                            "operation": "start",
                        },
                        target=TrinitySource.J_PRIME,
                    )
                    logger.debug(f"[Trinity] Published BRING_BACK_WINDOW for {app_name or 'all'}")
            except Exception as e:
                logger.debug(f"[Trinity] Event publish failed (non-blocking): {e}")

        # =====================================================================
        # v67.0: CEREBRO PRE-RESOLUTION - Resolve app name with Spotlight
        # =====================================================================
        cerebro_result = None
        resolved_app_name = app_name

        if app_name:
            cerebro_result = await self._resolve_app_with_cerebro_async(app_name, check_running=True)

            if cerebro_result and cerebro_result.get('found'):
                resolved_app_name = cerebro_result['app_name']
                is_running = cerebro_result.get('is_running', False)
                window_count = cerebro_result.get('window_count', 0)

                logger.info(
                    f"[v67.0] Cerebro resolved: '{app_name}' → '{resolved_app_name}' "
                    f"(running={is_running}, windows={window_count})"
                )

                # =============================================================
                # EDGE CASE: App is installed but NOT running
                # =============================================================
                if not is_running:
                    logger.info(f"[v67.0] App '{resolved_app_name}' is installed but not running")
                    return self._build_app_not_running_response(
                        resolved_app_name,
                        cerebro_result.get('path')
                    )

        # =====================================================================
        # v69.0: CRYOSTASIS THAW-BEFORE-OPERATIONS (Critical for frozen apps)
        # =====================================================================
        # Apps on Ghost Display may be frozen via SIGSTOP. We MUST thaw them
        # BEFORE attempting any window operations, or the operations will fail.
        # =====================================================================
        if CRYOSTASIS_AVAILABLE and get_cryostasis_manager:
            try:
                cryo = get_cryostasis_manager()
                thaw_target = resolved_app_name or app_name

                if thaw_target and cryo.is_frozen(thaw_target):
                    logger.info(f"[v69.0] 🔥 THAW-BEFORE-OPERATIONS: Thawing {thaw_target}...")
                    thaw_result = await cryo.thaw_app_async(thaw_target, wait_after_thaw=True)

                    if thaw_result.get('success'):
                        freeze_duration = thaw_result.get('freeze_duration_seconds', 0)
                        logger.info(
                            f"[v69.0] ✅ Thawed {thaw_target} after {freeze_duration:.1f}s freeze"
                        )
                    else:
                        logger.warning(f"[v69.0] Failed to thaw {thaw_target}: {thaw_result}")

                elif not thaw_target:
                    # No specific app - thaw ALL frozen apps for "bring back all"
                    frozen_apps = cryo.get_frozen_app_names()
                    if frozen_apps:
                        logger.info(f"[v69.0] 🔥 THAW-BEFORE-OPERATIONS: Thawing {len(frozen_apps)} apps...")
                        for frozen_app in frozen_apps:
                            await cryo.thaw_app_async(frozen_app, wait_after_thaw=False)
                        # Single wait after all thaws
                        await asyncio.sleep(0.5)

            except Exception as e:
                logger.warning(f"[v69.0] Cryostasis thaw error (non-fatal): {e}")

        # =====================================================================
        # STRATEGY 1: Ghost Workspace hand-back (replaces legacy Boomerang)
        # =====================================================================
        try:
            from backend.core import ghost_geometry, ghost_placement

            if await ghost_geometry.current() is not None:
                filter_app = resolved_app_name or app_name
                outcomes = await ghost_placement.hand_back(filter_app)
                if outcomes:
                    return self._format_hand_back_outcomes(outcomes, filter_app)
        except Exception as e:
            logger.warning(f"[GhostPlacement] hand_back execution failed: {e}")
            # Fall through to GhostPersistenceManager

        # =====================================================================
        # STRATEGY 2: v32.6 GHOST PERSISTENCE MANAGER (Fallback)
        # =====================================================================
        logger.info("[v66.0] Trying GhostPersistenceManager fallback...")

        try:
            result = await self._execute_bring_back_command({**params, "_skip_ghost_hand_back": True})
            return result
        except Exception as e:
            logger.warning(f"[v66.0] GhostPersistenceManager fallback failed: {e}")

        # =====================================================================
        # STRATEGY 3: DIRECT SPACE QUERY (Emergency fallback)
        # =====================================================================
        # If both strategies fail, try to find windows on Ghost Display directly
        logger.info("[v66.0] Trying emergency direct space query...")

        try:
            from backend.vision.yabai_space_detector import get_yabai_detector
            yabai = get_yabai_detector()

            # Find Ghost Display space
            ghost_space = yabai.get_ghost_display_space()
            windows_on_ghost = []
            
            # v70.0: Try space-based query first
            if ghost_space is not None:
                windows_on_ghost = await yabai.find_windows_on_space_async(ghost_space)
                logger.info(f"[v70.0] Space-based query (Space {ghost_space}): {len(windows_on_ghost)} windows")
            
            # v70.0: Fallback to display-based query (Display 2 = Ghost Display)
            # This is more reliable because it doesn't depend on space ID accuracy
            if not windows_on_ghost:
                try:
                    from backend.vision.yabai_space_detector import get_shadow_display_index
                    ghost_display_id = get_shadow_display_index()
                except ImportError:
                    ghost_display_id = int(os.environ.get("JARVIS_SHADOW_DISPLAY", "2"))
                logger.info(f"[v70.0] 🔍 Space query empty - trying display-based query (Display {ghost_display_id})")
                
                try:
                    windows_on_ghost = await yabai.find_windows_on_display_async(ghost_display_id)
                    logger.info(f"[v70.0] Display-based query (Display {ghost_display_id}): {len(windows_on_ghost)} windows")
                except Exception as e:
                    logger.debug(f"[v70.0] Display-based query failed: {e}")

            if not windows_on_ghost:
                return random.choice([
                    f"All windows are already on your main display, {self.user_name}.",
                    f"I don't have any windows on my Ghost Display right now.",
                    f"There are no hidden windows to bring back.",
                ])

            # Filter by app if specified - using v66.0 FUZZY MATCHING
            if app_name:
                # Collect all unique app names from windows
                available_apps = list(set(w.get('app', '') for w in windows_on_ghost if w.get('app')))

                # Find best fuzzy match for user's app_name
                best_match_result = self._find_best_app_match(app_name, available_apps, threshold=0.7)

                if best_match_result:
                    matched_app, confidence = best_match_result
                    logger.info(
                        f"[v66.0] 🎯 Fuzzy match: '{app_name}' → '{matched_app}' "
                        f"(confidence: {confidence:.2f})"
                    )
                    windows_on_ghost = [
                        w for w in windows_on_ghost
                        if self._fuzzy_match_app_name(matched_app, w.get('app', ''))[0]
                    ]
                else:
                    # No fuzzy match found - try substring match as fallback
                    windows_on_ghost = [
                        w for w in windows_on_ghost
                        if app_name.lower() in w.get('app', '').lower() or
                           w.get('app', '').lower() in app_name.lower()
                    ]

                if not windows_on_ghost:
                    return (
                        f"I don't have any {app_name} windows on my Ghost Display, {self.user_name}. "
                        f"You might want to try 'bring back all windows'."
                    )

            # Get current visible space
            current_space = yabai.get_current_space()
            if current_space is None:
                current_space = 1  # Default to space 1

            # Move windows back in parallel
            moved_count = 0
            for window in windows_on_ghost:
                try:
                    window_id = window.get('window_id') or window.get('id')
                    if window_id:
                        await yabai.move_window_to_space_async(window_id, current_space)
                        moved_count += 1
                except Exception as move_err:
                    logger.debug(f"[v66.0] Failed to move window: {move_err}")

            if moved_count > 0:
                app_suffix = f" {app_name}" if app_name else ""
                return random.choice([
                    f"Emergency rescue complete! I brought back {moved_count}{app_suffix} window{'s' if moved_count > 1 else ''}, {self.user_name}.",
                    f"Done! {moved_count}{app_suffix} window{'s' if moved_count > 1 else ''} returned to Space {current_space}.",
                ])
            else:
                return (
                    f"I found windows on the Ghost Display but couldn't move them, {self.user_name}. "
                    f"They may be locked or the space configuration changed."
                )

        except Exception as e:
            logger.error(f"[v66.0] Emergency fallback failed: {e}", exc_info=True)

        # =====================================================================
        # FINAL FALLBACK: Apologetic response
        # =====================================================================
        return (
            f"I apologize, {self.user_name}, but I'm having trouble accessing the window system right now. "
            f"You may need to manually switch to your other display or space to see the windows."
        )

    # ===================================================================
    # Phase 2: Real-Time Interaction Intelligence Methods (v7.0)
    # ===================================================================

    def _get_response_style(self) -> ResponseStyle:
        """
        Determine appropriate response style based on time of day and context.

        Returns:
            ResponseStyle enum indicating how JARVIS should communicate
        """
        hour = datetime.now().hour

        # Late night/early morning (10 PM - 7 AM): Subdued, quiet, minimal
        if hour < 7 or hour >= 22:
            return ResponseStyle.SUBDUED

        # Morning (7 AM - 9 AM): Energetic, enthusiastic, upbeat
        elif hour >= 7 and hour < 9:
            return ResponseStyle.ENERGETIC

        # Work hours (9 AM - 5 PM): Professional, efficient, focused
        elif hour >= 9 and hour < 17:
            return ResponseStyle.PROFESSIONAL

        # Evening (5 PM - 10 PM): Relaxed, calm, conversational
        elif hour >= 17 and hour < 22:
            return ResponseStyle.RELAXED

        # Default
        else:
            return ResponseStyle.PROFESSIONAL

    def _record_interaction(
        self,
        command: str,
        response: str,
        handler_type: str,
        success: bool
    ):
        """
        Record interaction for conversation history and pattern learning.

        This enables:
        - Detecting repeated questions
        - Recognizing workflow patterns
        - Tracking interaction frequency
        - Identifying preferred apps/commands
        - Celebrating milestones
        """
        now = datetime.now()

        # Update conversation stats
        self.conversation_stats['total_interactions'] += 1

        # Calculate time since last interaction
        if self.conversation_stats['last_interaction_time']:
            time_since_last = (now - self.conversation_stats['last_interaction_time']).total_seconds()

            # Update interaction frequency (rolling average)
            # Frequency = interactions per hour
            if time_since_last > 0:
                current_freq = 3600 / time_since_last  # Convert to hourly rate
                total = self.conversation_stats['total_interactions']
                avg_freq = self.conversation_stats['interaction_frequency']
                self.conversation_stats['interaction_frequency'] = (
                    (avg_freq * (total - 1) + current_freq) / total
                )

        self.conversation_stats['last_interaction_time'] = now

        # Track command frequency
        self.interaction_patterns['frequent_commands'][command.lower()] += 1

        # Track app preferences (extract app names from commands)
        app_keywords = ['open', 'close', 'switch to', 'launch']
        command_lower = command.lower()
        for keyword in app_keywords:
            if keyword in command_lower:
                # Extract app name after keyword
                parts = command_lower.split(keyword)
                if len(parts) > 1:
                    app_name = parts[1].strip().split()[0] if parts[1].strip().split() else None
                    if app_name and len(app_name) > 2:
                        self.interaction_patterns['preferred_apps'].add(app_name.title())

        # Track topics discussed
        # Simple keyword extraction for topic tracking
        topic_keywords = command.lower().split()
        for word in topic_keywords:
            if len(word) > 4:  # Only track meaningful words
                self.conversation_stats['topics_discussed'].add(word)

        # Add to conversation history
        history_entry = {
            'timestamp': now.isoformat(),
            'command': command,
            'response': response[:200],  # Store first 200 chars
            'handler_type': handler_type,
            'success': success,
            'style': self.last_response_style.value if self.last_response_style else 'professional'
        }

        self.conversation_history.append(history_entry)

        # Detect workflow patterns (sequences of commands)
        if len(self.conversation_history) >= 3:
            recent_commands = [
                entry['command'].lower() for entry in list(self.conversation_history)[-3:]
            ]

            # Check if this sequence exists in typical_workflows
            workflow_key = ' -> '.join(recent_commands)
            existing_workflow = None
            for workflow in self.interaction_patterns['typical_workflows']:
                if workflow['sequence'] == recent_commands:
                    existing_workflow = workflow
                    break

            if existing_workflow:
                existing_workflow['count'] += 1
            else:
                # New workflow detected (only store if it might repeat)
                if len(self.interaction_patterns['typical_workflows']) < 10:
                    self.interaction_patterns['typical_workflows'].append({
                        'sequence': recent_commands,
                        'count': 1,
                        'first_seen': now.isoformat()
                    })

    def _check_repeated_question(self, command: str) -> Optional[str]:
        """
        Check if user is asking the same question repeatedly.

        Returns:
            Acknowledgment message if question was asked recently, None otherwise
        """
        if not self.conversation_history:
            return None

        command_lower = command.lower().strip()

        # Check last 5 interactions
        recent_history = list(self.conversation_history)[-5:]

        for entry in reversed(recent_history):
            prev_command = entry['command'].lower().strip()
            time_diff = datetime.now() - datetime.fromisoformat(entry['timestamp'])

            # Same question within last 10 minutes
            if prev_command == command_lower and time_diff.total_seconds() < 600:
                minutes_ago = int(time_diff.total_seconds() / 60)

                if minutes_ago < 1:
                    return f"Same as a moment ago, {self.user_name}"
                elif minutes_ago == 1:
                    return f"Still the same as a minute ago, {self.user_name}"
                else:
                    return f"Same as {minutes_ago} minutes ago, {self.user_name}"

        return None

    def _check_long_gap(self) -> Optional[str]:
        """
        Check if there's been a long gap since last interaction.

        Returns:
            Welcome back message if gap is significant, None otherwise
        """
        if not self.conversation_stats['last_interaction_time']:
            return None

        time_since_last = (
            datetime.now() - self.conversation_stats['last_interaction_time']
        ).total_seconds()

        # Gap thresholds
        if time_since_last > 21600:  # 6 hours
            return f"Welcome back, {self.user_name}. It's been quiet for a while. What can I do for you?"
        elif time_since_last > 7200:  # 2 hours
            return f"Welcome back, {self.user_name}. How can I help?"
        elif time_since_last > 3600:  # 1 hour
            return f"Hey there, {self.user_name}. What's next?"

        return None

    def _check_interaction_milestone(self) -> Optional[str]:
        """
        Check if we've reached an interaction milestone worth celebrating.

        Returns:
            Celebration message if milestone reached, None otherwise
        """
        import random

        total_interactions = self.conversation_stats['total_interactions']

        # Check if we hit a milestone and haven't announced it yet
        for milestone in self.interaction_milestones:
            if total_interactions == milestone and self.last_interaction_milestone < milestone:
                self.last_interaction_milestone = milestone

                freq_commands = self.interaction_patterns['frequent_commands'].most_common(3)
                apps_count = len(self.interaction_patterns['preferred_apps'])
                avg_freq = self.conversation_stats['interaction_frequency']

                # Different celebration messages based on milestone
                if milestone == 10:
                    celebrations = [
                        f"By the way, {self.user_name} - that's our 10th interaction! "
                        f"I'm starting to learn your patterns.",

                        f"Fun fact: We've interacted 10 times now, {self.user_name}. "
                        f"I'm getting a feel for how you work.",
                    ]

                elif milestone == 25:
                    top_command = freq_commands[0][0] if freq_commands else "various commands"
                    celebrations = [
                        f"Milestone: 25 interactions, {self.user_name}! "
                        f"You use '{top_command}' quite frequently. "
                        f"I've learned {apps_count} of your preferred apps.",

                        f"That's our 25th interaction! "
                        f"I'm noticing patterns - you favor {apps_count} apps and use "
                        f"'{top_command}' often.",
                    ]

                elif milestone >= 50:
                    top_3 = [cmd for cmd, count in freq_commands] if freq_commands else []
                    celebrations = [
                        f"🎯 Major milestone: {milestone} interactions, {self.user_name}! "
                        f"Your top commands: {', '.join(top_3[:3])}. "
                        f"{apps_count} apps in your rotation. "
                        f"I'm finely tuned to your workflow now.",

                        f"Impressive - {milestone} interactions! "
                        f"I know your {apps_count} favorite apps, your command patterns, "
                        f"and your typical workflows. We're a great team, {self.user_name}.",
                    ]

                return random.choice(celebrations)

        return None

    async def _check_evolution_command(
        self,
        text: str,
        context: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """
        v77.2: Check if the command is a code evolution request.

        Uses ML-inspired semantic classification from Coding Council integration
        module rather than hardcoded strings. This enables intelligent detection
        of evolution commands like "evolve yourself", "self-improve", "update
        your code", etc.

        Also handles evolution confirmation commands ("confirm {id}").

        Args:
            text: The command text to check
            context: Optional context dict with speaker_verified, etc.

        Returns:
            Dictionary with evolution result if detected:
            {
                "is_evolution": True,
                "message": str,  # Response message
                "evolution_id": str,  # Unique evolution tracking ID
                "request": {...}  # Parsed evolution request
            }
            None if not an evolution command or module unavailable
        """
        # Check if Coding Council integration is available
        if not CODING_COUNCIL_AVAILABLE:
            logger.debug("[Evolution] Coding Council integration not available")
            return None

        try:
            # Use CommandClassifier from integration module (no hardcoding)
            # This uses semantic pattern matching for robust detection
            if CommandClassifier is None:
                logger.debug("[Evolution] CommandClassifier not loaded")
                return None

            # Get the voice evolution handler
            handler_func = get_voice_evolution_handler
            if handler_func is None:
                logger.warning("[Evolution] Voice evolution handler not available")
                return None

            voice_handler = handler_func()
            if voice_handler is None:
                logger.warning("[Evolution] Could not instantiate voice handler")
                return None

            # Check for confirmation command first ("confirm {id}")
            import re
            confirm_match = re.match(r"confirm\s+([a-f0-9]{8})", text.lower().strip())
            if confirm_match:
                confirmation_id = confirm_match.group(1)
                logger.info(f"🧬 [Evolution] Confirmation command detected: {confirmation_id}")
                result = await voice_handler.confirm_evolution(confirmation_id)
                if result:
                    result["is_evolution"] = True
                    return result
                return None

            # Check if this looks like an evolution command
            is_evolution = CommandClassifier.is_evolution_command(text)

            if not is_evolution:
                return None

            logger.info(f"🧬 [Evolution] Detected evolution command: {text[:50]}...")

            # Determine speaker verification status
            # Priority: context > voice unlock system > assume unverified
            speaker_verified = False
            if context and context.get("speaker_verified"):
                speaker_verified = True
            else:
                # Try to check voice unlock system
                try:
                    try:
                        from backend.voice_unlock.voice_biometric_intelligence import (
                            get_vbi_service
                        )
                    except ImportError:
                        from voice_unlock.voice_biometric_intelligence import (
                            get_vbi_service
                        )

                    vbi = get_vbi_service()
                    if vbi and hasattr(vbi, "is_authenticated"):
                        speaker_verified = vbi.is_authenticated()
                    elif vbi and hasattr(vbi, "last_verification_success"):
                        speaker_verified = vbi.last_verification_success
                except Exception as e:
                    logger.debug(f"[Evolution] Could not check voice unlock: {e}")

            logger.debug(f"🧬 [Evolution] Speaker verified: {speaker_verified}")

            # Process the voice evolution command
            # This routes through TrinityProtocol to J-Prime for orchestration
            result = await voice_handler.process_voice_command(
                command_text=text,
                speaker_verified=speaker_verified
            )

            if result:
                result["is_evolution"] = True
                action = result.get("action", "")

                # Handle different action types
                if action == "require_verification":
                    logger.info("🧬 [Evolution] Speaker verification required")
                    result["message"] = (
                        f"Voice verification required for code evolution, {self.user_name}. "
                        "Please verify your identity first."
                    )
                elif action == "require_confirmation":
                    logger.info(f"🧬 [Evolution] Confirmation required: {result.get('confirmation_id')}")
                    # The message already contains the confirmation ID

                logger.info(f"🧬 [Evolution] Processing result: {result.get('message', 'No message')[:100]}")
                return result
            else:
                return {
                    "is_evolution": True,
                    "message": "Evolution request received. Processing through Trinity Protocol..."
                }

        except ImportError as e:
            logger.debug(f"[Evolution] Import error (expected if council not installed): {e}")
            return None
        except Exception as e:
            logger.error(f"[Evolution] Error checking evolution command: {e}", exc_info=True)
            return None

    def _detect_workflow_pattern(self) -> Optional[Dict[str, Any]]:
        """
        Detect if user has repeated a workflow sequence multiple times.

        Returns:
            Workflow dict if pattern detected (>= 3 repetitions), None otherwise
        """
        for workflow in self.interaction_patterns['typical_workflows']:
            if workflow['count'] >= 3:
                # Pattern confirmed - user has done this sequence 3+ times
                return workflow

        return None

    def _format_encouraging_error(self, error_type: str, details: str = "") -> str:
        """
        Transform technical errors into encouraging, helpful messages.

        Args:
            error_type: Type of error (not_found, permission_denied, timeout, etc.)
            details: Additional context about the error

        Returns:
            Encouraging error message with helpful guidance
        """
        import random

        if error_type == "app_not_found":
            return random.choice([
                f"I can't find that app, {self.user_name}. Want me to help you install it?",
                f"That app doesn't appear to be installed, {self.user_name}. Should I guide you through adding it?",
                f"I don't see that app on your system, {self.user_name}. Let's get it set up - want help?",
            ])

        elif error_type == "permission_denied":
            return random.choice([
                f"I need permission to do that, {self.user_name}. Should I guide you through enabling it in System Preferences?",
                f"I don't have access to that yet, {self.user_name}. Want me to show you how to grant permission?",
                f"Permission issue, {self.user_name}. I can walk you through fixing this in System Preferences if you'd like.",
            ])

        elif error_type == "timeout":
            return random.choice([
                f"That's taking longer than expected, {self.user_name}. Want me to try a different approach?",
                f"Hmm, this is slow. Let me try something else, {self.user_name}.",
                f"Taking too long - I'll attempt a faster method, {self.user_name}.",
            ])

        elif error_type == "command_failed":
            return random.choice([
                f"Having trouble with that command, {self.user_name}. Let me try a different approach...",
                f"That didn't work as expected, {self.user_name}. Give me a moment to figure out why...",
                f"Something went wrong there, {self.user_name}. Let me troubleshoot this...",
            ])

        elif error_type == "network_error":
            return random.choice([
                f"I'm having connectivity issues, {self.user_name}. Can you check if you're online?",
                f"Network trouble, {self.user_name}. Let's make sure we're connected...",
                f"Can't reach the network right now, {self.user_name}. Mind checking your connection?",
            ])

        else:
            return f"I encountered an issue there, {self.user_name}. Let me see if I can work around it..."

    def _format_success_celebration(
        self,
        action: str,
        result: Any,
        response_style: ResponseStyle
    ) -> str:
        """
        Format success messages with appropriate celebration based on context and style.

        Args:
            action: Action that was performed
            result: Result of the action
            response_style: Current response style

        Returns:
            Formatted success message
        """
        import random

        # Check if this is a frequent command
        command_count = self.interaction_patterns['frequent_commands'].get(action.lower(), 0)
        is_frequent = command_count > 10

        # Check if this is a new command
        is_new = command_count == 1

        # Style-specific celebrations
        if response_style == ResponseStyle.ENERGETIC:
            # Morning energy - enthusiastic
            if is_new:
                base_messages = [
                    f"Done! First time with this command - added to my vocabulary, {self.user_name}.",
                    f"Got it! New command learned. I'll remember this, {self.user_name}.",
                ]
            else:
                base_messages = [
                    f"All set, {self.user_name}!",
                    f"Done and done!",
                    f"There you go, {self.user_name}!",
                ]

        elif response_style == ResponseStyle.SUBDUED:
            # Late night/early morning - quiet, minimal
            if is_new:
                base_messages = [f"Done. New command noted."]
            else:
                base_messages = [f"Done.", f"Complete.", f"Ready."]

        elif response_style == ResponseStyle.PROFESSIONAL:
            # Work hours - efficient, focused
            if is_new:
                base_messages = [
                    f"Complete, {self.user_name}. First time with this - command learned.",
                ]
            else:
                base_messages = [
                    f"Done, {self.user_name}.",
                    f"Complete.",
                    f"Ready, {self.user_name}.",
                ]

        elif response_style == ResponseStyle.RELAXED:
            # Evening - calm, conversational
            if is_new:
                base_messages = [
                    f"All done, {self.user_name}. First time you've asked for this - I've got it now.",
                ]
            else:
                base_messages = [
                    f"All set, {self.user_name}.",
                    f"Done and ready.",
                    f"There you go.",
                ]

        else:
            base_messages = [f"Done, {self.user_name}."]

        return random.choice(base_messages)

    async def _execute_surveillance_command(self, watch_params: Dict[str, Any]) -> str:
        """Watch the named app's window(s) on JARVIS's own display
        (``backend.core.ghost_watch``) until they show the trigger text.

        One watch path (``ghost_watch.begin``): JARVIS's display is attached
        when it is not, the app is placed there -- naming it is the consent --
        and watched through that display's one stream. The user's own screens
        are never watched. Returns at once; the watch says what it sees.

        Args:
            watch_params: Dict with app_name, trigger_text, all_spaces, max_duration

        Returns:
            Voice-friendly response string (immediate acknowledgment)
        """
        app_name = watch_params['app_name']
        trigger_text = watch_params['trigger_text']
        all_spaces = watch_params['all_spaces']
        max_duration = watch_params.get('max_duration')

        from backend.core import ghost_watch
        begun = await ghost_watch.begin(app_name, trigger_text, all_windows=bool(all_spaces), max_s=max_duration)
        return begun.said

    async def handle_command(self, text: str, context: Optional[Dict] = None) -> Tuple[str, str]:
        """
        Intelligently handle command using Swift classification with Phase 2 enhancements.

        ROOT CAUSE FIX v8.0.0:
        - God Mode surveillance detection happens BEFORE classification
        - Ensures surveillance commands are NEVER misrouted
        - Multi-layer defense: pre-classification check + classifier fix + handler check

        Phase 2 Features:
        - Context-aware responses based on time of day
        - Detects repeated questions and acknowledges them
        - Checks for long gaps since last interaction
        - Records interactions for pattern learning
        - Celebrates milestones

        Returns:
            Tuple of (response, handler_used)
        """
        if not self.enabled:
            return "I need my API key to handle commands intelligently.", "error"

        try:
            # ===================================================================
            # Phase 2: Determine response style based on time and context
            # ===================================================================
            response_style = self._get_response_style()
            self.last_response_style = response_style

            # ===================================================================
            # Phase 2: Check for long gap since last interaction
            # ===================================================================
            long_gap_msg = self._check_long_gap()

            # ===================================================================
            # Phase 2: Check for repeated question
            # ===================================================================
            repeated_msg = self._check_repeated_question(text)

            # ===================================================================
            # PRIORITY -1: WINDOW RETURN COMMANDS (Before EVERYTHING)
            # ===================================================================
            # v66.0 COMMAND & CONTROL PROTOCOL:
            # Check for "bring back windows" commands BEFORE any other processing.
            # This ensures window return ALWAYS works - no routing confusion.
            # Integrates with v63 Boomerang Protocol for robust window return.
            # ===================================================================
            bring_back_params = self._parse_bring_back_command(text)
            if bring_back_params:
                logger.info(f"🪃 PRE-CLASSIFICATION: Window return command detected: {bring_back_params}")
                response = await self._execute_bring_back_command_v66(bring_back_params)
                handler_type = 'window_return'

                # Record for learning
                classification = {
                    'type': 'window_management',
                    'intent': 'bring_back_windows',
                    'confidence': 0.99,
                    'entities': bring_back_params
                }
                self._record_command(text, handler_type, classification, response)
                success = True
                self._record_interaction(text, response, handler_type, success)

                # Check for milestone
                milestone_msg = self._check_interaction_milestone()

                # Build final response with context
                if long_gap_msg:
                    response = f"{long_gap_msg} {response}"
                if milestone_msg:
                    response += f"\n\n{milestone_msg}"

                return response, handler_type

            # ===================================================================
            # PRIORITY 0: GOD MODE SURVEILLANCE CHECK (Before ALL classification)
            # ===================================================================
            # ROOT CAUSE FIX: Check for surveillance commands BEFORE routing
            # This ensures God Mode ALWAYS works regardless of Swift classifier
            # ===================================================================
            watch_params = self._parse_watch_command(text)
            if watch_params:
                logger.info(f"🎯 PRE-CLASSIFICATION: God Mode surveillance detected: {watch_params}")
                response = await self._execute_surveillance_command(watch_params)
                handler_type = 'god_mode_surveillance'

                # Record for learning
                classification = {
                    'type': 'vision',
                    'intent': 'god_mode_surveillance',
                    'confidence': 0.99,
                    'entities': watch_params
                }
                self._record_command(text, handler_type, classification, response)
                success = True
                self._record_interaction(text, response, handler_type, success)

                # Check for milestone
                milestone_msg = self._check_interaction_milestone()

                # Build final response with context
                if long_gap_msg:
                    response = f"{long_gap_msg} {response}"
                if milestone_msg:
                    response += f"\n\n{milestone_msg}"

                return response, handler_type

            # ===================================================================
            # PRIORITY 0.5: CODE EVOLUTION COMMANDS (v77.2)
            # ===================================================================
            # v77.2: Check for evolution commands BEFORE routing
            # This ensures self-evolution ALWAYS works regardless of classifier
            # Uses CommandClassifier from integration module (no hardcoding)
            # Also handles confirmation commands ("confirm {id}")
            # ===================================================================
            evolution_result = await self._check_evolution_command(text, context)
            if evolution_result and evolution_result.get("is_evolution"):
                logger.info(f"🧬 PRE-CLASSIFICATION: Code evolution command detected")
                response = evolution_result.get("message", "Evolution processing...")
                handler_type = 'code_evolution'

                # Record for learning
                classification = {
                    'type': 'code_evolution',
                    'intent': 'evolve_code',
                    'confidence': 0.99,
                    'entities': evolution_result
                }
                self._record_command(text, handler_type, classification, response)
                success = evolution_result.get("success", True)
                self._record_interaction(text, response, handler_type, success)

                # Check for milestone
                milestone_msg = self._check_interaction_milestone()

                # Build final response with context
                if long_gap_msg:
                    response = f"{long_gap_msg} {response}"
                if milestone_msg:
                    response += f"\n\n{milestone_msg}"

                return response, handler_type

            # ===================================================================
            # PRIORITY 1: Weather queries - asked of the weather service
            # (backend.core.weather): a forecast for the place named, or for
            # here. No app is opened and nothing is read off the screen.
            # ===================================================================
            if _is_weather_query(text):
                from backend.core.weather import answer as _weather_answer

                logger.info("Detected weather query: asking the weather service")
                told = await _weather_answer(text)
                return str(told.get("formatted_response") or ""), 'system'

            # ===================================================================
            # PRIORITY 2: Get intelligent classification from Swift
            # ===================================================================
            try:
                result = await self.router.route_command(text, context)
                if isinstance(result, tuple) and len(result) == 2:
                    handler_type, classification = result
                else:
                    # Fallback for incorrect return format
                    logger.warning(f"Unexpected router response format: {type(result)}")
                    handler_type = 'conversation'
                    classification = {'confidence': 0.5, 'type': 'conversation'}
            except (ValueError, TypeError) as e:
                # Handle unpacking errors
                logger.warning(f"Router unpacking error: {e}")
                handler_type = 'conversation'
                classification = {'confidence': 0.5, 'type': 'conversation'}
            except Exception as e:
                # Catch all other errors
                logger.warning(f"Router error: {e}")
                handler_type = 'conversation'
                classification = {'confidence': 0.5, 'type': 'conversation'}
            
            logger.info(f"Intelligent routing: '{text}' → {handler_type} "
                       f"(confidence: {classification.get('confidence', 0):.2f})")
            
            
            if handler_type == 'system':
                response = await self._handle_system_command(text, classification)
            elif handler_type == 'vision':
                response = await self._handle_vision_command(text, classification)
            elif handler_type == 'conversation':
                response = await self._handle_conversation(text, classification)
            else:
                # Fallback
                response = await self._handle_fallback(text, classification)
                handler_type = 'fallback'
            
            # Record for learning (original method)
            self._record_command(text, handler_type, classification, response)

            # ===================================================================
            # Phase 2: Record interaction for conversation history and pattern learning
            # ===================================================================
            success = handler_type != "error" and handler_type != "fallback"
            self._record_interaction(text, response, handler_type, success)

            # ===================================================================
            # Phase 2: Check for interaction milestone
            # ===================================================================
            milestone_msg = self._check_interaction_milestone()

            # ===================================================================
            # Phase 2: Build final response with context awareness
            # ===================================================================

            # If repeated question, acknowledge it
            if repeated_msg:
                response = f"{repeated_msg}. {response}"

            # If long gap, prepend welcome back message
            if long_gap_msg:
                response = f"{long_gap_msg} {response}"

            # If milestone reached, append celebration
            if milestone_msg:
                response += f"\n\n{milestone_msg}"

            return response, handler_type

        except Exception as e:
            logger.error(f"Error in intelligent command handling: {e}")

            # Phase 2: Use encouraging error format
            error_response = self._format_encouraging_error("command_failed", str(e))
            return error_response, "error"
    
    async def _handle_system_command(self, text: str, classification: Dict[str, Any]) -> str:
        """Handle system control commands"""
        try:
            # Build context with classification insights
            context = {
                "classification": classification,
                "entities": classification.get('entities', {}),
                "intent": classification.get('intent', 'unknown'),
                "user": self.user_name,
                "timestamp": datetime.now().isoformat()
            }
            
            # Use command interpreter
            intent = await self.command_interpreter.interpret_command(text, context)
            
            # Execute if confident
            if intent.confidence >= 0.6:
                result = await self.command_interpreter.execute_intent(intent)

                if result.success:
                    # Learn from successful execution
                    await self.router.provide_feedback(text, 'system', True)

                    # Phase 2: Use style-aware success celebration
                    return self._format_success_celebration(
                        action=text,
                        result=result,
                        response_style=self.last_response_style or ResponseStyle.PROFESSIONAL
                    )
                else:
                    # Phase 2: Use encouraging error format
                    return self._format_encouraging_error("command_failed", result.message)
            else:
                # Phase 2: More encouraging low-confidence response
                return (f"I'm not quite sure about that command, {self.user_name}. "
                       f"Could you rephrase or give me a bit more detail?")

        except Exception as e:
            logger.error(f"System command error: {e}")
            # Phase 2: Use encouraging error format
            return self._format_encouraging_error("command_failed", str(e))
    
    async def _handle_vision_command(self, text: str, classification: Dict[str, Any]) -> str:
        """Handle vision analysis commands"""
        try:
            # Build context with classification insights
            context = {
                "classification": classification,
                "entities": classification.get('entities', {}),
                "intent": classification.get('intent', 'unknown'),
                "user": self.user_name,
                "timestamp": datetime.now().isoformat()
            }

            # ===================================================================
            # PRIORITY 0: Check for "bring back windows" commands FIRST
            # v32.6: Return windows from Ghost Display to main display
            # ===================================================================
            bring_back_params = self._parse_bring_back_command(text)
            if bring_back_params:
                logger.info(f"📥 Bring back windows command detected: {bring_back_params}")
                return await self._execute_bring_back_command(bring_back_params)

            # ===================================================================
            # PRIORITY 1: Check for God Mode surveillance commands
            # ===================================================================
            watch_params = self._parse_watch_command(text)
            if watch_params:
                logger.info(f"🎯 God Mode surveillance command detected: {watch_params}")
                return await self._execute_surveillance_command(watch_params)

            # ===================================================================
            # PRIORITY 2: Check for screen monitoring commands
            # ===================================================================
            monitoring_keywords = [
                'monitor', 'monitoring', 'watch', 'watching', 'track', 'tracking',
                'continuous', 'continuously', 'real-time', 'realtime', 'actively',
                'surveillance', 'observe', 'observing', 'stream', 'streaming'
            ]

            screen_keywords = ['screen', 'display', 'desktop', 'workspace', 'monitor']

            # Check if this is a monitoring command
            text_lower = text.lower()
            has_monitoring = any(keyword in text_lower for keyword in monitoring_keywords)
            has_screen = any(keyword in text_lower for keyword in screen_keywords)
            
            if has_monitoring and has_screen:
                # This is a screen monitoring command - delegate to chatbot
                if self.claude_chatbot:
                    try:
                        response = await self.claude_chatbot.generate_response(text)
                        # Learn from successful monitoring command
                        await self.router.provide_feedback(text, 'vision', True)
                        return response
                    except Exception as e:
                        logger.error(f"Error handling monitoring command: {e}")
                        return f"I encountered an error setting up monitoring, {self.user_name}."
                else:
                    return f"I need my vision capabilities to monitor your screen, {self.user_name}."
            
            # Use command interpreter for other vision commands
            intent = await self.command_interpreter.interpret_command(text, context)
            
            # For "can you see my screen?" type questions, ensure we get a proper response
            if any(phrase in text.lower() for phrase in ['can you see', 'do you see', 'are you able to see']):
                # This is a yes/no question about vision capability
                # Add confirmation flag to context
                context['is_vision_confirmation'] = True
                
                # Re-interpret with the updated context
                intent = await self.command_interpreter.interpret_command(text, context)
                
                # Execute the vision command to get screen content with timeout
                try:
                    result = await asyncio.wait_for(
                        self.command_interpreter.execute_intent(intent),
                        timeout=30.0
                    )
                except asyncio.TimeoutError:
                    logger.error("Vision command timed out after 30 seconds")
                    return f"I'm sorry {self.user_name}, the vision analysis is taking too long. Please try again."
                
                if result.success and result.message:
                    # Check if we got the unwanted "options" response
                    if "I'm not quite sure what you'd like me to do" in result.message:
                        # Force a direct screen analysis instead
                        direct_intent = await self.command_interpreter.interpret_command("describe my screen", context)
                        direct_result = await self.command_interpreter.execute_intent(direct_intent)
                        if direct_result.success and direct_result.message:
                            return f"Yes {self.user_name}, I can see your screen. {direct_result.message}"
                    else:
                        # Format as a confirmation with description
                        return f"Yes {self.user_name}, I can see your screen. {result.message}"
                else:
                    return f"I'm having trouble accessing the screen right now, {self.user_name}."
            
            # For other vision commands, execute normally
            if intent.confidence >= 0.6:
                try:
                    result = await asyncio.wait_for(
                        self.command_interpreter.execute_intent(intent),
                        timeout=30.0
                    )
                except asyncio.TimeoutError:
                    logger.error("Vision command timed out after 30 seconds")
                    return f"I'm sorry {self.user_name}, the vision analysis is taking too long. Please try again."
                
                if result.success:
                    # Learn from successful execution
                    await self.router.provide_feedback(text, 'vision', True)
                    return result.message  # Return the actual vision analysis
                else:
                    # Phase 2: Use encouraging error format
                    return self._format_encouraging_error("command_failed", result.message)
            else:
                # Phase 2: More encouraging low-confidence response
                return (f"I'm not quite sure about that vision command, {self.user_name}. "
                       f"Could you describe what you'd like me to look at?")

        except Exception as e:
            logger.error(f"Vision command error: {e}")
            error_msg = str(e).lower()

            # Phase 2: Provide specific encouraging error messages based on the error type
            if "503" in error_msg or "service unavailable" in error_msg:
                return self._format_encouraging_error("network_error",
                    "The vision system is temporarily unavailable. I'll retry in a moment...")
            elif "timeout" in error_msg:
                return self._format_encouraging_error("timeout",
                    "Vision analysis is taking too long...")
            elif "connection" in error_msg or "connect" in error_msg:
                return self._format_encouraging_error("network_error",
                    "Can't connect to the vision system...")
            elif "permission" in error_msg or "denied" in error_msg:
                return self._format_encouraging_error("permission_denied",
                    "Need screen access permission...")
            else:
                return self._format_encouraging_error("command_failed", str(e)[:100])
    
    async def _handle_conversation(self, text: str, classification: Dict[str, Any]) -> str:
        """Handle conversational queries with Phase 2 enhancements"""
        if self.claude_chatbot:
            try:
                response = await self.claude_chatbot.generate_response(text)

                # Phase 2: Enhance response based on style
                # (chatbot already has the response, just return it)
                return response

            except Exception as e:
                logger.error(f"Conversation error: {e}")

                # Phase 2: Use encouraging error format
                return self._format_encouraging_error("network_error",
                    "Having trouble with Claude API...")
        else:
            return (f"I need my Claude API to have conversations, {self.user_name}. "
                   f"Would you like me to help you set it up?")
    
    async def _handle_fallback(self, text: str, classification: Dict[str, Any]) -> str:
        """Fallback handler for uncertain classifications with Phase 2 enhancements"""
        confidence = classification.get('confidence', 0)

        if confidence < 0.3:
            # Phase 2: More encouraging uncertainty response
            return (f"I'm not quite sure how to help with that, {self.user_name}. "
                   f"Could you rephrase or give me a bit more detail about what you'd like me to do?")
        else:
            # Try conversation as fallback
            return await self._handle_conversation(text, classification)
    
    def _format_success_response(self, intent: Any, result: Any) -> str:
        """Format successful command execution response"""
        if intent.action == "close_app":
            return f"{intent.target} has been closed, {self.user_name}."
        elif intent.action == "open_app":
            return f"I've opened {intent.target} for you, {self.user_name}."
        elif intent.action == "switch_app":
            return f"Switched to {intent.target}, {self.user_name}."
        elif intent.action in ["describe_screen", "analyze_window", "check_screen"]:
            # For vision commands, return the actual analysis result
            if hasattr(result, 'message') and result.message:
                return result.message
            else:
                return f"I've analyzed your screen, {self.user_name}."
        elif intent.action == "check_weather_app" or (hasattr(intent, 'raw_command') and 'weather' in intent.raw_command.lower()):
            # For weather commands, return the actual weather information
            if hasattr(result, 'message') and result.message:
                return result.message
            else:
                return f"I've checked the weather for you, {self.user_name}."
        else:
            # For any other command with a message, return it
            if hasattr(result, 'message') and result.message and not result.message.startswith("Command executed"):
                return result.message
            else:
                return f"Command executed successfully, {self.user_name}."
    
    def _record_command(self, text: str, handler: str, 
                       classification: Dict[str, Any], response: str):
        """Record command for learning and analysis"""
        record = {
            'timestamp': datetime.now().isoformat(),
            'command': text,
            'handler': handler,
            'classification': classification,
            'response_preview': response[:100] + '...' if len(response) > 100 else response
        }
        
        self.command_history.append(record)
        
        # Limit history size
        if len(self.command_history) > self.max_history:
            self.command_history.pop(0)
    
    async def get_classification_stats(self) -> Dict[str, Any]:
        """Get statistics about command classification"""
        stats = await self.router.classifier.get_stats()
        
        # Add local stats
        handler_counts = {}
        for record in self.command_history:
            handler = record['handler']
            handler_counts[handler] = handler_counts.get(handler, 0) + 1
        
        stats['recent_commands'] = len(self.command_history)
        stats['handler_distribution'] = handler_counts
        
        return stats
    
    async def improve_from_feedback(self, command: str, 
                                  correct_handler: str, 
                                  was_successful: bool):
        """Improve classification based on user feedback"""
        await self.router.provide_feedback(command, correct_handler, was_successful)
        logger.info(f"Learned: '{command}' should use {correct_handler} handler")

"""Agent Bindings — single declarative source for agent ID → executor mapping.

Both Zone 6.12 (AgentRegistry metadata) and RuntimeTaskOrchestrator (live dispatch)
read from the same manifest.  The default manifest ships in-repo; user overrides
merge from ``~/.jarvis/agent_bindings.json`` or ``JARVIS_AGENT_BINDINGS_PATH``.

Each entry:
    {
        "agent_id":      "visual_browser_agent",
        "module":        "backend.neural_mesh.agents.visual_browser_agent",
        "class_name":    "VisualBrowserAgent",
        "agent_type":    "vision",
        "capabilities":  ["visual_browser", "web_browsing", "browser", "browse_and_interact"],
        "backend":       "local",
        "platforms":     ["darwin"],      # optional: sys.platform prefixes it runs on
        "requires":      ["playwright"],  # optional: importable packages it needs
        "route":         "",              # set for JARVIS's own routes (no class)
        "delivers":      "shown",         # what the USER gets: "shown" | "told" | "done" | ""
        "effect":        "acts",          # what it does to the user's world (below)
        "effects":       {},              # per capability, overriding "effect"
    }

``delivers`` is the one fact the Mind decides a request on -- does the user
want something SHOWN (put on their screen: a page, a site's results, an app)
or TOLD (an answer reported back)? Each entry states which it gives, in the
catalogue line, so the choice is made on that and not on a word the request
and a capability name happen to share: "search for dogs on firefox" was
reasoned "SHOWN ... in Firefox" and still routed to web_search_agent, whose
capabilities include "search" and which can only report an answer back.

A ``route`` entry is one of JARVIS's built-in ways of carrying out a request
(``open``: open something for the user; ``look``: answer by looking at the
screen). It sits in the same catalogue as the agents so the Mind chooses
between them on equal terms; without it the Mind mapped "open notepad" onto
the nearest agent capability name.

``effect`` / ``effects`` say what running a capability does to the user's
world, which is what decides how sure JARVIS must be of WHO asked for it by
voice (``backend.core.voice_gate``):

    "none"            nothing personal is read and nothing changes (a public
                      web answer)
    "reads_personal"  the user's own data is read and reported (their mail,
                      their calendar, their screen)
    "acts"            something changes: a message sent, an app opened or
                      closed, a page operated
    "enrolls"         establishes the voiceprint every check compares against

SILENCE IS "acts". The same inversion as ``capability_registry``: a capability
nobody has classified is treated as one that changes something, never as one
that is safe, so a new agent or a user binding that forgets to declare is
checked as strictly as possible instead of waved through. A capability an
agent works out for itself from the user's words (its ``entry``, or its id)
can do anything the agent does, so it takes the strongest of the agent's
effects.
"""
from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import importlib
import importlib.util
import json
import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class AgentBinding:
    """One agent's binding: identity, import spec, and capabilities."""
    agent_id: str
    module: str
    class_name: str
    agent_type: str
    capabilities: Set[str]
    backend: str = "local"
    platforms: List[str] = field(default_factory=list)
    requires: List[str] = field(default_factory=list)
    route: str = ""
    delivers: str = ""   # "shown" | "told" | "done" | "" (internal: none of them)
    # The action that takes a request in the user's own words (the agent
    # works out what to do itself), "" when the agent only takes the
    # capability it was chosen for as its action.
    entry: str = ""
    # What running it does to the user's world (EFFECT_*); "" = undeclared,
    # which counts as EFFECT_ACTS. ``effects`` overrides it per capability.
    effect: str = ""
    effects: Dict[str, str] = field(default_factory=dict)
    # What it does to the DESKTOP (DESKTOP_*), a structural axis apart from
    # ``effect`` (which is about consent): a plan runs a step that reads the
    # screen only after the steps before it that change it, settled
    # (``core.plan_barriers``). "" = undeclared, which counts as
    # DESKTOP_MUTATES; ``desktops`` overrides it per capability.
    desktop: str = ""
    desktops: Dict[str, str] = field(default_factory=dict)
    # It judges what it is about to do itself, through the action gate, with
    # what only it knows (a command, through the command classifier): the
    # task's plan audit (``core.intent_audit``) leaves its steps to it, so the
    # user is never asked twice about one step.
    gates_itself: bool = False
    # The MOST it can do, whatever goal it is given, in the plan audit's
    # vocabulary (``core.intent_audit.EFFECTS``): opening an app or a page
    # can reach no one, delete nothing, spend nothing. A ceiling the audit
    # does not ask about lets its steps run without a judgement (no model
    # call before "open Safari"); "" = no ceiling: judged.
    ceiling: str = ""
    # Its steps open (or find) their app themselves and work in whatever it
    # is showing -- a window, the Open dialog, none: a step of it that
    # follows an open needs nothing more from that open than "the app is
    # ready" (``app_readiness.handoff``: ``hands_can_proceed``).
    opens_its_app: bool = False
    # capability -> its own ceiling, where one binding serves capabilities
    # that can do different amounts (``ceilings`` wins over ``ceiling``):
    # remembering a fact writes JARVIS's own memory file and nothing else,
    # while forgetting one deletes something the user asked to keep.
    ceilings: Dict[str, str] = field(default_factory=dict)
    # capability -> the capability it is the FALLBACK of: planned only where
    # that one could not do it (``fallback_of``). Working by sight is the
    # hands' fallback -- a vision-model call per step, where the hands make
    # one fast call a turn.
    fallbacks: Dict[str, str] = field(default_factory=dict)

    def effect_for(self, capability: str) -> str:
        """What running *capability* through this binding does (EFFECT_*).

        A capability declared in ``effects`` has that effect. The entry and
        the agent's own id leave the choice to the agent, so they take the
        strongest effect it declares. Anything else takes the binding's
        ``effect``; silence is EFFECT_ACTS.
        """
        wanted = (capability or "").strip().lower()
        declared = {k.strip().lower(): _known_effect(v) for k, v in self.effects.items()}
        if wanted in declared:
            return declared[wanted]
        default = _known_effect(self.effect)
        if wanted and wanted in {self.entry.strip().lower(), self.agent_id.lower()}:
            return strongest_effect([default, *declared.values()])
        return default

    def desktop_for(self, capability: str) -> str:
        """What running *capability* through this binding does to the
        desktop (DESKTOP_*), declared as :meth:`effect_for` declares effects:
        ``desktops`` per capability, the entry and the agent's id the
        strongest it declares, anything else ``desktop``; silence (or a typo)
        is DESKTOP_MUTATES."""
        wanted = (capability or "").strip().lower()
        declared = {k.strip().lower(): _known_desktop(v) for k, v in self.desktops.items()}
        if wanted in declared:
            return declared[wanted]
        default = _known_desktop(self.desktop)
        if wanted and wanted in {self.entry.strip().lower(), self.agent_id.lower()}:
            return max([default, *declared.values()], key=_DESKTOP_RANK.__getitem__)
        return default

    def platform_reason(self) -> str:
        """Why this binding can never serve on this host's platform, ""."""
        if self.platforms and not any(sys.platform.startswith(p) for p in self.platforms):
            return f"runs on {', '.join(self.platforms)}, not {sys.platform}"
        return ""

    def missing_requirements(self) -> List[str]:
        """Packages it needs that are not installed: it is not SET UP here,
        which an install fixes -- unlike a platform it cannot run on."""
        missing = []
        for requirement in self.requires:
            try:
                found = importlib.util.find_spec(requirement) is not None
            except (ImportError, ValueError):  # a dotted name whose parent is absent
                found = False
            if not found:
                missing.append(requirement)
        return missing

    def unavailable_reason(self) -> str:
        """Why this binding cannot serve on this host, "" when it can."""
        platform = self.platform_reason()
        if platform:
            return platform
        missing = self.missing_requirements()
        return f"needs {', '.join(missing)}" if missing else ""

    def describe(self) -> str:
        """First docstring line of what serves it (the class, or a route's module)."""
        target = importlib.import_module(self.module)
        if self.class_name:
            target = getattr(target, self.class_name)
        return next((ln.strip() for ln in (target.__doc__ or "").splitlines() if ln.strip()), "")

    def instantiate(self) -> Any:
        """Import the module and create an instance of class_name."""
        mod = importlib.import_module(self.module)
        cls = getattr(mod, self.class_name)
        return cls()


# ---------------------------------------------------------------------------
# Effects: what a capability does to the user's world (see module docstring)
# ---------------------------------------------------------------------------

EFFECT_NONE = "none"
EFFECT_READS_PERSONAL = "reads_personal"
EFFECT_ACTS = "acts"
EFFECT_ENROLLS = "enrolls"

#: Weakest first. Enrolling changes what every later check compares against,
#: so it ranks with acting -- and loses a tie to it: only a capability that
#: does nothing BUT enrol may be let through before anyone is enrolled.
_EFFECT_RANK = {EFFECT_NONE: 0, EFFECT_READS_PERSONAL: 1, EFFECT_ACTS: 2, EFFECT_ENROLLS: 2}


def _known_effect(value: str) -> str:
    """*value* when it is one of the EFFECT_* names, else EFFECT_ACTS
    (undeclared, or a typo: never read as harmless)."""
    effect = (value or "").strip().lower()
    return effect if effect in _EFFECT_RANK else EFFECT_ACTS


# ---------------------------------------------------------------------------
# Desktop effects: what a capability does to the screen (structural)
# ---------------------------------------------------------------------------

DESKTOP_PURE = "pure"           # computes, or works off the screen: runs beside anything
DESKTOP_READS = "reads"         # looks at what the screen shows: after the changes before it
DESKTOP_MUTATES = "mutates"     # changes what the screen shows: one at a time, in plan order

_DESKTOP_RANK = {DESKTOP_PURE: 0, DESKTOP_READS: 1, DESKTOP_MUTATES: 2}


def _known_desktop(value: str) -> str:
    """*value* when it is one of the DESKTOP_* names, else DESKTOP_MUTATES
    (undeclared, or a typo: never read as leaving the screen alone)."""
    desktop = (value or "").strip().lower()
    return desktop if desktop in _DESKTOP_RANK else DESKTOP_MUTATES


def strongest_effect(effects: Any) -> str:
    """The strongest of *effects* (EFFECT_ACTS when there are none)."""
    known = [_known_effect(e) for e in effects or ()]
    if not known:
        return EFFECT_ACTS
    return max(known, key=lambda e: (_EFFECT_RANK[e], e == EFFECT_ACTS))


# ---------------------------------------------------------------------------
# Default manifest (ships with repo — single source of truth)
# ---------------------------------------------------------------------------

_DEFAULT_BINDINGS: List[Dict[str, Any]] = [
    {
        "agent_id": "desktop_open",
        "desktop": "mutates",  # opens an app, a page or a file in sight
        "ceiling": "changes_local",     # opens an app, a page or a file: nothing leaves, nothing is lost
        "module": "backend.core.desktop_open",
        "class_name": "",
        "agent_type": "route",
        "route": "open",
        "delivers": "shown",
        "effect": "acts",
        "capabilities": ["open_for_user"],
    },
    {
        "agent_id": "screen_question",
        "desktop": "reads",  # looks at what the screen shows
        "module": "backend.vision.screen_question",
        "class_name": "",
        "agent_type": "route",
        "route": "look",
        "delivers": "told",
        "effect": "reads_personal",
        # "vision": the label the retired visual monitor agent declared too
        # (Ferrari PR2-8); a request for vision is answered by looking.
        "capabilities": ["look_at_screen", "vision"],
    },
    {
        # Watch an app's window on JARVIS's own display until it shows
        # something (backend.core.ghost_watch.begin: the display attached
        # when it is not, the app placed there -- naming it is the consent --
        # never the user's screens). Replaces the visual monitor agent
        # (Ferrari PR2-8); its labels are kept, each meaning this one action.
        "agent_id": "ghost_watch",
        "desktop": "mutates",  # moves the app's window to JARVIS's display to watch it
        "module": "backend.core.ghost_watch",
        "class_name": "",
        "agent_type": "route",
        "route": "watch",
        "delivers": "told",
        "effect": "acts",
        "platforms": ["darwin"],
        "capabilities": ["watch_and_alert", "watch_multiple", "visual_monitor"],
    },
    {
        # A command run in the background on this Mac, its output read back
        # (backend.core.headless_command). A lookup used to become six
        # screen steps driving Terminal by sight (2026-11-11).
        "agent_id": "terminal_command",
        "desktop": "pure",  # a headless shell: it refuses anything with a window
        "module": "backend.core.headless_command",
        "class_name": "",
        "agent_type": "route",
        "route": "run_command",
        "delivers": "told",
        "effect": "acts",
        "gates_itself": True,       # the command classifier judges the command it runs
        "capabilities": ["run_command"],
    },
    {
        # Work inside a macOS app through its own controls -- the
        # Accessibility tree, read and acted on in the CGEvent worker
        # (backend.core.app_hands). By sight, a step was tens of seconds and
        # a click went where a vision model guessed.
        "agent_id": "app_hands",
        "desktop": "mutates",  # works in an app's windows
        "module": "backend.core.app_hands",
        "class_name": "",
        "agent_type": "route",
        "route": "operate_app",
        "delivers": "done",
        "effect": "acts",
        "platforms": ["darwin"],
        "opens_its_app": True,          # app_hands opens the app, asks what it shows, and works in that
        "capabilities": ["operate_app"],
    },
    {
        # JARVIS's own display, toward the user: "show me" hands a window JARVIS
        # worked in back to the user's screen (backend.core.ghost_task.show_me
        # -> ghost_placement.hand_back: in proportion, focused, its dialogs with
        # it, the lease released). Without it the brain had only a Space
        # switch for "show me" (2026-11-16) and the lease was never returned.
        "agent_id": "ghost_workspace",
        "desktop": "mutates",  # moves windows between displays
        "module": "backend.core.ghost_task",
        "class_name": "",
        "agent_type": "route",
        "route": "ghost_workspace",
        "delivers": "done",
        "effect": "acts",
        "platforms": ["darwin"],
        "capabilities": ["show_me"],
    },
    {
        # A window to another display -- the user's other screen, or JARVIS's
        # own (backend.core.ghost_placement.to_display: to_ghost / hand_back /
        # a move between the user's displays, one confirmation for each).
        # Without it, 2026-11-24 22:13: "move the TextEdit window to your
        # virtual display" became eight Python/Quartz shell commands, every
        # one failing, until the task's budget ran out.
        "agent_id": "window_placement",
        "desktop": "mutates",  # moves a window
        "module": "backend.core.ghost_placement",
        "class_name": "",
        "agent_type": "route",
        "route": "move_window",
        "delivers": "done",
        "effect": "acts",
        "platforms": ["darwin"],
        "capabilities": ["move_window"],
    },
    {
        # What JARVIS remembers across sessions, on this Mac only
        # (backend.core.voice_memory): facts the user asks it to keep, and
        # every earlier turn. Recalled into each turn by itself; these are the
        # explicit asks.
        "agent_id": "voice_memory",
        "desktop": "pure",  # JARVIS's own memory file
        "module": "backend.core.voice_memory",
        "class_name": "",
        "agent_type": "route",
        "route": "memory",
        "delivers": "told",
        "effect": "acts",
        "effects": {"recall_memory": "reads_personal"},
        # Remembering writes one fact to JARVIS's own memory on this Mac
        # (scrubbed of secrets where it is kept, ``voice_memory.scrub``): it
        # reaches no one, deletes nothing, spends nothing -- so it is not a
        # question of what a model makes of the sentence. 2026-11-23 09:55: a
        # misheard "my test code is ..." was judged "unknown" and JARVIS asked
        # for a spoken approval code to write a note to itself. Forgetting
        # deletes what the user asked to keep: it stays judged.
        "ceilings": {"remember_fact": "changes_local"},
        "capabilities": ["remember_fact", "recall_memory", "forget_fact"],
    },
    {
        "agent_id": "desktop_close",
        "desktop": "mutates",  # closes windows
        "module": "backend.core.desktop_close",
        "class_name": "",
        "agent_type": "route",
        "route": "close",
        "delivers": "done",
        "effect": "acts",
        "capabilities": ["close_for_user"],
    },
    {
        # Quitting is its own act, never what a close does: a close closes
        # windows (2026-11-25: "close Messages, do not quit it" quit it).
        "agent_id": "desktop_quit",
        "desktop": "mutates",  # ends an app
        "module": "backend.core.desktop_close",
        "class_name": "",
        "agent_type": "route",
        "route": "quit",
        "delivers": "done",
        "effect": "acts",
        "capabilities": ["quit_for_user"],
    },
    {
        "agent_id": "voice_enrollment",
        "desktop": "pure",  # the microphone, never the screen
        "module": "backend.voice.voiceprint_enrollment",
        "class_name": "",
        "agent_type": "route",
        "route": "enroll_voice",
        "delivers": "done",
        "effect": "enrolls",
        "capabilities": ["learn_user_voice"],
    },
    {
        "agent_id": "visual_browser_agent",
        "desktop": "mutates",  # drives a browser window
        "module": "backend.neural_mesh.agents.visual_browser_agent",
        "class_name": "VisualBrowserAgent",
        "agent_type": "vision",
        "delivers": "shown",
        "effect": "acts",
        "capabilities": ["visual_browser", "web_browsing", "browser", "browse_and_interact"],
        "requires": ["playwright"],
    },
    {
        "agent_id": "web_search_agent",
        "desktop": "pure",  # the web, off the screen
        "module": "backend.neural_mesh.agents.web_search_agent",
        "class_name": "WebSearchAgent",
        "agent_type": "intelligence",
        "delivers": "told",
        # What it delivers -- researched answers -- not the verb a request
        # uses: tagged "search"/"web_search", it drew every "search for X"
        # (the user asking for a search to be RUN) to a summary.
        "capabilities": ["web_research", "read_web_page"],
        # Public pages, reported back: nothing of the user's is read and
        # nothing changes.
        "effect": "none",
    },
    {
        "agent_id": "native_app_control_agent",
        "desktop": "mutates",  # opens and drives apps
        "module": "backend.neural_mesh.agents.native_app_control_agent",
        "class_name": "NativeAppControlAgent",
        "agent_type": "control",
        "delivers": "shown",
        "capabilities": ["native_app_control", "interact_with_app", "app_control", "open_app"],
        "effect": "acts",
        "platforms": ["darwin"],   # drives apps through osascript
        # By sight is the hands' fallback: only where operate_app could not
        # do it (core.app_readability; voice_deep_brain's step check).
        "fallbacks": {"interact_with_app": "operate_app"},
    },
    {
        "agent_id": "google_workspace_agent",
        "desktop": "pure",  # Google's APIs
        "module": "backend.neural_mesh.agents.google_workspace_agent",
        "class_name": "GoogleWorkspaceAgent",
        "agent_type": "workspace",
        "delivers": "told",
        # Mail and calendars are mail_calendar_agent's (every account, declared
        # actions); this entry keeps Docs, Sheets, contacts and free-form
        # Google Workspace requests.
        "capabilities": ["handle_workspace_query"],
        "effect": "acts",
        "requires": ["googleapiclient", "google_auth_oauthlib"],
        "entry": "handle_workspace_query",
    },
    {
        "agent_id": "mail_calendar_agent",
        "desktop": "mutates",  # the Mac's Mail and Calendar may be started to answer
        "module": "backend.neural_mesh.agents.mail_calendar_agent",
        "class_name": "MailCalendarAgent",
        "agent_type": "workspace",
        "delivers": "told",
        # Google (Gmail, Google Calendar) and the Mac's own accounts
        # (Calendar, Mail) together: core.personal_accounts.
        "capabilities": ["check_calendar", "create_event", "read_email", "send_email", "list_accounts"],
        "effect": "acts",
        "effects": {"read_email": "reads_personal", "check_calendar": "reads_personal",
                    "list_accounts": "reads_personal"},
    },
    {
        "agent_id": "spatial_awareness_agent",
        "desktop": "mutates",  # switches apps, Spaces and windows
        "desktops": {"get_spatial_context": "reads", "get_active_app": "reads"},
        "module": "backend.neural_mesh.agents.spatial_awareness_agent",
        "class_name": "SpatialAwarenessAgent",
        "agent_type": "awareness",
        # Its executable actions are the ones the agent declares
        # (@agent_action); "switch_space" / "get_active_app" are labels the
        # Mind routes by, which name none of them.
        "capabilities": ["get_spatial_context", "switch_space", "get_active_app",
                         "switch_to_app", "find_window", "get_app_locations"],
        "effect": "acts",
        "effects": {"get_spatial_context": "reads_personal", "get_active_app": "reads_personal"},
        "ceiling": "changes_local",     # switches apps, Spaces and windows: nothing leaves, nothing is lost
    },
    {
        "agent_id": "predictive_planning_agent",
        "desktop": "pure",  # plans
        "module": "backend.neural_mesh.agents.predictive_planning_agent",
        "class_name": "PredictivePlanningAgent",
        "agent_type": "intelligence",
        "capabilities": ["expand_intent", "detect_intent", "predict_tasks", "proactive_planning"],
    },
    {
        "agent_id": "execution_tier_router",
        "desktop": "pure",  # routes
        "module": "backend.neural_mesh.agents.execution_tier_router",
        "class_name": "ExecutionTierRouter",
        "agent_type": "intelligence",
        "capabilities": ["decide_tier", "tier_routing"],
    },
    {
        "agent_id": "coordinator_agent",
        "desktop": "pure",  # delegates
        "module": "backend.neural_mesh.orchestration.coordinator_agent",
        "class_name": "CoordinatorAgent",
        "agent_type": "coordination",
        "capabilities": ["coordinate", "delegate_tasks", "balance_load"],
    },
    {
        "agent_id": "goal_inference_agent",
        "desktop": "pure",  # classifies
        "module": "backend.neural_mesh.agents.goal_inference_agent",
        "class_name": "GoalInferenceAgent",
        "agent_type": "intelligence",
        "capabilities": ["infer_goal", "classify_intent", "predict_next_goal"],
    },
    {
        "agent_id": "memory_agent",
        "desktop": "pure",  # memory stores
        "module": "backend.neural_mesh.agents.memory_agent",
        "class_name": "MemoryAgent",
        "agent_type": "memory",
        "capabilities": ["store_memory", "retrieve_memory", "find_similar", "knowledge_retrieval"],
    },
    {
        "agent_id": "context_tracker_agent",
        "desktop": "pure",  # its own record
        "module": "backend.neural_mesh.agents.context_tracker_agent",
        "class_name": "ContextTrackerAgent",
        "agent_type": "context",
        "capabilities": ["track_context", "get_context", "get_history", "analyze_patterns"],
    },
    {
        "agent_id": "health_monitor_agent",
        "desktop": "pure",  # process health
        "module": "backend.neural_mesh.agents.health_monitor_agent",
        "class_name": "HealthMonitorAgent",
        "agent_type": "monitoring",
        "capabilities": ["check_health", "get_metrics", "self_heal"],
    },
    {
        "agent_id": "error_analyzer_agent",
        "desktop": "pure",  # analyses errors
        "module": "backend.neural_mesh.agents.error_analyzer_agent",
        "class_name": "ErrorAnalyzerAgent",
        "agent_type": "analysis",
        "capabilities": ["analyze_error", "find_similar", "suggest_fix"],
    },
    {
        "agent_id": "pattern_recognition_agent",
        "desktop": "pure",  # analyses events
        "module": "backend.neural_mesh.agents.pattern_recognition_agent",
        "class_name": "PatternRecognitionAgent",
        "agent_type": "analysis",
        "capabilities": ["detect_patterns", "find_anomalies", "predict_next", "correlate_events"],
    },
    {
        "agent_id": "app_inventory_service",
        "desktop": "pure",  # lists installed and running apps
        "module": "backend.neural_mesh.agents.app_inventory_service",
        "class_name": "AppInventoryService",
        "agent_type": "intelligence",
        "effect": "none",               # whether an app is installed or running: it changes nothing
        "capabilities": ["app_inventory", "check_app", "scan_installed", "is_running"],
    },
]


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------

def _user_overrides_path() -> Path:
    env = os.getenv("JARVIS_AGENT_BINDINGS_PATH")
    if env:
        return Path(env)
    return _state_dirs().data_dir / "agent_bindings.json"


def load_bindings() -> Dict[str, AgentBinding]:
    """Load agent bindings: defaults merged with user overrides.

    User file is optional; if it exists, entries with matching ``agent_id``
    override defaults field-by-field.
    """
    # Start with defaults
    raw: Dict[str, Dict[str, Any]] = {
        entry["agent_id"]: dict(entry) for entry in _DEFAULT_BINDINGS
    }

    # Merge user overrides
    user_path = _user_overrides_path()
    if user_path.is_file():
        try:
            with open(user_path, "r") as f:
                user_entries = json.load(f)
            if isinstance(user_entries, list):
                for entry in user_entries:
                    aid = entry.get("agent_id")
                    if aid:
                        raw.setdefault(aid, {}).update(entry)
                logger.info("[AgentBindings] Merged %d user overrides from %s", len(user_entries), user_path)
        except Exception as exc:
            logger.warning("[AgentBindings] Failed to load user overrides from %s: %s", user_path, exc)

    # Convert to AgentBinding objects
    bindings: Dict[str, AgentBinding] = {}
    for aid, entry in raw.items():
        try:
            bindings[aid] = AgentBinding(
                agent_id=aid,
                module=entry["module"],
                class_name=entry.get("class_name", ""),
                agent_type=entry.get("agent_type", "general"),
                capabilities=set(entry.get("capabilities", [])),
                backend=entry.get("backend", "local"),
                platforms=list(entry.get("platforms", [])),
                requires=list(entry.get("requires", [])),
                route=entry.get("route", ""),
                delivers=str(entry.get("delivers", "") or "").strip().lower(),
                entry=str(entry.get("entry", "") or "").strip(),
                effect=str(entry.get("effect", "") or "").strip().lower(),
                gates_itself=bool(entry.get("gates_itself", False)),
                ceiling=str(entry.get("ceiling", "") or "").strip().lower(),
                ceilings={str(k).strip().lower(): str(v).strip().lower()
                          for k, v in dict(entry.get("ceilings") or {}).items()},
                opens_its_app=bool(entry.get("opens_its_app", False)),
                fallbacks={str(k).strip().lower(): str(v).strip().lower()
                           for k, v in dict(entry.get("fallbacks") or {}).items()},
                effects={str(k): str(v) for k, v in dict(entry.get("effects") or {}).items()},
                desktop=str(entry.get("desktop", "") or "").strip().lower(),
                desktops={str(k): str(v) for k, v in dict(entry.get("desktops") or {}).items()},
            )
        except KeyError as exc:
            logger.warning("[AgentBindings] Skipping %s: missing field %s", aid, exc)

    logger.info("[AgentBindings] Loaded %d agent bindings", len(bindings))
    return bindings


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

_bindings: Optional[Dict[str, AgentBinding]] = None


def get_agent_bindings() -> Dict[str, AgentBinding]:
    """Get the singleton agent bindings (loaded on first call)."""
    global _bindings
    if _bindings is None:
        _bindings = load_bindings()
    return _bindings


def binding_for_capability(capability: str) -> Optional[AgentBinding]:
    """The binding that declares *capability* and can serve on this host.

    Callers route by what a binding can do, never by its name, so a user
    override that rebinds a capability to another agent is honoured.
    """
    wanted = (capability or "").strip().lower()
    if not wanted:
        return None
    for binding in get_agent_bindings().values():
        # The catalogue shows each entry's id and its capabilities; the Mind
        # names either ("web_search_agent" as often as "web_research").
        names = {c.lower() for c in binding.capabilities} | {binding.agent_id.lower()}
        # A binding that is only not SET UP still serves the request: its
        # dispatch says exactly what it needs, where routing it elsewhere
        # had a model invent an answer ("I don't have access to your Gmail").
        if wanted in names and not binding.platform_reason():
            return binding
    return None


def agent_for_capability(capability: str) -> Optional[str]:
    """The agent_id of the available AGENT (not a route) declaring *capability*."""
    binding = binding_for_capability(capability)
    return binding.agent_id if binding is not None and not binding.route else None


def delivery_of(capability: str) -> str:
    """What the binding serving *capability* gives the user ("shown", "told",
    "done"), "" when unknown."""
    binding = binding_for_capability(capability)
    return binding.delivers if binding is not None else ""


def effect_of(capability: str) -> str:
    """What running *capability* does to the user's world (EFFECT_*).

    The binding that would serve it answers (``AgentBinding.effect_for``);
    a capability no binding declares -- one JARVIS lacks, or "" -- is
    EFFECT_ACTS: whatever would end up handling it is unclassified.
    """
    binding = binding_for_capability(capability)
    return binding.effect_for(capability) if binding is not None else EFFECT_ACTS


def desktop_effect_of(capability: str) -> str:
    """What running *capability* does to the desktop (DESKTOP_*): its
    binding's declaration (``AgentBinding.desktop_for``); a capability no
    binding declares is DESKTOP_MUTATES -- unknown work is never run beside
    a look at the screen."""
    binding = binding_for_capability(capability)
    return binding.desktop_for(capability) if binding is not None else DESKTOP_MUTATES


def gates_itself(capability: str) -> bool:
    """Whether the binding serving *capability* judges its own actions
    through the action gate (``AgentBinding.gates_itself``). A capability no
    binding declares does not."""
    binding = binding_for_capability(capability)
    return bool(binding is not None and binding.gates_itself)


def opens_its_app(capability: str) -> bool:
    """Does *capability* open its app itself and work in whatever it shows
    (``AgentBinding.opens_its_app``)?"""
    binding = binding_for_capability(capability)
    return bool(binding is not None and binding.opens_its_app)


def ceiling_of(capability: str) -> str:
    """The most *capability* can do: its own entry in the binding's
    ``ceilings``, else the binding's ``ceiling``; "" when the binding serving
    it declares none -- or no binding serves it."""
    binding = binding_for_capability(capability)
    if binding is None:
        return ""
    return binding.ceilings.get((capability or "").strip().lower(), binding.ceiling)


def fallback_of(capability: str) -> str:
    """The capability *capability* is the fallback of ("" when it is none's):
    it is planned only where that one could not do the work."""
    binding = binding_for_capability(capability)
    wanted = (capability or "").strip().lower()
    return binding.fallbacks.get(wanted, "") if binding is not None else ""


def effect_of_route(route: str) -> str:
    """What JARVIS's own *route* ("look", "open", ...) does (EFFECT_*)."""
    for binding in get_agent_bindings().values():
        if binding.route and binding.route == route:
            return binding.effect_for(next(iter(sorted(binding.capabilities)), binding.agent_id))
    return EFFECT_ACTS


def route_delivering(delivery: str) -> str:
    """A capability of JARVIS's own available route that gives *delivery*
    ("shown" -> the open route, "done" -> close), "" when there is none."""
    for binding in get_agent_bindings().values():
        if binding.route and binding.delivers == delivery and not binding.unavailable_reason():
            return next(iter(sorted(binding.capabilities)), binding.agent_id)
    return ""


def route_for_capability(capability: str) -> str:
    """The built-in route ("open", "look") serving *capability*, else ""."""
    binding = binding_for_capability(capability)
    return binding.route if binding is not None else ""


_catalogue: Optional[str] = None

# How a delivery reads in the catalogue: the words the classifier reasons in.
_DELIVERY_PHRASE = {
    "shown": "SHOWN: puts it on the user's screen",
    "told": "TOLD: reports an answer back, shows nothing",
    "done": "DONE: does it on the user's desktop (nothing new to show or tell)",
}


def capability_catalogue() -> str:
    """What each dispatchable agent does, for the Mind to choose from.

    One line per binding: ``agent_id — <its own docstring summary>
    [capabilities]``. Descriptions come from the agent classes themselves, so
    a user binding or a synthesized agent describes itself. A binding whose
    class cannot be imported cannot be dispatched and is not offered.
    Cached per bindings load (imports are not free); call from a thread.
    """
    global _catalogue
    if _catalogue is None:
        lines: List[str] = []
        for agent_id, binding in get_agent_bindings().items():
            why = binding.platform_reason()
            if why:
                logger.debug("[AgentBindings] %s not offered: %s", agent_id, why)
                continue
            missing = binding.missing_requirements()
            try:
                summary = binding.describe()
            except Exception as exc:  # noqa: BLE001 -- unimportable = undispatchable
                if not missing:
                    logger.debug("[AgentBindings] %s not offered: %s", agent_id, exc)
                    continue
                summary = agent_id.replace("_", " ")
            gives = _DELIVERY_PHRASE.get(binding.delivers, "")
            # Offered when only not set up: the request reaches it, and its
            # dispatch says what to install, instead of going elsewhere.
            setup = f" (not set up on this host: needs {', '.join(missing)})" if missing else ""
            lines.append(f"- {agent_id} — {summary}{setup} [{', '.join(sorted(binding.capabilities))}]"
                         + (f" -> {gives}" if gives else ""))
        _catalogue = "\n".join(lines)
    return _catalogue


# ---------------------------------------------------------------------------
# What each binding can carry out: its executor's declared action contracts
# (backend.core.action_contract) -- the ONE description the
# planner's catalogue, the dispatch payload and pre-dispatch validation all
# read. A binding's ``capabilities`` stay the labels the Mind routes BY; the
# contracts are what can actually RUN.
# ---------------------------------------------------------------------------

_contracts: Dict[str, Dict[str, Any]] = {}


def _route_executor() -> Any:
    """What carries out JARVIS's own routes (open, look, close): the task
    orchestrator, whose route handlers declare their contracts."""
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator
    return RuntimeTaskOrchestrator


def binding_contracts(binding: AgentBinding) -> Dict[str, Any]:
    """The actions *binding*'s executor declares, by name ({} when it declares
    none -- an undeclared agent -- or cannot be imported here). Cached per
    bindings load; imports the executor (call from a thread when cold)."""
    cached = _contracts.get(binding.agent_id)
    if cached is not None:
        return cached
    from backend.core.action_contract import declared_actions

    declared: Dict[str, Any] = {}
    try:
        if binding.route:
            labels = {c.lower() for c in binding.capabilities}
            declared = {n: c for n, c in declared_actions(_route_executor()).items() if n in labels}
        elif binding.class_name:
            declared = declared_actions(getattr(importlib.import_module(binding.module),
                                                binding.class_name))
    except Exception as exc:  # noqa: BLE001 -- unimportable: nothing declared here
        logger.debug("[AgentBindings] %s declares nothing here: %s", binding.agent_id, exc)
    _contracts[binding.agent_id] = declared
    return declared


@dataclass(frozen=True)
class ResolvedAction:
    """What a capability name runs: the binding serving it and the contract
    of the action it means (None when it names none of them)."""
    binding: Optional[AgentBinding]
    contract: Any = None
    declared: Dict[str, Any] = field(default_factory=dict)

    @property
    def legacy(self) -> bool:
        """The serving agent declares no actions and has no entry: its label
        is sent as the action, unchecked (as before contracts existed)."""
        return self.binding is not None and not self.declared and not self.binding.entry

    def correction(self, capability: str) -> Dict[str, Any]:
        """Why *capability* names no action, and what does, for a planner."""
        if self.binding is None:
            return {"capability": capability, "problem": "no agent or route serves it here"}
        return {"capability": capability,
                "problem": f"'{capability}' is a label of {self.binding.agent_id}, not one of its actions",
                "actions": [c.describe() for _, c in sorted(self.declared.items())]}


def resolve_action(capability: str) -> ResolvedAction:
    """The contract *capability* runs: the declared action of that name; else
    the binding's entry (it takes the request in the user's words); else the
    binding's only declared action (a label of an agent that does one thing
    can mean only that); else the only one of its actions that can run on
    the request alone -- no argument required but the request itself (a
    route named by its AGENT, "web_search_agent", means its web_research:
    read_web_page needs an address the request does not give, 2026-11-11);
    else none -- the label is ambiguous, and nothing runs on a guess."""
    from backend.core.action_contract import entry_contract

    binding = binding_for_capability(capability)
    if binding is None:
        return ResolvedAction(None)
    wanted = (capability or "").strip().lower()
    declared = binding_contracts(binding)
    if wanted in declared:
        return ResolvedAction(binding, declared[wanted], declared)
    if binding.entry:
        return ResolvedAction(binding, entry_contract(binding.entry), declared)
    if len(declared) == 1:
        return ResolvedAction(binding, next(iter(declared.values())), declared)
    from backend.core.action_contract import GOAL
    on_request_alone = [c for c in declared.values()
                        if not (set(c.requires) - {GOAL}) and not c.one_of]
    if len(on_request_alone) == 1:
        return ResolvedAction(binding, on_request_alone[0], declared)
    return ResolvedAction(binding, None, declared)


def _summary_if_offered(binding: AgentBinding) -> Optional[str]:
    """Its description when it can be offered here (the same rule as
    ``capability_catalogue``), None when it cannot: not on this platform, or
    unimportable for any reason other than a missing requirement."""
    if binding.platform_reason():
        return None
    try:
        return binding.describe()
    except Exception:  # noqa: BLE001 -- unimportable = undispatchable
        return binding.agent_id.replace("_", " ") if binding.missing_requirements() else None


def plannable_actions() -> Dict[str, str]:
    """Each name a planner may give a step, mapped to the agent or route that
    runs it here: a binding's DECLARED actions when it declares them (never
    its labels -- "open_app" named no action of the app agent and cost a
    round each time it was planned); an entry agent's labels and id (its
    entry takes any of them). An agent that declares neither offers nothing
    to plan: its labels name no action with known arguments, so a step for
    one was a guess sent as its goal -- and nine such agents (the tier
    router, intent classifiers, health and pattern monitors) were a third of
    the planner's catalogue, every call (2026-11-13). Learning the user's
    voice is never plannable: it needs the user's audio, which never leaves
    the machine."""
    out: Dict[str, str] = {}
    for agent_id, binding in get_agent_bindings().items():
        if _summary_if_offered(binding) is None:
            continue
        declared = binding_contracts(binding)
        if declared:
            names = set(declared)
        elif binding.entry:
            names = {c.lower() for c in binding.capabilities} | {agent_id.lower()}
        else:
            continue
        for name in sorted(names):
            if binding.effect_for(name) == EFFECT_ENROLLS:
                continue
            serving = binding_for_capability(name)
            if serving is None or serving.agent_id != agent_id:
                continue  # the name routes elsewhere: planning it here would lie
            out.setdefault(name, agent_id)
    return out


def _action_line(name: str, resolved: ResolvedAction, *, with_args: bool = True) -> str:
    contract = resolved.contract
    if contract is None:
        return f"    {name}: its arguments are not declared; the step's goal is sent as it is"
    if getattr(contract, "entry", False):
        return (f"    {name}: takes the request in the user's own words (the step's goal); "
                "no args")
    schema = contract.schema()
    line = f"    {name}: {contract.summary}".rstrip()
    if with_args:
        line += f"\n      args: {json.dumps(schema, ensure_ascii=False, sort_keys=True)}"
    if contract.returns:
        line += f"\n      returns: {contract.returns}"
    return line


def planning_catalogue(allowed: Dict[str, str], *, with_args: bool = True) -> str:
    """The planner's catalogue, derived from the same contracts dispatch uses:
    per agent its own description, then each plannable action with the exact
    JSON schema of its ``args`` and what it returns. *with_args* False leaves
    the schemas out, for a planner whose tool already carries each one (the
    typed step schema): sent twice, they were a quarter of the catalogue.
    Call from a thread."""
    lines: List[str] = []
    bindings = get_agent_bindings()
    for agent_id, binding in bindings.items():
        names = sorted(n for n, a in allowed.items() if a == agent_id)
        if not names:
            continue
        summary = _summary_if_offered(binding)
        if summary is None:
            continue
        missing = binding.missing_requirements()
        gives = _DELIVERY_PHRASE.get(binding.delivers, "")
        setup = f" (not set up on this host: needs {', '.join(missing)})" if missing else ""
        lines.append(f"- {agent_id} — {summary}{setup}" + (f" -> {gives}" if gives else ""))
        lines.extend(_action_line(n, resolve_action(n), with_args=with_args) for n in names)
    return "\n".join(lines)


def action_arg_schemas(allowed: Dict[str, str]) -> Dict[str, Optional[Dict[str, Any]]]:
    """Each plannable action's ``args`` JSON schema, from its declared
    contract -- the same one dispatch builds the payload from and
    ``ActionContract.problems`` validates against: an entry agent takes no
    args (an empty object); an undeclared agent's are unknown (None: its
    goal is sent as it is). Call from a thread."""
    out: Dict[str, Optional[Dict[str, Any]]] = {}
    for name in allowed:
        contract = resolve_action(name).contract
        if contract is None:
            out[name] = None
        elif getattr(contract, "entry", False):
            out[name] = {"type": "object", "properties": {}, "additionalProperties": False}
        else:
            out[name] = contract.schema()
    return out


REFLEX_ENV = "JARVIS_FAST_BRAIN_ACTIONS"


def reflex_actions(allowed: Dict[str, str]) -> Dict[str, Any]:
    """The plannable actions declared ``reflex`` (``ActionContract.reflex``),
    by name -> contract: what the conversational brain may run itself.
    ``JARVIS_FAST_BRAIN_ACTIONS`` narrows it to the names it lists ("none":
    no action; unset: every declared reflex) -- it can never add one that is
    not declared. Call from a thread (imports the agents)."""
    raw = (os.environ.get(REFLEX_ENV) or "").strip().lower()
    wanted = None if not raw else {n.strip() for n in raw.split(",") if n.strip()}
    out: Dict[str, Any] = {}
    for name in sorted(allowed):
        contract = resolve_action(name).contract
        if contract is None or not getattr(contract, "reflex", False) or getattr(contract, "entry", False):
            continue
        if wanted is not None and name not in wanted:
            continue
        out[name] = contract
    return out


def abilities_text(allowed: Dict[str, str]) -> str:
    """What can be done through the planner, one line per distinct ability,
    in each action's own declared words (its contract's summary; an
    undeclared agent's own description) -- for the conversational brain to
    know what it may hand over, from the same declarations the planner runs.
    Call from a thread."""
    lines: List[str] = []
    for name in sorted(allowed):
        resolved = resolve_action(name)
        words = getattr(resolved.contract, "summary", "") or ""
        if not words and resolved.binding is not None:
            words = _summary_if_offered(resolved.binding) or ""
        words = (words or name.replace("_", " ")).strip().rstrip(".")
        line = f"- {words}."
        if line not in lines:
            lines.append(line)
    return "\n".join(lines)


def reload_bindings() -> Dict[str, AgentBinding]:
    """Force-reload bindings (e.g. after user edits the JSON)."""
    global _bindings, _catalogue
    _bindings = load_bindings()
    _catalogue = None
    _contracts.clear()
    return _bindings

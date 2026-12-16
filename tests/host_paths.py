"""Host-specific paths in the code, counted per file -- the ratchet's instrument.

docs/architecture/desktop_distribution.md §6.5. A downloadable JARVIS cannot
carry its author's machine:
- a home-anchored ``.jarvis`` (``Path.home() / ".jarvis"``, ``"~/.jarvis"``);
- a user's home (``/Users/<name>/``, ``/home/<name>/``);
- a package manager's prefix (``/opt/homebrew``, ``/usr/local/``);
- a signing Team ID;
- a repo-relative ``.jarvis`` outside O+V, whose checkout state is the
  developer profile's own;
- O+V itself: the desktop engine (:data:`ENGINE`) ships to consumers and O+V
  does not (D2), so the engine may not import O+V, and O+V may import only
  what it has been allowed to read of the engine. Both are fenced by file and
  exact count (:data:`ENGINE_OV_IMPORTS`, :data:`OV_ENGINE_READS`), toward
  zero, and a new edge fails.

Where a folder belongs is ``backend.core.state_dirs``'s answer.

Python files are read as code, not text (``ast``): docstrings and comments
never count, so explaining the rule never breaks it. Every other kind of
tracked file is read as text.

``tests/test_host_paths.py`` holds the counts to a committed baseline
(``tests/host_paths_baseline.json``) that can only go down. This module is
also its tool, and the tool cannot raise a count:

    python -m tests.host_paths --report     every count, by kind
    python -m tests.host_paths --tighten    lower the baseline to what is left
    python -m tests.host_paths --audit      every reference to a tombstone, docs included

Out of scope: ``tests/`` and ``docs/`` (fixtures and prose may name paths).

Tombstones (:data:`TOMBSTONES`) are the other ratchet here, a hard zero with
no baseline: a module, script or name that was deleted (Ferrari PR 2) can
never come back -- not as an import, not as a path string (a spawn by file
name: the frame server was started by ``os.path.join(here,
"frame_server.py")``, which no import graph sees), not as a registry entry
(a module named in a string: importlib, lazy-import tables, agent registries,
the root conftest's ``_UNSAFE_AT_IMPORT``), not as an attribute. Their scope
is wider than the paths': every tracked code and configuration file,
``tests/`` included, ``docs/`` (prose, history) not; the only files allowed
to name a tombstone are the guards that forbid it (:data:`TOMBSTONE_GUARDS`).
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple, cast

ROOT = Path(__file__).resolve().parents[1]
BASELINE = Path(__file__).with_name("host_paths_baseline.json")

KINDS = {
    "home_jarvis": "a home-anchored .jarvis (Path.home() / '.jarvis', '~/.jarvis', $HOME/.jarvis)",
    "repo_jarvis": "a repo-relative .jarvis outside O+V (backend/core/ouroboros)",
    "user_home": "a user's home folder (/Users/<name>/, /home/<name>/)",
    "homebrew": "a package manager's prefix (/opt/homebrew, /usr/local/{Cellar,Homebrew,opt,Caskroom}) -- never fenced",
    "system_prefix": "/usr/local as an install destination, outside the fenced SYSTEM_SITES",
    "team_id": "a signing Team ID (DEVELOPMENT_TEAM / DevelopmentTeam = <10 characters>)",
    "engine_ov_import": "the desktop engine (ENGINE) importing O+V, or naming an O+V module, outside ENGINE_OV_IMPORTS",
    "ov_engine_import": "O+V importing the desktop engine (ENGINE) outside OV_ENGINE_READS",
}

#: O+V keeps checkout-scoped state in the repo's .jarvis by design (the
#: developer profile's workspace; desktop_distribution.md D2, §4.1).
_OV_PREFIX = "backend/core/ouroboros/"
_OUT_OF_SCOPE = ("tests/", "docs/")
#: The one module whose job is to name where JARVIS's folders are -- the
#: legacy single-folder root included. Every other module asks it.
AUTHORITY = {"backend/core/state_dirs.py": "names the legacy root ~/.jarvis, the one place it is named"}
#: Records, never run: files O+V's cleanup invariants require to stay exactly
#: where they are, as the record of what was removed
#: (``cleanup_invariants._EXPECTED_ARCHIVE_PATHS``; the orchestrator's symbols
#: are read from it to prove the old code has not come back). Rewriting their
#: paths would falsify the record and give dead code a dependency, so each is
#: fenced BY PATH -- never the folder. tests/test_host_paths.py holds the fence:
#: every fenced file is one O+V still requires, nothing live imports from
#: ``archive/``, and packaging leaves ``archive/`` out.
ARCHIVED_RECORDS = {
    "archive/legacy/graduation_orchestrator_2026_04_06.py": "O+V's record of the removed graduation orchestrator",
    "archive/legacy/graduation_tracker_2026_04_06.py": "O+V's record of the removed graduation tracker",
}
#: Files that RECOGNISE the developer workspace by its literal name and store
#: nothing, which cannot ask ``backend.core.state_dirs.WORKSPACE_NAME``. Fenced
#: by file AND exact count, with why; tests/test_host_paths.py holds the count
#: tight, so a new literal in either file, or a removed one, fails until its
#: entry changes in the same commit.
WORKSPACE_RECOGNISERS = {
    ".github/scripts/scan_secrets.py": (1, "the pre-push secret gate runs this scanner from a snapshot of the "
                                           "pushed commits with no backend/ to import; it skips the workspace by name"),
    "backend/core/resilience/file_watch_guard.py": (4, "the file-watch excludes, which O+V's slice-12I tests pin "
                                                       "as literals (tests/governance/test_slice12i_filewatchguard_exclusions.py)"),
}
#: The /usr/local sites that are not a host leak, each fenced by file AND
#: literal AND exact count, with why. /usr/local is also where Intel Homebrew
#: lives, so its own folders (Cellar, Homebrew, opt, Caskroom) and /opt/homebrew
#: are the ``homebrew`` kind, which nothing can fence. What is left of /usr/local
#: is the OS's prefix for system-wide software: legitimate only as one of these.
#: tests/test_host_paths.py holds the fence tight: each entry's literal occurs in
#: its file exactly ``count`` times, so moving or deleting a site fails until
#: its entry changes in the same commit.
@dataclass(frozen=True)
class SystemSite:
    path: str
    literal: str
    count: int
    category: str
    why: str


SYSTEM_SITE_CATEGORIES = {
    "install-prefix-authority": "the one place the OS's system prefix is written; installers and generated "
                                "service units take it from here (backend.core.host_tools.system_prefix)",
    "security-root": "a fixed, root-owned location that no environment may move: a privilege boundary",
    "vendor-driver-folder": "a driver vendor's documented install folder, searched after PATH and stated installs",
    "voice-unlock-retained": "voice-unlock code kept under the operator's never-delete rule and excluded from "
                             "consumer builds (desktop_distribution.md D8)",
    "audit-scan-root": "a read-only security audit's list of every standard place software is installed; it may "
                       "not start Python, so it cannot ask host_tools",
}

SYSTEM_SITES = (
    SystemSite("backend/core/host_tools.py", "/usr/local", 1, "install-prefix-authority",
               "DEFAULT_SYSTEM_PREFIX: macOS's and the Linux FHS's prefix for locally installed software; "
               "JARVIS_SYSTEM_PREFIX overrides it"),
    SystemSite("backend/voice_unlock/authplugin/install/common.sh", "/usr/local/libexec", 1, "security-root",
               "JARVIS_SECURE_LIBEXEC: the broker, the grant helper and the recovery tools live here, "
               "root-owned and checked by jarvis_root_only; no variable moves it"),
    SystemSite("backend/voice_unlock/grant_bridge.py", "/usr/local/libexec/jarvis-unlock-grant", 1, "security-root",
               "GRANT_HELPER_PATH: the binary that mints unlock grants, run only from root's install "
               "(tests/security/test_grant_bridge.py holds it to common.sh)"),
    SystemSite("backend/voice_unlock/objc/com.jarvis.voiceunlock.plist", "/usr/local/bin/JARVISVoiceUnlockDaemon",
               1, "security-root",
               "a root LaunchDaemon's program, installed by objc/Makefile as root"),
    SystemSite("backend/voice_unlock/objc/com.jarvis.voiceunlock.plist", "/usr/local/bin", 1, "security-root",
               "a root LaunchDaemon's PATH: fixed system folders, never a user's PATH"),
    SystemSite("backend/voice_unlock/jarvis-voice-unlock.service", "/usr/local/bin", 1, "voice-unlock-retained",
               "a systemd unit nothing installs (it names macOS paths); kept by the voice-unlock rule"),
    SystemSite("backend/core/ouroboros/governance/compute_topology.py", "/usr/local/bin", 1, "vendor-driver-folder",
               "where Linux driver packages put nvidia-smi; searched after PATH and CUDA_HOME/CUDA_PATH"),
    SystemSite("backend/core/ouroboros/governance/compute_topology.py", "/usr/local/nvidia/bin", 1,
               "vendor-driver-folder",
               "NVIDIA's container-runtime driver folder; searched after PATH and CUDA_HOME/CUDA_PATH"),
    SystemSite("scripts/security/audit_litellm_compromise.sh", "/usr/local", 1, "audit-scan-root",
               "the PyPI-compromise audit scans /usr/local among the standard roots; it never starts Python "
               "(a planted .pth would run), and AUDIT_ROOTS overrides the list"),
)

#: The desktop engine: what a consumer build carries to see and act on the
#: desktop (docs/architecture/desktop_distribution.md D2: O+V is excluded from
#: consumer artifacts). Globs over repo paths; ``**`` spans folders.
ENGINE = (
    "backend/core/ghost_*.py",
    # The one screen gate (Ferrari PR2-5a): the Mind and the O+V sensor ask it, it asks neither.
    "backend/core/frame_gate.py",
    "backend/vision/**",
    "backend/ghost_hands/**",
    "backend/core/cursor_free.py",
    "backend/core/window_presence.py",
    "backend/core/app_hands.py",
    "backend/core/adaptive_poll.py",
    "backend/core/policy_file.py",
    "backend/core/desktop_truth.py",
)
#: Engine modules that are shared seams: they may not import O+V either, but
#: O+V uses them as everything else does -- the policy file's one reader, the
#: one adaptive wait -- so O+V importing them is not reading the desktop.
SHARED_SEAMS = {
    "backend/core/policy_file.py": "the one reader of brain_selection_policy.yaml, used by every package",
    "backend/core/adaptive_poll.py": "the one adaptive wait (no fixed sleeps), used by every package",
}
#: The engine's hands: what changes the desktop. O+V may never import these,
#: fenced or not -- it may read the desktop, never act on it.
ACTORS = (
    "backend/ghost_hands/**",
    "backend/core/cursor_free.py",
    "backend/core/app_hands.py",
    "backend/core/ghost_placement.py",
    "backend/core/ghost_task.py",
    "backend/core/ghost_mode.py",
)
#: Where O+V's code lives, by module name (``core.ouroboros`` when
#: ``backend/`` is the import root reads as the same, :func:`_absolute`).
_OV_MODULE = "backend.core.ouroboros"

#: The engine's imports of O+V that are still there, each fenced by file AND
#: exact count, with why and the slice that removes it (reports/ferrari-pr2-
#: audit-2026-11-25.md). tests/test_host_paths.py holds every count tight: a
#: new edge, or a removed one, fails until its entry changes in the same
#: commit. The target is none.
ENGINE_OV_IMPORTS = {
}
#: What O+V reads of the engine, each fenced by file AND exact count, with
#: why. O+V may read the desktop, never act on it (no hands, cursor,
#: placement or actuators); the read surface it is meant to use is ghost_sight
#: (PR2-4), and these move onto it.
OV_ENGINE_READS = {
    "backend/core/ouroboros/battle_test/attach_heartbeat.py": (1, "vision.black_box.snapshot: the flight "
                                                                  "recorder's last frames, read for the cockpit"),
    "backend/core/ouroboros/battle_test/cockpit_mount.py": (1, "vision.black_box.snapshot, as attach_heartbeat"),
    "backend/core/ouroboros/governance/providers.py": (1, "frame_gate: O+V's own screen captures (Visual "
                                                          "VERIFY's) cleared by the one screen gate before "
                                                          "they may leave (image_egress); reads no desktop"),
    "backend/core/ouroboros/governance/comms/duplex/cross_space_gaze.py": (1, "vision.cross_space_context: "
                                                                              "which Spaces hold which windows"),
    "backend/core/ouroboros/governance/comms/duplex/semantic_gaze.py": (2, "vision.screen_vision and "
                                                                           "claude_vision_analyzer_main: the "
                                                                           "screen sent to Claude with no "
                                                                           "redactor (PR2-5: through ghost_sight "
                                                                           "and the redactor)"),
    "backend/core/ouroboros/governance/comms/duplex/skylight_spaces.py": (1, "vision.macos_space_detector: the "
                                                                             "Spaces list"),
    "backend/core/ouroboros/governance/intake/sensors/vision_sense.py": (1, "vision.observation_ledger: the "
                                                                          "kernel's observations of its own "
                                                                          "display, structure only, through "
                                                                          "their own reader (Senses -> O+V "
                                                                          "item 7)"),
}

@dataclass(frozen=True)
class Tombstone:
    """What a deletion leaves behind, forbidden: *module* (dotted) is never
    imported nor named in a string; *paths* (repo-relative) never appear in
    a string or a text file, nor their file names; *names* (functions,
    attributes) are never defined, called or read."""
    what: str
    module: str = ""
    paths: Tuple[str, ...] = ()
    names: Tuple[str, ...] = ()


#: Deleted, and kept deleted. One entry per deletion, with the PR that made it.
TOMBSTONES = (
    Tombstone("Ferrari PR2-3: the frame server, a second capture process writing JPEGs to /tmp/claude "
              "(lean_loop's tier 2 starts the in-process stream through VisionActivator instead)",
              module="backend.vision.frame_server", paths=("backend/vision/frame_server.py",),
              names=("_ensure_frame_server", "_try_frame_server_capture", "_frame_server_proc",
                     "_frame_server_ready")),
    Tombstone("Ferrari PR2-3: the frame server's launcher (caffeinate + nohup + a restart loop)",
              paths=("scripts/ferrari.sh",)),
    Tombstone("Senses -> O+V: the legacy VisionSensor polling /tmp/claude/latest_frame.jpg "
              "(vision_sense reads observation_ledger on sense_sensor instead)",
              paths=("backend/core/ouroboros/governance/intake/sensors/vision_sensor.py",),
              names=("VisionSensorStats",)),
    Tombstone("Senses -> O+V: the legacy /vision REPL for VisionSensor (/senses reports sight findings instead)",
              paths=("backend/core/ouroboros/governance/vision_repl.py",),
              names=("register_active_vision_sensor", "get_active_vision_sensor", "handle_vision_status",
                     "handle_vision_resume", "handle_vision_boost", "vision_origin_tag")),
    Tombstone("Senses -> O+V: the legacy VisionSensor Tier-2 VLM adapter "
              "(vision_sense reads deterministic labels only)",
              module="backend.core.ouroboros.governance.vision_vlm_adapter",
              paths=("backend/core/ouroboros/governance/vision_vlm_adapter.py",),
              names=("make_sensor_vlm_fn",)),
    Tombstone("Ferrari PR2-8: the visual monitor agent (v10.6 VMSI 'God Mode'), a second watcher with its own "
              "capture stack (ghost_watch.begin watches on JARVIS's display instead; 'vision' is the screen question)",
              module="backend.neural_mesh.agents.visual_monitor_agent",
              paths=("backend/neural_mesh/agents/visual_monitor_agent.py",),
              names=("VisualMonitorAgent", "get_lazy_visual_monitor_agent", "_get_visual_monitor_agent",
                     "register_capture_metrics_provider")),
    Tombstone("Ferrari PR2-8: the surveillance progress stream, fed only by the visual monitor agent",
              module="backend.core.surveillance_progress_stream",
              paths=("backend/core/surveillance_progress_stream.py",),
              names=("emit_surveillance_progress",)),
    Tombstone("Ferrari PR2-8: the error reporter that diagnosed the visual monitor agent's failures",
              module="backend.voice.intelligent_error_reporter",
              paths=("backend/voice/intelligent_error_reporter.py",),
              names=("IntelligentErrorReporter", "diagnose_surveillance_error")),
)
#: The files that name a tombstone to forbid it, and why. Nothing else may.
TOMBSTONE_GUARDS = {
    "tests/host_paths.py": "the tombstones themselves",
    "tests/test_host_paths.py": "the tombstone ratchet's own tests (fixtures naming each tombstone)",
    "tests/core/test_frame_server_retired.py": "asserts the frame server and its launcher are gone",
    "tests/governance/test_vision_sense.py": "asserts the legacy VisionSensor, /vision REPL and VLM adapter are gone",
    "backend/core/legacy_vision.py": "the runtime canary: watches for each deleted module being loaded again",
    "tests/core/test_watch_begin.py": "asserts the visual monitor agent's binding is gone and its labels mean the watch",
    "tests/core/test_legacy_vision_canary.py": "the runtime canary's tests (a deleted module stood in as loaded)",
}
_TOMBSTONE_OUT_OF_SCOPE = ("docs/",)


def _tombstone_needles(stone: Tombstone) -> Tuple[str, ...]:
    """The strings that name *stone* in text: its module, its paths and
    their file names (a spawn by file name)."""
    found = list(stone.paths) + [Path(p).name for p in stone.paths]
    if stone.module:
        found += [stone.module, stone.module.replace(".", "/")]
    return tuple(dict.fromkeys(found))


def _tombstone_tokens(stone: Tombstone) -> Tuple[str, ...]:
    """Text every way of naming *stone* must contain: its needles, its
    module's leaf (``from backend.vision import frame_server``, a relative
    import, a registry key) and its names. A file containing none of them
    cannot name it, so it is never parsed -- a sound prefilter, not a guess."""
    leaf = stone.module.rpartition(".")[2] if stone.module else ""
    return tuple(t for t in (*_tombstone_needles(stone), leaf, *stone.names) if t)


def _named_in(needle: str, text: str) -> bool:
    """*needle* in *text* as a whole name: not followed by a character that
    would make it another name (``frame_server_utils`` is not
    ``frame_server``); a dot, a colon, a quote or the end may follow."""
    return re.search(re.escape(needle) + r"(?![A-Za-z0-9_])", text) is not None


def _names_module(name: str, module: str) -> bool:
    return bool(module) and (name == module or name.startswith(module + "."))


def tombstone_hits(rel: str, text: str) -> List[Tuple[str, str, int]]:
    """``[(what, how, line)]``: each place *rel* names a tombstone. Python
    is read as code -- imports (``from parent import leaf`` too), string
    constants (importlib and ``__import__`` names, registry tables, paths,
    file names, the module's bare leaf as a registry key, a deleted name as
    ``getattr`` would spell it) and defined, called or read names; docstrings and comments never count. Any other file is
    read as text."""
    hits: List[Tuple[str, str, int]] = []
    stones = tuple(st for st in TOMBSTONES if any(t in text for t in _tombstone_tokens(st)))
    if not stones:
        return hits
    if rel.endswith(".py"):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            tree = None
        if tree is not None:
            prose = _docstring_ids(tree)
            for stone in stones:
                leaf = stone.module.rpartition(".")[2] if stone.module else ""
                needles = _tombstone_needles(stone)
                for node in ast.walk(tree):
                    line = getattr(node, "lineno", 0)
                    if isinstance(node, ast.Import):
                        hits += [(stone.what, f"import {a.name}", line) for a in node.names
                                 if _names_module(a.name, stone.module)]
                    elif isinstance(node, ast.ImportFrom):
                        base = from_module(rel, node)
                        hits += [(stone.what, f"from {base} import {a.name}", line) for a in node.names
                                 if _names_module(base, stone.module)
                                 or _names_module(f"{base}.{a.name}", stone.module)]
                    elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
                        # A string equal to a deleted name is getattr's way back to it.
                        if ((leaf and node.value == leaf) or node.value in stone.names
                                or any(_named_in(n, node.value) for n in needles)):
                            hits.append((stone.what, f"string {node.value[:80]!r}", line))
                    elif isinstance(node, ast.Attribute) and node.attr in stone.names:
                        hits.append((stone.what, f"attribute .{node.attr}", line))
                    elif isinstance(node, ast.Name) and node.id in stone.names:
                        hits.append((stone.what, f"name {node.id}", line))
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in stone.names:
                        hits.append((stone.what, f"def {node.name}", line))
            return hits
    for stone in stones:
        needles = _tombstone_needles(stone)
        for number, line_text in enumerate(text.splitlines(), 1):
            hits += [(stone.what, f"text {n!r}", number) for n in needles if _named_in(n, line_text)][:1]
    return hits


def tombstone_scope(rel: str, *, audit: bool = False) -> bool:
    """Whether *rel* is read for tombstones: code and configuration, tests
    included; ``docs/`` only in an audit; the guards never."""
    if rel in TOMBSTONE_GUARDS:
        return False
    if rel.startswith(_TOMBSTONE_OUT_OF_SCOPE) and not audit:
        return False
    suffix = Path(rel).suffix
    return rel.endswith(".py") or suffix in _TEXT_SUFFIXES or (audit and suffix in {".md", ".html", ".txt"})


def tombstone_report(root: Path = ROOT, files: Optional[Iterable[str]] = None, *,
                     audit: bool = False) -> Dict[str, List[Tuple[str, str, int]]]:
    """``{file: hits}`` over the tracked tree (or *files*). Empty: no
    tombstone has come back."""
    found: Dict[str, List[Tuple[str, str, int]]] = {}
    for rel in sorted(files if files is not None else tracked_files(root)):
        if not tombstone_scope(rel, audit=audit):
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        hits = tombstone_hits(rel, text)
        if hits:
            found[rel] = hits
    return found


_TEXT_SUFFIXES = {".sh", ".bash", ".zsh", ".swift", ".yml", ".yaml", ".json", ".plist", ".pbxproj",
                  ".xcconfig", ".ps1", ".toml", ".cfg", ".ini", ".js", ".mjs", ".ts", ".tsx", ".service"}
_NEEDLES = (".jarvis", "/Users/", "/home/", "/opt/homebrew", "/usr/local", "DEVELOPMENT_TEAM", "DevelopmentTeam")

_USER_HOME = re.compile(r"/(?:Users|home)/[A-Za-z0-9._-]+/")
_HOMEBREW = re.compile(r"/opt/homebrew(?![A-Za-z0-9_-])|/usr/local/(?:Cellar|Homebrew|opt|Caskroom)(?![A-Za-z0-9_-])")
#: One /usr/local path token, not one of Homebrew's own folders.
_SYSTEM_PREFIX = re.compile(r"/usr/local(?!/(?:Cellar|Homebrew|opt|Caskroom)(?![A-Za-z0-9_-]))"
                            r"(?:/[^\s\"'<>:;,()\[\]{}|`$]*)?(?![A-Za-z0-9_.-])")
_TEAM_ID = re.compile(r"\b(?:DEVELOPMENT_TEAM|DevelopmentTeam)\s*[:=]\s*\"?[A-Z0-9]{10}\b")
_HOME_JARVIS_TEXT = re.compile(r"(?:~|\$HOME|\$\{HOME\})[/\\]\.jarvis\b")
_REPO_JARVIS = re.compile(r"^\.jarvis(?:[/\\]|$)")


# -- Python, read as code ------------------------------------------------------------------------

def _is_home_call(node: ast.AST) -> bool:
    """``Path.home()`` / ``pathlib.Path.home()`` / ``expanduser("~")`` (any receiver)."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "home" and not node.args:
        return True
    if isinstance(func, ast.Attribute) and func.attr == "expanduser":
        if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "~":
            return True
        receiver = func.value                      # Path("~").expanduser()
        if (isinstance(receiver, ast.Call) and receiver.args and isinstance(receiver.args[0], ast.Constant)
                and receiver.args[0].value == "~"):
            return True
    return False


def _starts_jarvis(node: ast.AST, *, leading_slash: bool = False) -> bool:
    if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
        return False
    text = node.value.lstrip("/\\") if leading_slash else node.value
    return bool(_REPO_JARVIS.match(text))


def _docstring_ids(tree: ast.AST) -> set:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                ids.add(id(body[0].value))
    return ids


def _python_counts(rel: str, source: str) -> Counter:
    counts: Counter = Counter()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return _text_counts(rel, source)          # not parseable: read as text, honestly
    prose = _docstring_ids(tree)
    tokens: List[str] = []
    claimed = set()                               # constants counted as part of a home expression
    for node in ast.walk(tree):
        # Path.home() / ".jarvis" ...  (the left operand may itself be a chain)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and _starts_jarvis(node.right):
            left = node.left
            if _is_home_call(left):
                counts["home_jarvis"] += 1
                claimed.add(id(node.right))
        # os.path.join(<home>, ".jarvis", ...) and <home>.joinpath(".jarvis", ...)
        elif isinstance(node, ast.Call):
            func = node.func
            args = list(node.args)
            if isinstance(func, ast.Attribute) and func.attr == "join" and len(args) >= 2 \
                    and _is_home_call(args[0]) and _starts_jarvis(args[1]):
                counts["home_jarvis"] += 1
                claimed.add(id(args[1]))
            elif isinstance(func, ast.Attribute) and func.attr == "joinpath" and args \
                    and _is_home_call(func.value) and _starts_jarvis(args[0]):
                counts["home_jarvis"] += 1
                claimed.add(id(args[0]))
        # f"{Path.home()}/.jarvis/..."
        elif isinstance(node, ast.JoinedStr):
            parts = node.values
            for i in range(len(parts) - 1):
                if isinstance(parts[i], ast.FormattedValue) and _is_home_call(cast(ast.FormattedValue, parts[i]).value) \
                        and _starts_jarvis(parts[i + 1], leading_slash=True):
                    counts["home_jarvis"] += 1
                    claimed.add(id(parts[i + 1]))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)) or id(node) in prose:
            continue
        text = node.value
        if id(node) not in claimed:
            if _HOME_JARVIS_TEXT.search(text):
                counts["home_jarvis"] += len(_HOME_JARVIS_TEXT.findall(text))
            elif _REPO_JARVIS.match(text) and not rel.startswith(_OV_PREFIX):
                counts["repo_jarvis"] += 1
        counts["user_home"] += len(_USER_HOME.findall(text))
        counts["homebrew"] += len(_HOMEBREW.findall(text))
        counts["team_id"] += len(_TEAM_ID.findall(text))
        tokens.extend(system_prefix_tokens(text))
    counts["system_prefix"] += _unfenced(rel, tokens)
    return counts


# -- the engine and O+V, read as code ------------------------------------------------------------

def _glob(pattern: str) -> "re.Pattern[str]":
    """*pattern* (``*`` within a folder, ``**`` across folders) as a regex."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z")


_ENGINE_RES = tuple(_glob(p) for p in ENGINE)
_ACTOR_RES = tuple(_glob(p) for p in ACTORS)


def is_engine(rel: str) -> bool:
    """Whether repo path *rel* is part of the desktop engine (:data:`ENGINE`)."""
    return any(r.match(rel) for r in _ENGINE_RES)


def is_actor(rel: str) -> bool:
    """Whether repo path *rel* is one of the engine's hands (:data:`ACTORS`)."""
    return any(r.match(rel) for r in _ACTOR_RES)


def module_of(rel: str) -> str:
    """The dotted module a repo path *rel* is imported as (``backend.x.y``)."""
    name = rel[:-3] if rel.endswith(".py") else rel
    name = name.replace("/", ".")
    return name[: -len(".__init__")] if name.endswith(".__init__") else name


def _absolute(name: str) -> str:
    """*name* as imported from the repo root (``core.x`` -> ``backend.core.x``)."""
    return name if name.startswith("backend.") or name == "backend" else f"backend.{name}"


def from_module(rel: str, node: ast.ImportFrom) -> str:
    """The module a ``from ... import`` statement in *rel* imports from,
    absolute from the repo root (a relative one resolved against *rel*'s own
    package)."""
    if node.level == 0:
        return _absolute(node.module or "")
    package = module_of(rel).split(".")
    if not rel.endswith("__init__.py"):
        package = package[:-1]
    parent = package[: len(package) - (node.level - 1)] if node.level > 1 else package
    return ".".join(parent + ([node.module] if node.module else []))


def imported_modules(rel: str, tree: ast.AST) -> List[str]:
    """Every module *rel* imports, absolute from the repo root, relative
    imports resolved against its own package."""
    out: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [_absolute(a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = from_module(rel, node)
            # ``from pkg import mod`` imports pkg.mod when mod is a module.
            out += [base] + [f"{base}.{a.name}" for a in node.names if a.name != "*"]
    return out


def _names_ov(name: str) -> bool:
    name = _absolute(name)
    return name == _OV_MODULE or name.startswith(_OV_MODULE + ".")


def engine_ov_count(rel: str, tree: ast.AST, prose: set) -> int:
    """How often engine file *rel* reaches O+V: each import statement of it,
    and each code string naming one of its modules (importlib, LazyProxy,
    patch targets) -- docstrings never count."""
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            count += sum(1 for a in node.names if _names_ov(_absolute(a.name)))
        elif isinstance(node, ast.ImportFrom):
            # relative or absolute: the module the statement imports from
            if _names_ov(from_module(rel, node)):
                count += 1
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose \
                and _names_ov(node.value.strip()):
            count += 1
    return count


def ov_engine_count(rel: str, tree: ast.AST, engine: frozenset) -> int:
    """How many of O+V file *rel*'s import statements reach an engine module
    (*engine*: their dotted names)."""
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [_absolute(a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = from_module(rel, node)
            names = [base] + [f"{base}.{a.name}" for a in node.names if a.name != "*"]
        else:
            continue
        count += 1 if any(name in engine for name in names) else 0
    return count


def engine_modules(files: Iterable[str]) -> frozenset:
    """The dotted names of the engine's modules among repo paths *files* that
    O+V may not import (the engine, less its :data:`SHARED_SEAMS`)."""
    return frozenset(module_of(rel) for rel in files
                     if rel.endswith(".py") and is_engine(rel) and rel not in SHARED_SEAMS)


_ENGINE_MODULES: Optional[frozenset] = None
_LEAVES: Dict[frozenset, frozenset] = {}


def _leaves(engine: frozenset) -> frozenset:
    """What any import of one of *engine*'s modules must spell out, absolute
    or relative: its package under ``backend`` (``vision``, ``ghost_hands``),
    or -- for a module straight in ``backend.core`` -- its own name."""
    found = _LEAVES.get(engine)
    if found is None:
        tokens = set()
        for name in engine:
            parts = name.split(".")
            tokens.add(parts[-1] if len(parts) == 3 and parts[1] == "core" else parts[1] if len(parts) > 1
                       else parts[0])
        found = _LEAVES[engine] = frozenset(tokens)
    return found


def _engine() -> frozenset:
    global _ENGINE_MODULES
    if _ENGINE_MODULES is None:
        _ENGINE_MODULES = engine_modules(tracked_files())
    return _ENGINE_MODULES


def boundary_counts(rel: str, source: str, *, engine: Optional[frozenset] = None) -> Counter:
    """*rel*'s edges across the engine/O+V boundary, by kind, unfenced."""
    counts: Counter = Counter()
    if not rel.endswith(".py"):
        return counts
    in_engine, in_ov = is_engine(rel), rel.startswith(_OV_PREFIX)
    engine = engine if engine is not None else _engine()
    # Read only a file that could hold an edge: any statement reaching O+V
    # names "ouroboros"; any reaching an engine module names its last part.
    could_reach_ov = in_engine and "ouroboros" in source
    could_read_engine = in_ov and any(leaf in source for leaf in _leaves(engine))
    if not (could_reach_ov or could_read_engine):
        return counts
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return counts
    if could_reach_ov:
        counts["engine_ov_import"] = engine_ov_count(rel, tree, _docstring_ids(tree))
    if could_read_engine:
        counts["ov_engine_import"] = ov_engine_count(rel, tree, engine)
    return Counter({k: v for k, v in counts.items() if v})


# -- everything else, read as text ---------------------------------------------------------------

def _text_counts(rel: str, text: str) -> Counter:
    counts: Counter = Counter()
    counts["home_jarvis"] += len(_HOME_JARVIS_TEXT.findall(text))
    counts["user_home"] += len(_USER_HOME.findall(text))
    counts["homebrew"] += len(_HOMEBREW.findall(text))
    counts["team_id"] += len(_TEAM_ID.findall(text))
    counts["system_prefix"] += _unfenced(rel, system_prefix_tokens(text))
    return counts


def system_prefix_tokens(text: str) -> List[str]:
    """Each /usr/local path in *text* (Homebrew's own folders excluded)."""
    return [m.group(0) for m in _SYSTEM_PREFIX.finditer(text)]


def _unfenced(rel: str, tokens: List[str]) -> int:
    """How many of *rel*'s /usr/local tokens no SYSTEM_SITES entry covers."""
    left = Counter(tokens)
    for site in SYSTEM_SITES:
        if site.path == rel:
            left[site.literal] -= min(site.count, left[site.literal])
    return sum(n for n in left.values() if n > 0)


def site_occurrences(rel: str, text: str, literal: str) -> int:
    """How often *literal* occurs as a /usr/local token in *rel*, read the way
    the counts read it (Python: code, not docstrings; anything else: text)."""
    if rel.endswith(".py"):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return system_prefix_tokens(text).count(literal)
        prose = _docstring_ids(tree)
        return sum(system_prefix_tokens(n.value).count(literal) for n in ast.walk(tree)
                   if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in prose)
    return system_prefix_tokens(text).count(literal)


# -- the repo --------------------------------------------------------------------------------------

def tracked_files(root: Path = ROOT) -> List[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def in_scope(rel: str) -> bool:
    if rel in AUTHORITY or rel in ARCHIVED_RECORDS or rel.startswith(_OUT_OF_SCOPE) or "/tests/" in rel or rel.startswith("tests"):
        return False
    return rel.endswith(".py") or Path(rel).suffix in _TEXT_SUFFIXES


def count_file(rel: str, text: str, *, fenced: bool = True, engine: Optional[frozenset] = None) -> Counter:
    """*rel*'s counts. ``fenced=False`` leaves out the fences' subtractions
    (WORKSPACE_RECOGNISERS, ENGINE_OV_IMPORTS, OV_ENGINE_READS), for the
    tests that hold those fences tight. *engine*: the engine's module names
    (default: the tracked tree's)."""
    counts = boundary_counts(rel, text, engine=engine)
    if any(needle in text for needle in _NEEDLES):
        counts.update(_python_counts(rel, text) if rel.endswith(".py") else _text_counts(rel, text))
    if fenced:
        if rel in WORKSPACE_RECOGNISERS:
            counts["repo_jarvis"] -= min(WORKSPACE_RECOGNISERS[rel][0], counts["repo_jarvis"])
        for kind, fence in (("engine_ov_import", ENGINE_OV_IMPORTS), ("ov_engine_import", OV_ENGINE_READS)):
            if rel in fence:
                counts[kind] -= min(fence[rel][0], counts[kind])
    return counts


def measure(root: Path = ROOT, files: Optional[Iterable[str]] = None) -> Dict[str, Dict[str, int]]:
    """``{file: {kind: count}}`` for every in-scope tracked file with any."""
    result: Dict[str, Dict[str, int]] = {}
    for rel in sorted(files if files is not None else tracked_files(root)):
        if not in_scope(rel):
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        counts = {k: v for k, v in count_file(rel, text).items() if v}
        if counts:
            result[rel] = dict(sorted(counts.items()))
    return result


def load_baseline(path: Path = BASELINE) -> Dict[str, Dict[str, int]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {f: dict(k) for f, k in data["counts"].items()}


def save_baseline(counts: Dict[str, Dict[str, int]], path: Path = BASELINE) -> None:
    data = {"_doc": "Host-specific paths per file (tests/host_paths.py). Counts only go down: "
                    "`python -m tests.host_paths --tighten` lowers them; nothing raises them.",
            "kinds": KINDS, "counts": {f: counts[f] for f in sorted(counts)}}
    path.write_text(json.dumps(data, indent=1, sort_keys=False) + "\n", encoding="utf-8")


def compare(current: Dict[str, Dict[str, int]], baseline: Dict[str, Dict[str, int]]
            ) -> Tuple[List[str], List[str]]:
    """(grown, stale): what exceeds the baseline (new files and kinds included),
    and what is below it (the baseline must come down in the same change)."""
    grown, stale = [], []
    for rel in sorted(set(current) | set(baseline)):
        now, allowed = current.get(rel, {}), baseline.get(rel, {})
        for kind in sorted(set(now) | set(allowed)):
            n, a = now.get(kind, 0), allowed.get(kind, 0)
            if n > a:
                grown.append(f"{rel}: {kind} {a} -> {n} ({KINDS.get(kind, kind)})")
            elif n < a:
                stale.append(f"{rel}: {kind} {a} -> {n}")
    return grown, stale


def tightened(current: Dict[str, Dict[str, int]], baseline: Dict[str, Dict[str, int]]) -> Dict[str, Dict[str, int]]:
    """The baseline lowered to what is left, never raised: each count is the
    smaller of the two, and a file or kind at zero leaves it."""
    out: Dict[str, Dict[str, int]] = {}
    for rel, allowed in baseline.items():
        now = current.get(rel, {})
        kept = {k: min(a, now.get(k, 0)) for k, a in allowed.items() if min(a, now.get(k, 0)) > 0}
        if kept:
            out[rel] = kept
    return out


def main(argv: List[str]) -> int:
    if "--audit" in argv:
        found = tombstone_report(audit=True)
        for rel, hits in found.items():
            for what, how, line in hits:
                print(f"{rel}:{line}: {how}   [{what[:60]}]")
        print(f"{sum(len(h) for h in found.values())} references in {len(found)} files")
        return 0
    current = measure()
    if "--report" in argv:
        totals: Counter = Counter()
        for kinds in current.values():
            totals.update(kinds)
        for kind in KINDS:
            files = sum(1 for kinds in current.values() if kinds.get(kind))
            print(f"{kind:12} {totals.get(kind, 0):5} in {files} files   {KINDS[kind]}")
        return 0
    if "--seed" in argv:
        if BASELINE.exists():
            print("a baseline exists: it can only be tightened (--tighten)", file=sys.stderr)
            return 2
        save_baseline(current)
        print(f"seeded {BASELINE} with {sum(sum(k.values()) for k in current.values())} sites")
        return 0
    if "--tighten" in argv:
        baseline = load_baseline()
        grown, stale = compare(current, baseline)
        save_baseline(tightened(current, baseline))
        for line in stale:
            print("lowered", line)
        for line in grown:
            print("NOT ALLOWED (fix the code; the baseline is never raised)", line, file=sys.stderr)
        return 1 if grown else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

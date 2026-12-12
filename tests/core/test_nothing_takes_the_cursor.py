"""No new code takes the user's cursor.

The operator's rule (2026-11-18): neither JARVIS nor a test may move, warp,
hide or borrow the user's cursor, or post a mouse event into the hardware
event stream. A click, scroll or drag is posted to the app's own window
(``backend.core.cursor_free`` on any screen, ``ghost_mode.gated_click`` on
JARVIS's display; both end in the CGEvent worker's ``pid_click``).

``test_nothing_moves_the_cursor_on_import.py`` covers what runs when a file
is merely loaded. This covers what a file can do when it is called: every
tracked source file -- tests and one-off scripts too -- is read for the five
ways the cursor has been taken here, and a file that holds one is a site.

* ``cliclick`` -- the command-line clicker, named in code (a comment or a
  docstring is not code).
* ``warp`` -- a call that places or hides the real cursor.
* ``pyautogui`` -- one of pyautogui's pointer functions, called or handed
  to something that calls it.
* ``hid_mouse`` -- a mouse or scroll event made and posted into an event tap
  in the same function (``CGEventPost``; ``CGEventPostToPid`` is the
  cursor-free post).
* ``applescript_click`` -- System Events' ``click at {x, y}``: a click at a
  screen position, made by AppleScript rather than posted to the app's
  window. Whether it moves the pointer has never been measured (measuring it
  would risk the user's cursor), so it is a site until it goes through the
  seam. ``click button "X" of window 1`` names an element, not a position,
  and is not one. (Added 2026-11-21: the four detectors before it could not
  see AppleScript at all.)

The sites that exist today are the ones still to be moved onto the seam, or
deleted; each is in ``FENCE`` with the change that removes it. The measured
set must equal the fence exactly. A new site fails. So does a fixed one,
until its entry is removed -- so the fence only ever shrinks, to nothing.
"""
from __future__ import annotations

import ast
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Set

from tests.core.test_nothing_moves_the_cursor_on_import import POINTER_CALLS

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Files that can run. Prose may describe the old ways; it cannot take them.
SOURCE = re.compile(r"\.(py|pyw|sh|bash|zsh|command|m|mm|h|c|swift|js|ts|applescript)$")

#: pyautogui's pointer functions (the import-time guard's list, less the Quartz names).
PYAUTOGUI_POINTER = frozenset(n for n in POINTER_CALLS if not n.startswith("CG")) | {"move", "drag"}
#: Calls that place, hide or detach the real cursor.
WARPS = frozenset({"CGWarpMouseCursorPosition", "CGDisplayMoveCursorToPoint", "CGPostMouseEvent",
                   "CGDisplayHideCursor", "CGAssociateMouseAndMouseCursorPosition"})
#: What makes a mouse or scroll event, and what posts one into an event tap.
MOUSE_MAKERS = frozenset({"CGEventCreateMouseEvent", "CGEventCreateScrollWheelEvent"})
TAP_POSTS = frozenset({"CGEventPost"})

_CLICLICK = re.compile(r"\bcliclick\b")
#: AppleScript is case-insensitive; the point follows as a list, ``{x, y}``.
_APPLESCRIPT_CLICK = re.compile(r"\bclick\s+at\s*\{", re.IGNORECASE)
_NATIVE_WARP = re.compile("|".join(sorted(WARPS)))
_NATIVE_MAKER = re.compile(r"CGEventCreateMouseEvent|CGEventCreateScrollWheelEvent|CGEvent\(\s*mouseEventSource")
_NATIVE_TAP_POST = re.compile(r"\bCGEventPost\s*\(|\.post\(\s*tap\s*:")


#: A file with none of these names cannot be a site (every detector needs one).
_MAY_BE_A_SITE = re.compile("|".join(["pyautogui", "cliclick", "CGEventPost", r"\.post\(", r"(?i:click\s+at)",
                                       *sorted(WARPS)]))


def _name(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return None


def _docstrings(tree: ast.AST) -> Set[int]:
    out: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                out.add(id(first.value))
    return out


def python_kinds(text: str) -> FrozenSet[str]:
    """The ways *text* (Python source) can take the cursor."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return frozenset()
    kinds: Set[str] = set()
    docstrings = _docstrings(tree)
    modules = {"pyautogui"}                      # the names pyautogui is bound to here
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname or a.name for a in node.names if a.name == "pyautogui"}
        elif isinstance(node, ast.ImportFrom) and node.module == "pyautogui":
            if any(a.name in PYAUTOGUI_POINTER or a.name == "*" for a in node.names):
                kinds.add("pyautogui")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in PYAUTOGUI_POINTER and _name(node.value) in modules:
            kinds.add("pyautogui")
        if isinstance(node, (ast.Attribute, ast.Name)) and _name(node) in WARPS:
            kinds.add("warp")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            if _CLICLICK.search(node.value):
                kinds.add("cliclick")
            if _APPLESCRIPT_CLICK.search(node.value):    # f-string parts are Constants too
                kinds.add("applescript_click")
    scopes: List[ast.AST] = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for scope in [tree, *scopes]:
        names = {_name(n) for n in _own_nodes(scope) if isinstance(n, (ast.Attribute, ast.Name))}
        if names & MOUSE_MAKERS and names & TAP_POSTS:
            kinds.add("hid_mouse")
    return frozenset(kinds)


def _own_nodes(scope: ast.AST):
    """The nodes of *scope* itself: not those of a function defined inside it."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def native_kinds(text: str) -> FrozenSet[str]:
    """The same, for shell, Swift, Objective-C and script sources (by text)."""
    kinds: Set[str] = set()
    if _CLICLICK.search(text):
        kinds.add("cliclick")
    if _APPLESCRIPT_CLICK.search(text):
        kinds.add("applescript_click")
    if _NATIVE_WARP.search(text):
        kinds.add("warp")
    if _NATIVE_MAKER.search(text) and _NATIVE_TAP_POST.search(text):
        kinds.add("hid_mouse")
    return frozenset(kinds)


def _tracked() -> List[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=REPO_ROOT, check=True, capture_output=True, text=True).stdout
    return [p for p in out.split("\0") if p and SOURCE.search(p)]


#: This guard names the shapes in order to forbid them.
AUTHORITIES = frozenset({"tests/core/test_nothing_takes_the_cursor.py"})


def _vendored(rel: str) -> bool:
    parts = rel.split("/")
    return "node_modules" in parts or "venv" in parts


def measure(files: Optional[List[str]] = None) -> Dict[str, FrozenSet[str]]:
    """Every tracked source file that can take the cursor, with how."""
    sites: Dict[str, FrozenSet[str]] = {}
    for rel in files if files is not None else _tracked():
        if _vendored(rel) or rel in AUTHORITIES:
            continue
        try:
            text = (REPO_ROOT / rel).read_text(errors="ignore")
        except OSError:
            continue
        if not _MAY_BE_A_SITE.search(text):
            continue                                 # none of the names: not worth parsing
        kinds = python_kinds(text) if rel.endswith((".py", ".pyw")) else native_kinds(text)
        if kinds:
            sites[rel] = kinds
    return sites


@dataclass(frozen=True)
class Site:
    kinds: FrozenSet[str]
    why: str


def _site(*kinds: str, why: str) -> Site:
    return Site(frozenset(kinds), why)


DISPLAY = "the connect-to-TV stack clicks Control Center: rebuilt on the AirPlay helper"
PARKED = "parked voice unlock, kept by operator decision 2026-11-16"

#: Every site there is today. It only ever shrinks.
FENCE: Dict[str, Site] = {
    "backend/display/adaptive_control_center_clicker.py": _site("pyautogui", why=DISPLAY),
    "backend/display/control_center_clicker.py": _site("pyautogui", why=DISPLAY),
    "backend/display/native/ScreenMirroringHelper.swift": _site("hid_mouse", why=DISPLAY),
    "backend/display/uae_enhanced_control_center_clicker.py": _site("pyautogui", why=DISPLAY),
    "backend/display/vision_ui_navigator.py": _site("pyautogui", why=DISPLAY),
    "backend/vision/enhanced_vision_pipeline/mouse_automation_controller.py": _site("pyautogui", why=DISPLAY),
    "backend/voice_unlock/objc/security/JARVISScreenUnlockManager.m": _site("hid_mouse", why=PARKED),
    "backend/voice_unlock/objc/server/websocket_server.py": _site("applescript_click", why=PARKED),
}

#: The seam and everything moved onto it: none of these may ever be a site again.
ON_THE_SEAM = (
    "backend/api/action_executors.py",
    "backend/core/cursor_free.py",
    "backend/core/ghost_mode.py",
    "backend/ghost_hands/background_actuator.py",
    "backend/ghost_hands/cgevent_worker.py",
    "backend/ghost_hands/pid_click.py",
    "backend/ghost_hands/silent_actuator.py",
    "backend/ghost_hands/yabai_aware_actuator.py",
    "backend/intelligence/computer_use_refinements.py",
    "backend/neural_mesh/agents/native_app_control_agent.py",
    "backend/system_control/macos_controller.py",
    "backend/vision/lean_loop.py",
    "backend/vision/loop_step.py",
)


def test_the_tree_holds_exactly_the_fenced_sites() -> None:
    measured = measure()
    new = {rel: sorted(kinds) for rel, kinds in measured.items() if rel not in FENCE}
    assert not new, f"takes the user's cursor (never-take-the-cursor; use backend.core.cursor_free): {new}"
    gone = sorted(rel for rel in FENCE if rel not in measured)
    assert not gone, f"no longer takes the cursor: remove from FENCE so it cannot come back: {gone}"
    changed = {rel: (sorted(FENCE[rel].kinds), sorted(kinds)) for rel, kinds in measured.items()
               if FENCE[rel].kinds != kinds}
    assert not changed, f"takes the cursor in a different way than fenced (fenced, measured): {changed}"


def test_every_fenced_site_says_what_removes_it() -> None:
    assert all(site.why.strip() for site in FENCE.values())


def test_what_is_on_the_seam_stays_off_the_fence() -> None:
    measured = measure(list(ON_THE_SEAM))
    assert measured == {}, f"moved onto cursor_free and takes the cursor again: {measured}"
    assert not set(ON_THE_SEAM) & set(FENCE)
    for rel in ON_THE_SEAM:
        assert (REPO_ROOT / rel).is_file(), rel


def test_the_detectors_see_each_shape() -> None:
    assert python_kinds("import pyautogui\npyautogui.click(1, 2)\n") == {"pyautogui"}
    assert python_kinds("import pyautogui as pg\nawait asyncio.to_thread(pg.moveTo, 1, 2)\n") == {"pyautogui"}
    assert python_kinds("from pyautogui import click\n") == {"pyautogui"}
    assert python_kinds("import Quartz\nQuartz.CGWarpMouseCursorPosition(p)\n") == {"warp"}
    assert python_kinds("import subprocess\nsubprocess.run(['cliclick', 'c:1,2'])\n") == {"cliclick"}
    hid = ("import Quartz\ndef click(p):\n    e = Quartz.CGEventCreateMouseEvent(None, 1, p, 0)\n"
           "    Quartz.CGEventPost(Quartz.kCGHIDEventTap, e)\n")
    assert python_kinds(hid) == {"hid_mouse"}
    assert native_kinds("cliclick c:10,10\n") == {"cliclick"}
    # System Events clicking a position: in a script, a Python string, an f-string, any case.
    click = "tell application \"System Events\" to cl" + "ick at {720, 860}"
    assert native_kinds(click + "\n") == {"applescript_click"}
    assert python_kinds(f"s = {click!r}\n") == {"applescript_click"}
    assert python_kinds("s = f'Cl" + "ick At {{{x}, {y}}}'\n") == {"applescript_click"}
    # A named element is not a position; prose about the old way is not a click.
    assert native_kinds('click button "OK" of window 1\n') == frozenset()
    assert python_kinds('"""It used to cl' + 'ick at {x, y}."""\n') == frozenset()
    assert native_kinds("CGWarpMouseCursorPosition(p);\n") == {"warp"}
    assert native_kinds("let e = CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown, mouseCursorPosition: p, "
                        "mouseButton: .left)\ne?.post(tap: .cghidEventTap)\n") == {"hid_mouse"}


def test_what_does_not_take_the_cursor_is_not_a_site() -> None:
    # The keyboard, a size read, a comment, a docstring, and the cursor-free post.
    assert python_kinds("import pyautogui\npyautogui.press('return')\nw, h = pyautogui.size()\n") == frozenset()
    assert python_kinds('"""It used cliclick once."""\n# cliclick is gone\n') == frozenset()
    keys = ("import Quartz\ndef key(k):\n    e = Quartz.CGEventCreateKeyboardEvent(None, k, True)\n"
            "    Quartz.CGEventPost(Quartz.kCGHIDEventTap, e)\n")
    assert python_kinds(keys) == frozenset()
    to_pid = ("import Quartz\ndef click(pid, p):\n    e = Quartz.CGEventCreateMouseEvent(None, 1, p, 0)\n"
              "    Quartz.CGEventPostToPid(pid, e)\n")
    assert python_kinds(to_pid) == frozenset()
    made_here_posted_there = ("import Quartz\ndef make(p):\n    return Quartz.CGEventCreateMouseEvent(None, 1, p, 0)\n"
                              "def key(e):\n    Quartz.CGEventPost(Quartz.kCGHIDEventTap, e)\n")
    assert python_kinds(made_here_posted_there) == frozenset()


if __name__ == "__main__":                       # the measured set, to write the fence from
    for rel, kinds in sorted(measure().items()):
        print(f'    "{rel}": _site({", ".join(repr(k) for k in sorted(kinds))}, why=?),')


def test_a_shell_command_cannot_take_the_users_input() -> None:
    """2026-11-24: run_command ran osascript + System Events keystrokes into
    TextEdit -- the front app and the keyboard taken, around every Hands
    guard. The one shell path (core.headless_command.run_command) keeps two
    layers: the command's words are judged (core.input_takeover.refusal)
    BEFORE the safety gate is asked, so it is never yellow or approved; and
    what can run code it was given is spawned inside the sandbox
    (input_takeover.sandboxed) -- except a plain pipeline of the policy's named
    readers, started with no shell (input_takeover.direct_pipeline).
    Behaviour: tests/core/test_run_command_input_takeover.py."""
    source = (REPO_ROOT / "backend/core/headless_command.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    [run] = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_command"]
    body = ast.get_source_segment(source, run) or ""
    # The words are judged by the ONE pre-gate rule (also what a plan is told
    # ahead, headless_command.preflight), and the run asks it before the gate.
    [rule] = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_refused_before_gate"]
    rule_body = ast.get_source_segment(source, rule) or ""
    assert "takeover = input_takeover.refusal(plan)" in rule_body
    assert "input_takeover.direct_pipeline(plan)" in rule_body
    assert body.index("_refused_before_gate(plan, cwd)") < body.index("gate.audit_plan(")
    [ahead] = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "preflight"]
    assert "_refused_before_gate(plan" in (ast.get_source_segment(source, ahead) or "")
    # The shell only ever runs inside the sandbox; the one way around it is a
    # direct pipeline of the policy's named readers, with no shell at all.
    assert body.index('argv = input_takeover.sandboxed([shell(), "-c", rendered])') < \
        body.index("asyncio.to_thread(_spawn, argv")
    assert body.count("asyncio.to_thread(_spawn,") == 1

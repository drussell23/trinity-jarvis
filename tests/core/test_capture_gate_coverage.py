"""Every picture of the screen is taken through ``backend.core.capture_gate`` (the operator's
"stop looking" refuses there). Read from the source: a capture primitive called anywhere else,
or a ``screencapture`` command that names its program itself, fails here -- by file and line."""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
GATE = "backend/core/capture_gate.py"

#: Functions that take a picture of the screen.
PRIMITIVES = frozenset({"CGWindowListCreateImage", "CGWindowListCreateImageFromArray", "CGDisplayCreateImage",
                        "CGDisplayCreateImageForRect", "PrintWindow"})
#: (module, function) pairs that take one.
QUALIFIED = frozenset({("ImageGrab", "grab"), ("pyautogui", "screenshot")})
#: A string that names the screencapture program as a command (not a log line or a setting).
_COMMAND = re.compile(r"^(/usr/sbin/)?screencapture(\s+[-'\"]|$)")
#: A whole command line in one string (``"screencapture -x ..."``, ``f"screencapture '{path}'"``).
_COMMAND_LINE = re.compile(r"^(/usr/sbin/)?screencapture\s+[-'\"]")

#: (file, function) -> why it may call a primitive itself. Each one is read by a person.
EXEMPT = {
    ("backend/macos_helper/permission_manager.py", "_check_screen_recording"):
        "permission probe: asks whether macOS grants capture and throws the pixels away; refused, a paused "
        "JARVIS would read as unauthorised",
    ("backend/context_intelligence/managers/window_capture_manager.py", "check_screen_recording_permission"):
        "permission probe of a 1x1-point region, thrown away",
    ("backend/vision/claude_vision_analyzer_main.py", "_check_screen_recording_permission_cached"):
        "permission probe, pixels thrown away",
    ("backend/vision/macos_video_capture_advanced.py", "_check_screen_recording_permission"):
        "permission probe, pixels thrown away",
    ("backend/vision/windows_desktop/daemon.py", "_render"):
        "runs in the Windows desktop agent's own process, which renders only when asked by the frame "
        "pipeline -- whose capture loop is gated",
}


def _files() -> List[str]:
    out = subprocess.run(["git", "ls-files", "backend/*.py", "unified_supervisor.py"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout.split()
    names = tuple(PRIMITIVES) + tuple(fn for _m, fn in QUALIFIED) + ("screencapture",)
    return [f for f in out if f != GATE and "/tests/" not in f and "/archive/" not in f
            and any(name in (ROOT / f).read_text(errors="replace") for name in names)]


def _name(node: ast.AST) -> Optional[str]:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None


def _is_gate_take(call: ast.Call) -> bool:
    return _name(call.func) == "take" and isinstance(call.func, ast.Attribute) and _name(call.func.value) == "capture_gate"


def _primitive(call: ast.Call) -> Optional[str]:
    name = _name(call.func)
    if name in PRIMITIVES:
        return name
    if isinstance(call.func, ast.Attribute) and (_name(call.func.value), name) in QUALIFIED:
        return f"{_name(call.func.value)}.{name}"
    return None


def _command_strings(tree: ast.AST) -> Iterator[ast.AST]:
    """String literals naming screencapture as a command: a list/tuple's first item (not in a
    comparison), a call's first argument, or (anywhere but a log line) a whole command line."""
    compared = {id(n) for c in ast.walk(tree) if isinstance(c, ast.Compare) for n in ast.walk(c)}
    logged = {id(n) for c in ast.walk(tree) if isinstance(c, ast.Call) and _is_log(c) for n in ast.walk(c)}
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts and id(node) not in compared:
            yield from _named(node.elts[0], _COMMAND)
        elif isinstance(node, ast.Call) and node.args and id(node) not in logged:
            yield from _named(node.args[0], _COMMAND)
        elif isinstance(node, (ast.Constant, ast.JoinedStr)) and id(node) not in logged:
            yield from _named(node, _COMMAND_LINE)


def _named(node: ast.AST, pattern: "re.Pattern[str]") -> Iterator[ast.AST]:
    first = node.values[0] if isinstance(node, ast.JoinedStr) and node.values else node
    if isinstance(first, ast.Constant) and isinstance(first.value, str) and pattern.match(first.value):
        yield first


def _is_log(call: ast.Call) -> bool:
    return _name(call.func) in {"debug", "info", "warning", "error", "exception", "critical", "print"}


def _enclosing(tree: ast.AST) -> dict:
    """node id -> the name of the innermost function holding it (``ast.walk`` is breadth-first,
    so an inner function is visited after its outer one and its claim wins)."""
    owner = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(fn):
                owner[id(node)] = fn.name
    return owner


def _violations(path: str) -> Iterator[Tuple[int, str, str]]:
    tree = ast.parse((ROOT / path).read_text(), filename=path)
    owner = _enclosing(tree)
    gated = {id(c.args[0]) for c in ast.walk(tree) if isinstance(c, ast.Call) and _is_gate_take(c) and c.args}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _primitive(node) and id(node.func) not in gated:
            yield node.lineno, owner.get(id(node), "<module>"), _primitive(node) or ""
    for node in {id(n): n for n in _command_strings(tree)}.values():     # an f-string and its head: once
        yield getattr(node, "lineno", 0), owner.get(id(node), "<module>"), "screencapture command"


def test_every_capture_goes_through_the_gate() -> None:
    found = []
    for path in _files():
        for line, fn, what in _violations(path):
            if (path, fn) not in EXEMPT:
                found.append(f"{path}:{line} {fn}: {what}")
    assert not found, ("capture outside backend.core.capture_gate (use capture_gate.take(primitive, ...) "
                       "or capture_gate.screencapture()):\n  " + "\n  ".join(found))


def test_every_exemption_still_names_a_real_capture() -> None:
    """An exemption whose capture is gone is deleted, not kept as a hole for the next one."""
    live = {(path, fn) for path in {p for p, _ in EXEMPT} for _, fn, _ in _violations(path)}
    stale = sorted(set(EXEMPT) - live)
    assert not stale, f"exemptions that no longer capture: {stale}"


def test_the_rules_see_each_shape() -> None:
    """The scanner itself: each shape of capture is seen, each look-alike is not."""
    source = '''
def a(): CGWindowListCreateImage(1)
def b(): return capture_gate.take(CGWindowListCreateImage, 1)
def c(): subprocess.run(["screencapture", "-x", p])
def d(): run([capture_gate.screencapture(), "-x"])
def e(): logger.error("screencapture failed: x")
def f(): return m in ("screencapture", "osascript")
def g(): os.system(f"screencapture '{p}'")
def h(): pyautogui.screenshot()
def i(): subprocess.run(["which", "screencapture"])
def j():
    cmd = f"screencapture '{p}'"
def k(): return getenv("METHOD", "screencapture")
'''
    tree = ast.parse(source)
    owner = _enclosing(tree)
    gated = {id(c.args[0]) for c in ast.walk(tree) if isinstance(c, ast.Call) and _is_gate_take(c) and c.args}
    seen = {owner[id(n)] for n in ast.walk(tree) if isinstance(n, ast.Call) and _primitive(n) and id(n.func) not in gated}
    seen |= {owner[id(n)] for n in _command_strings(tree)}
    assert seen == {"a", "c", "g", "h", "j"}

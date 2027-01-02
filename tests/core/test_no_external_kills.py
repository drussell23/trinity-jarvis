"""JARVIS never kills a process it does not own, unless the operator asked.

What this guards against, each of which happened:

* the kernel's memory self-heal ran ``pkill -f "Google Chrome Helper"``: under
  memory pressure it crashed the operator's browser tabs, and JARVIS's own
  footprint stayed where it was. The cleanup manager trimmed Chrome helpers
  the same way; the memory optimizer killed "helpers", closed apps,
  SIGSTOPped background apps and closed browser tabs;
* the kernel's inline Chrome launcher terminated every Chrome on the Mac
  before a launch;
* barge-in ran ``pkill -f afplay`` (every app's afplay, to silence its own),
  and two diagnostics ran ``sudo killall`` on Core Audio and the DNS daemon;
* port sweeps stopped whatever ``lsof`` named on a port, clients included (a
  browser tab connected to it), or any listener at all.

Memory relief stays with the broker's tiered shedding of JARVIS's own
components; barge-in stops its own child; the diagnostics only diagnose; a
port sweep stops only ``process_identity.stoppable_listeners``.

Three shapes are found in ``backend/``, the kernel and the root servers:

* a ``pkill`` / ``killall`` call -- :data:`LEDGER`: what it kills, and why that
  is JARVIS's own process or something the operator commanded ("close
  Safari");
* a function that lists processes (``process_iter``) and kills, or runs
  ``lsof`` and kills -- :data:`SWEEPS`: each must call the ownership check its
  entry names (``process_identity.may_signal`` or a wrapper of it), so the
  ledger states a fact the test checks, not a promise.

Shell scripts are scanned too (:data:`SHELL_LEDGER`): ``force_permission_refresh.sh``
ran ``killall python3`` and ``killall Python``, every Python on the Mac.

A new site fails here until it is reviewed in; a site that is gone must leave
its ledger, so the ledgers only shrink.
"""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

REPO = Path(__file__).resolve().parents[2]
KILLERS = ("pkill", "killall")
ROOT_SOURCES = ("unified_supervisor.py", "loading_server.py", "run_supervisor.py")
OWNED, COMMANDED = "jarvis-owned", "operator-commanded"

#: path::qualname -> (whose process, what it kills).
LEDGER: Dict[str, Tuple[str, str]] = {
    "backend/core/desktop_close.py::_close_linux": (
        COMMANDED, "the app the operator asked to close, by its exact name (Linux, after wmctrl)"),
    "backend/core/supervisor_singleton.py::_setup_sighup_handler._handle_sighup": (
        OWNED, "this supervisor's own children (pkill -P <own pid>), when psutil is missing"),
    "backend/voice_unlock/objc/server/websocket_server.py::VoiceUnlockWebSocketServer.stop_daemon": (
        OWNED, "JARVIS's own voice-unlock daemon (goes with the voice-unlock removal)"),
    "backend/voice_unlock/startup_integration.py::VoiceUnlockStartup.stop": (
        OWNED, "JARVIS's own voice-unlock server and daemon (goes with the voice-unlock removal)"),
    "unified_supervisor.py::async_main": (
        OWNED, "a previous kernel's children, by JARVIS's own script names (--force takeover)"),
}


def _words(node: ast.AST) -> List[str]:
    """The command words of one argument: a list of strings or a shell string."""
    if isinstance(node, (ast.List, ast.Tuple)):
        return [e.value if isinstance(e, ast.Constant) and isinstance(e.value, str) else "<expr>"
                for e in node.elts]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.split()
    return []


def _command(call: ast.Call) -> List[str]:
    """The command a call runs: ``run([...])``, ``run("...", shell=True)``,
    ``os.system("...")``, or ``create_subprocess_exec("pkill", ...)``."""
    if not call.args:
        return []
    first = _words(call.args[0])
    if len(call.args) > 1 and all(isinstance(a, ast.Constant) for a in call.args[:1]):
        first = [w for a in call.args for w in (_words(a) or ["<expr>"])]
    while first and first[0] == "sudo":
        first = first[1:]
    return first


class _Sites(ast.NodeVisitor):
    def __init__(self) -> None:
        self.scope: List[str] = []
        self.found: List[Tuple[str, List[str]]] = []

    def _enter(self, node: ast.AST) -> None:
        self.scope.append(node.name)  # type: ignore[attr-defined]
        self.generic_visit(node)
        self.scope.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _enter

    def visit_Call(self, node: ast.Call) -> None:
        command = _command(node)
        if command and command[0] in KILLERS:
            self.found.append((".".join(self.scope) or "<module>", command))
        self.generic_visit(node)


def _sources(needles: Tuple[str, ...]) -> Iterator[Tuple[str, ast.Module]]:
    """(repo path, tree) of the kernel, the root servers and ``backend/``,
    for files that mention any of *needles*."""
    roots = [REPO / name for name in ROOT_SOURCES]
    for path in [*roots, *sorted((REPO / "backend").rglob("*.py"))]:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if any(n in text for n in needles):
            yield path.relative_to(REPO).as_posix(), ast.parse(text)


def kill_sites() -> Iterator[Tuple[str, List[str]]]:
    """(path::qualname, command) for every pkill/killall call."""
    for rel, tree in _sources(KILLERS):
        sites = _Sites()
        sites.visit(tree)
        for qualname, command in sites.found:
            yield f"{rel}::{qualname}", command


def test_every_kill_is_reviewed_and_every_review_still_kills():
    found = {site for site, _ in kill_sites()}
    assert found - set(LEDGER) == set(), "a pkill/killall not reviewed into LEDGER"
    assert set(LEDGER) - found == set(), "a LEDGER entry whose kill is gone: remove it"


def test_every_kill_is_jarvis_owned_or_commanded():
    assert {owner for owner, _ in LEDGER.values()} <= {OWNED, COMMANDED}


def test_no_kill_names_an_app_jarvis_does_not_own():
    """The removed kills, by what they named, can never come back."""
    banned = ("Chrome", "afplay", "coreaudiod", "mDNSResponder")
    for site, command in kill_sites():
        assert not any(b in word for b in banned for word in command), (site, command)


def test_nothing_removes_what_the_users_programs_share():
    """``ipcrm`` takes System V semaphores, shared memory and queues away from whoever uses them. Five places ran it on
    everything of the user's at start-up, shutdown and under memory pressure; JARVIS makes none of these (2027-01-01)."""
    assert [rel for rel, _ in _sources(("ipcrm",))] == []


def test_the_detector_sees_every_call_shape():
    """What the ledger is checked against: a kill in each shape is found, and
    a kill only named in a string (a blocklist, a message) is not."""
    source = '''
import asyncio, os, subprocess
def a(): subprocess.run(["pkill", "-f", "x"])
def b(): subprocess.run("killall x", shell=True)
async def c(): await asyncio.create_subprocess_exec("pkill", "-f", "x")
def d(): subprocess.run(["sudo", "killall", "-HUP", "x"])
def e(): os.system("pkill x")
BLOCKED = ["pkill", "killall"]
def f(): print("1. pkill -f x")
'''
    sites = _Sites()
    sites.visit(ast.parse(source))
    assert [q for q, _ in sites.found] == ["a", "b", "c", "d", "e"]


# --- Sweeps: list processes (or lsof a port or file), then kill ----------------

#: Calls that stop a process. ``os.kill(pid, 0)`` is a probe, and a kill of
#: this function's own child (bound from a spawn call) is reaping, not a sweep.
KILL_CALLS = frozenset({"terminate", "kill", "send_signal", "killpg", "suspend"})
#: Calls that list other processes: the table, or who listens on a port.
LISTINGS = frozenset({"process_iter", "net_connections", "listener_pids", "stoppable_listeners"})
SPAWNS = frozenset({"create_subprocess_exec", "create_subprocess_shell", "Popen"})

#: path::qualname -> (what it stops, the ownership check it must call).
SWEEPS: Dict[str, Tuple[str, str]] = {
    "backend/process_cleanup_manager.py::ProcessCleanupManager._kill_non_essential_processes": (
        "JARVIS's own optional services, under memory pressure", "_is_jarvis_process"),
    "backend/process_cleanup_manager.py::ProcessCleanupManager.cleanup_old_instances_on_code_change": (
        "JARVIS processes running stale code", "_is_jarvis_process"),
    "backend/process_cleanup_manager.py::ProcessCleanupManager.cleanup_old_jarvis_processes": (
        "JARVIS processes past their age limit", "_is_jarvis_process"),
    "backend/process_cleanup_manager.py::ProcessCleanupManager.emergency_cleanup_all_jarvis": (
        "every JARVIS process, on the operator's emergency cleanup", "_is_jarvis_process"),
    "backend/process_cleanup_manager.py::prevent_multiple_jarvis_instances": (
        "another JARVIS instance, and our own listener on the port", "stoppable_listeners"),
    "backend/core/trinity_integrator.py::TrinityUnifiedOrchestrator._kill_process_on_port": (
        "our own listener on a port", "stoppable_listeners"),
    "backend/supervisor/cross_repo_startup_orchestrator.py::ProcessOrchestrator._cleanup_stale_process_lsof._run_lsof_and_kill": (
        "a stale listener of ours on a sibling's port", "may_signal"),
    "backend/supervisor/cross_repo_startup_orchestrator.py::ProcessOrchestrator._kill_process_on_port": (
        "a stale listener of ours on a sibling's port", "may_signal"),
    "loading_server.py::_kill_existing_on_port": (
        "an orphaned loading server of ours on its port", "stoppable_listeners"),
    "unified_supervisor.py::ParallelProcessCleaner.cleanup_stale_lock_holders": (
        "an orphaned kernel holding JARVIS's own lock file", "_may_signal"),
    "unified_supervisor.py::ComprehensiveZombieCleanup._verify_and_free_ports": (
        "our own orphan listeners, never one this boot adopted", "owned_by_trinity"),
    "unified_supervisor.py::JarvisSystemKernel._cleanup_stale_port_process": (
        "our own orphan on a port the kernel is about to bind", "stoppable_listeners"),
    "unified_supervisor.py::JarvisSystemKernel._start_websocket_router": (
        "our own stale WebSocket router on its port", "stoppable_listeners"),
    "backend/core/supervisor_singleton.py::_setup_sighup_handler._handle_sighup": (
        "this supervisor's children, then our own orphans on Trinity ports", "may_signal"),
    "backend/supervisor/cross_repo_startup_orchestrator.py::ProcessOrchestrator._cleanup_stale_process_psutil": (
        "a stale listener of ours on a sibling's port", "may_signal"),
}


def _own_nodes(fn: ast.AST) -> List[ast.AST]:
    """The nodes of *fn*'s own body: a nested def is its own site (a lambda,
    run in place, is part of this one)."""
    out: List[ast.AST] = []
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        out.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return out


def _children(nodes: List[ast.AST]) -> set:
    """Names this body binds from a spawn call: its own child processes."""
    own = set()
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            value = node.value.value if isinstance(node.value, ast.Await) else node.value
            if isinstance(value, ast.Call) and _name(value.func) in SPAWNS:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                own |= {t.id for t in targets if isinstance(t, ast.Name)}
    return own


def _name(func: ast.AST) -> str:
    return getattr(func, "attr", getattr(func, "id", ""))


def _is_probe(call: ast.Call) -> bool:
    return (_name(call.func) == "kill" and len(call.args) == 2
            and isinstance(call.args[1], ast.Constant) and call.args[1].value == 0)


def _stops_something(nodes: List[ast.AST]) -> bool:
    """Does this body stop a process other than its own spawned child?"""
    own = _children(nodes)
    for call in (n for n in nodes if isinstance(n, ast.Call)):
        receiver = getattr(call.func, "value", None)
        if isinstance(receiver, ast.Name) and receiver.id in own:
            continue
        if _name(call.func) in KILL_CALLS and not _is_probe(call):
            return True
        if call.args and _words(call.args[0])[:1] == ["kill"]:
            return True
    return False


def _sweeps(nodes: List[ast.AST]) -> bool:
    """Lists processes (or runs lsof), and stops something. A listing passed
    by reference (``to_thread(listener_pids, ...)``) counts as one called."""
    names = {_name(n) for n in nodes if isinstance(n, (ast.Name, ast.Attribute))}
    words = {w for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, str)
             for w in n.value.split()[:1]}
    return bool(names & LISTINGS or "lsof" in words) and _stops_something(nodes)


class _Sweeps(ast.NodeVisitor):
    def __init__(self) -> None:
        self.scope: List[str] = []
        self.found: Dict[str, set] = {}

    def _enter(self, node: ast.AST) -> None:
        self.scope.append(node.name)  # type: ignore[attr-defined]
        if not isinstance(node, ast.ClassDef):
            nodes = _own_nodes(node)
            if _sweeps(nodes):
                self.found[".".join(self.scope)] = {
                    _name(n) for n in nodes if isinstance(n, (ast.Name, ast.Attribute))}
        self.generic_visit(node)
        self.scope.pop()

    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _enter


def sweep_sites() -> Dict[str, set]:
    """path::qualname -> the names its body uses, for every sweep."""
    found: Dict[str, set] = {}
    for rel, tree in _sources((*LISTINGS, "lsof")):
        sweeps = _Sweeps()
        sweeps.visit(tree)
        found.update({f"{rel}::{q}": names for q, names in sweeps.found.items()})
    return found


def test_every_sweep_is_reviewed_and_every_review_still_sweeps():
    found = set(sweep_sites())
    assert found - set(SWEEPS) == set(), "a process sweep not reviewed into SWEEPS"
    assert set(SWEEPS) - found == set(), "a SWEEPS entry whose sweep is gone: remove it"


def test_every_sweep_calls_its_ownership_check():
    """A sweep chooses by ownership, never by words on a command line or a
    port number: the check its entry names is in its own body."""
    found = sweep_sites()
    missing = {site: gate for site, (_, gate) in SWEEPS.items()
               if site in found and gate not in found[site]}
    assert missing == {}, missing


def test_the_sweep_detector_sees_every_shape():
    source = '''
import os, psutil, subprocess, asyncio
def a():
    for p in psutil.process_iter(): p.terminate()
def b(port):
    out = subprocess.run(["lsof", "-ti", f":{port}"]).stdout
    for pid in out.split(): os.kill(int(pid), 15)
def c(port):
    for pid in subprocess.run(["lsof", "-t", port]).stdout.split(): subprocess.run(["kill", "-9", pid])
def d():
    for p in psutil.process_iter(): p.suspend()
def e(port):
    for pid in run(lambda: listener_pids({port})): os.kill(pid, 15)
async def f(port):
    for pid in await asyncio.to_thread(stoppable_listeners, {port}): os.kill(pid, 9)
async def own_child(port):
    proc = await asyncio.create_subprocess_exec("lsof", "-t", port)
    proc.kill()
def probe(pid):
    for p in psutil.process_iter(): os.kill(pid, 0)
def outer():
    for p in psutil.process_iter(): pass
    def inner(): os.kill(1, 15)
'''
    sweeps = _Sweeps()
    sweeps.visit(ast.parse(source))
    assert sorted(sweeps.found) == ["a", "b", "c", "d", "e", "f"]


# --- Shell scripts: pkill / killall, and a port's or a pgrep's PIDs fed to kill --

SHELL_SUFFIXES = (".sh", ".bash", ".zsh", ".command")
SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "site-packages", "__pycache__"})
_SHELL_KILL = re.compile(
    r"(^|[\s;&|(`$])(sudo\s+)?(pkill|killall)(\s|$)"
    r"|xargs(\s+-\S+)*\s+kill(\s|$)"
    r"|kill\b[^#\n]*(\$\(|`)\s*(pgrep|lsof)\b")

#: repo path -> (whose process, what it kills, how many kill lines).
SHELL_LEDGER: Dict[str, Tuple[str, str, int]] = {
    "backend/start_unified_backend.sh": (
        COMMANDED, "whatever holds the backend port, after the operator picks "
                   "'Stop existing backend' at its prompt", 1),
    "backend/voice_unlock/debug_voice_unlock.sh": (
        OWNED, "JARVIS's own voice-unlock server and daemon, by name (goes with the voice-unlock removal)", 4),
    "backend/voice_unlock/start_voice_unlock_system.sh": (
        OWNED, "JARVIS's own voice-unlock server and daemon, by name (goes with the voice-unlock removal)", 3),
    "backend/voice_unlock/test_complete_system.sh": (
        OWNED, "JARVIS's own voice-unlock server and daemon, by name (goes with the voice-unlock removal)", 4),
    "scripts/jarvis_cost_janitor.sh": (
        OWNED, "the Cloud SQL proxy, by name (goes with the GCP removal)", 1),
}


def shell_kill_lines(text: str) -> List[str]:
    """The lines of a shell script that kill: comments are not commands."""
    return [line.strip() for line in text.splitlines()
            if not line.lstrip().startswith("#") and _SHELL_KILL.search(line)]


def _shell_scripts() -> Iterator[Path]:
    for root, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in files:
            if name.endswith(SHELL_SUFFIXES):
                yield Path(root) / name


def shell_kill_sites() -> Dict[str, List[str]]:
    """repo path -> its kill lines, for every shell script that kills."""
    found: Dict[str, List[str]] = {}
    for path in _shell_scripts():
        try:
            lines = shell_kill_lines(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if lines:
            found[path.relative_to(REPO).as_posix()] = lines
    return found


def test_every_shell_kill_is_reviewed_and_counted():
    found = {path: len(lines) for path, lines in shell_kill_sites().items()}
    assert set(found) - set(SHELL_LEDGER) == set(), "a shell script kill not reviewed into SHELL_LEDGER"
    assert set(SHELL_LEDGER) - set(found) == set(), "a SHELL_LEDGER entry whose kills are gone: remove it"
    grown = {p: (n, SHELL_LEDGER[p][2]) for p, n in found.items() if n != SHELL_LEDGER[p][2]}
    assert grown == {}, "kill lines changed (found, reviewed): review them and set the count"
    assert {owner for owner, _, _ in SHELL_LEDGER.values()} <= {OWNED, COMMANDED}


def test_no_shell_kill_names_an_interpreter_or_an_app_jarvis_does_not_own():
    banned = re.compile(r"(pkill|killall)(\s+-\S+)*\s+[\"']?(python3?|Python|node|Chrome|Google Chrome|afplay)[\"']?(\s|$)")
    offending = {p: line for p, lines in shell_kill_sites().items() for line in lines if banned.search(line)}
    assert offending == {}, offending


def test_the_shell_detector_sees_every_shape():
    script = "\n".join([
        "pkill -f x",                         # found
        "sudo killall -HUP x",                # found
        "foo && killall x",                   # found
        "lsof -ti:8000 | xargs kill -9",      # found
        "lsof -ti:8000 | xargs -r kill",      # found
        "kill -9 $(pgrep -f x)",              # found
        "kill `lsof -t -i:8000`",             # found
        "# pkill -f x",                       # a comment
        "echo use killall_safe",              # a word that only starts with killall
        "kill $WS_PID",                       # our own child, by its PID
    ])
    assert len(shell_kill_lines(script)) == 7

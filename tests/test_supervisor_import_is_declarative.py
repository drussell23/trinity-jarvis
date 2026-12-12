"""Importing unified_supervisor defines things; it starts, probes and claims nothing.

Measured 2026-11-10 (~/Library/Logs/JARVIS/loop-stalls.log, dumps 5 and 6):
the kernel runs this file as ``__main__``; 40 files import it by name at call
time. Python did not know those were the same file, so the first
``from unified_supervisor import ...`` EXECUTED the whole module again inside
the live kernel -- and its boot blocks with it. ``_fast_kernel_check()``
opened a blocking socket to the kernel's own IPC server from the event loop
that serves it: the loop wedged for 3.83s and 13.89s.
"""
from __future__ import annotations

import ast
import subprocess
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SOURCE = (REPO / "unified_supervisor.py").read_text()
TREE = ast.parse(SOURCE)

#: Actions that belong to a LAUNCH. Each may run at module level only for the
#: entry point.
BOOT_ACTIONS = {
    "_ensure_venv_python",                  # may re-exec the process
    "_fast_kernel_check",                   # probes the running kernel's socket; may exit
    "start_session_log",                    # claims the supervisor's session log
    "declare_role",                         # declares this process LAUNCHING / CONTROL
    "_register_early_shutdown_handlers",    # installs signal / exit handlers
    "_log_import_audit",                    # the kernel's boot report
}


def _called(node: ast.AST) -> set:
    names = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            fn = sub.func
            names.add(fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", ""))
    return names


def _entry_point_only(stmt: ast.stmt) -> bool:
    if not isinstance(stmt, ast.If):
        return False
    test = ast.unparse(stmt.test)
    return "_KERNEL_ENTRYPOINT" in test or "__name__" in test


def test_every_boot_action_at_module_level_is_for_the_entry_point_only():
    definitions = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    ungated = []
    for stmt in TREE.body:
        if isinstance(stmt, definitions):
            continue                         # defining a boot action is not running it
        hit = _called(stmt) & BOOT_ACTIONS
        if hit and not _entry_point_only(stmt):
            ungated.append((stmt.lineno, sorted(hit)))
    assert ungated == [], f"boot actions run on import: {ungated}"


def test_every_boot_action_is_still_run_by_the_entry_point():
    """Gated, not deleted: a launch still does all of them."""
    gated = set()
    for stmt in TREE.body:
        if _entry_point_only(stmt):
            gated |= _called(stmt) & BOOT_ACTIONS
    assert gated == BOOT_ACTIONS


def test_cli_signal_masking_reads_argv_only_for_the_entry_point():
    line = next(l for l in SOURCE.splitlines() if l.startswith("_is_cli_mode ="))
    assert "_KERNEL_ENTRYPOINT and" in line


def test_the_running_script_is_published_as_the_module_after_the_headless_handoff():
    alias = SOURCE.index('modules.setdefault("unified_supervisor"')
    headless = SOURCE.index("raise SystemExit(_headless_main())")
    first_boot_action = SOURCE.index("\nif _KERNEL_ENTRYPOINT:\n    _ensure_venv_python()")
    # --headless leaves the script half-loaded on purpose: it must not have
    # been published as the module by then. Everything else comes after.
    assert headless < alias < first_boot_action


def test_one_module_object_whether_run_or_imported(tmp_path):
    """The two rules, exercised: a script that is also imported by name gets
    ONE set of globals, and its boot action runs once."""
    (tmp_path / "kernel_like.py").write_text(textwrap.dedent('''
        import sys
        _KERNEL_ENTRYPOINT = __name__ == "__main__"
        if _KERNEL_ENTRYPOINT:
            sys.modules.setdefault("kernel_like", sys.modules[__name__])
        BOOTS = []
        REGISTRY = {}
        if _KERNEL_ENTRYPOINT:
            BOOTS.append("boot")
        def caller():
            from kernel_like import BOOTS as b, REGISTRY as r   # a call-time import, as 40 files do
            return b is BOOTS, r is REGISTRY, len(b)
        if __name__ == "__main__":
            print(caller())
    '''))
    out = subprocess.run([sys.executable, "kernel_like.py"], cwd=tmp_path, capture_output=True, text=True)
    assert out.stdout.strip() == "(True, True, 1)", out.stdout + out.stderr


def test_without_the_rules_the_script_runs_twice(tmp_path):
    """The failure itself, so the test above cannot pass vacuously."""
    (tmp_path / "kernel_like.py").write_text(textwrap.dedent('''
        BOOTS = []
        BOOTS.append("boot")
        def caller():
            from kernel_like import BOOTS as b
            return b is BOOTS, len(b)
        if __name__ == "__main__":
            print(caller())
    '''))
    out = subprocess.run([sys.executable, "kernel_like.py"], cwd=tmp_path, capture_output=True, text=True)
    assert out.stdout.strip() == "(False, 1)", out.stdout + out.stderr


def test_importing_the_shutdown_hook_installs_no_handlers():
    """It registered SIGTERM/SIGINT/atexit handlers in whatever process
    imported it. Registration is the entry point's explicit act."""
    probe = textwrap.dedent('''
        import atexit, os, signal, sys
        sys.path[:0] = [os.getcwd(), os.path.join(os.getcwd(), "backend")]
        seen = []
        real_signal, real_atexit = signal.signal, atexit.register
        signal.signal = lambda n, h: (seen.append("signal"), real_signal(n, h))[1]
        atexit.register = lambda f, *a, **k: (seen.append("atexit:" + getattr(f, "__module__", "?")), real_atexit(f, *a, **k))[1]
        import backend.scripts.shutdown_hook as hook
        mine = [s for s in seen if s == "signal" or s.endswith("shutdown_hook")]
        print("IMPORT", mine)
        hook.register_handlers()
        print("REGISTER", "signal" in seen)
    ''')
    out = subprocess.run([sys.executable, "-c", probe], cwd=REPO, capture_output=True, text=True, timeout=120)
    lines = {l.split(" ", 1)[0]: l.split(" ", 1)[1] for l in out.stdout.splitlines() if l.startswith(("IMPORT", "REGISTER"))}
    assert lines.get("IMPORT") == "[]", out.stdout + out.stderr[-600:]
    assert lines.get("REGISTER") == "True", out.stdout + out.stderr[-600:]


def test_importing_the_supervisor_starts_no_process():
    """2026-11-28: importing this file ran a numpy probe in a child Python, so
    every module that imported it (30 test modules among them) started a
    process -- and pytest's import guard (tests/desktop_guard.py) failed the
    collection, interrupting the whole session. Whether numpy is installed is
    read from its spec; whether it works is the boot preload's one probe."""
    probe = textwrap.dedent("""
        import sys
        sys.path.insert(0, ".")
        started = []
        def hook(event, args):
            if event in ("subprocess.Popen", "os.posix_spawn", "os.spawn", "os.exec", "os.system", "os.fork"):
                started.append(f"{event}: {str(args[:2])[:200]}")
        sys.addaudithook(hook)
        import unified_supervisor as us
        print("SPAWNS", len(started))
        for line in started:
            print("STARTED", line)
        print("NUMPY", us.NUMPY_AVAILABLE)
    """)
    out = subprocess.run([sys.executable, "-B", "-c", probe], cwd=REPO, capture_output=True, text=True, timeout=120)
    assert "SPAWNS 0" in out.stdout, out.stdout[-2000:] + out.stderr[-2000:]
    assert "NUMPY True" in out.stdout                 # installed here: the flag still says so


def test_the_preload_is_the_one_numpy_probe_and_clears_the_flag_when_it_fails():
    # Every line of the probe's script sits inside a function or a class: none runs at import.
    probe_lines = [i for i, line in enumerate(SOURCE.splitlines(), 1) if "np.zeros(64" in line]
    defined = [(n.lineno, n.end_lineno) for n in TREE.body
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    assert probe_lines and all(any(a <= i <= b for a, b in defined) for i in probe_lines), probe_lines
    assert SOURCE.count('_native_probe("numpy"') == 1
    preload = SOURCE[SOURCE.index('_native_probe("numpy"'):][:900]
    assert 'globals()["NUMPY_AVAILABLE"] = False' in preload and "_record_import_failure" in preload

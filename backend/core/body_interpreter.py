"""The Body's interpreter: every entry point that runs JARVIS code runs it in one.

The kernel (``unified_supervisor.py``) and the O+V cockpit (``ov``) are both
started by hand from whatever ``python`` a shell finds. The kernel moved
itself into the project's venv before anything else ran; ``ov`` did not, so
on 2026-12-02 the cockpit -- installed into a pyenv interpreter -- booted an
O+V under that interpreter, with its own packages, beside a kernel running in
``~/.jarvis/venv``. One trampoline now serves both: :func:`ensure`.

What it decides, in order (unchanged from the kernel's own, which this is):

* ``JARVIS_SKIP_VENV_CHECK=1``, or a process that was already relaunched
  (``_JARVIS_VENV_REEXEC``): stay.
* The candidates (:func:`venv_python_candidates`): ``JARVIS_BODY_VENV``, the
  hermetic venv ``trinity bootstrap-env`` builds, then the repo's ``venv`` /
  ``.venv``; the first that exists is the Body's.
* Already inside it (``sys.prefix`` identity): stay. Otherwise, unless the
  operator named one, ask ``interpreter_fitness`` whether the venv is at
  least as fit as this interpreter for the modules the kernel declares it
  needs; a less fit venv never captures the process.
* Windows also relaunches for UTF-8 mode.

The relaunch replaces this process (POSIX ``exec``) so the terminal's Ctrl+C
reaches the program itself (:func:`hand_terminal_to`).

Standard library only, and loadable by file path: the kernel runs this before
anything in the repo is importable.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, List, Optional, Sequence

#: Set on the relaunch: a process never relaunches twice, whatever it finds.
REEXEC_ENV = "_JARVIS_VENV_REEXEC"
SKIP_ENV = "JARVIS_SKIP_VENV_CHECK"
BODY_VENV_ENV = "JARVIS_BODY_VENV"
#: The file whose declared imports define what the Body's interpreter must hold.
KERNEL_FILE = "unified_supervisor.py"


def hand_terminal_to(argv: Sequence[str], env: Optional[Any] = None) -> int:
    """This process's place in its terminal goes to *argv*: what the user types
    there (Ctrl+C, the terminal closing) reaches that program and nothing in
    between.

    POSIX replaces this process (exec): it never returns. A waiting parent is
    not the same thing -- the terminal's Ctrl+C goes to every process in the
    foreground group, and ``subprocess.call`` answers it by killing its child
    0.25 s later. 2026-11-28, live: the terminal that ran ``--restart`` waited
    on its viewer that way, so Ctrl+C killed the viewer before it had asked
    the kernel to stop, and JARVIS kept running with no terminal.

    Windows has no exec (``os.execv`` starts a new process and ends this one,
    so the prompt returns while the program still owns the console): there
    this process waits, leaves console Ctrl+C to the program, and returns its
    exit status."""
    import signal
    import subprocess
    argv = list(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()          # exec loses what has not left the buffer
        except Exception:  # noqa: BLE001
            pass
    if sys.platform != "win32":
        if env is None:
            os.execv(argv[0], argv)
        os.execve(argv[0], argv, env)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    return subprocess.call(argv, env=env)


def _load(script_dir: Path, relative: str, name: str) -> Any:
    """A repo module loaded by its path (nothing is importable yet)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, script_dir / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module          # its dataclasses look themselves up here
    spec.loader.exec_module(module)
    return module


def hermetic_venv_root(script_dir: Path) -> Optional[Path]:
    """Where `trinity bootstrap-env` keeps the hermetic venv, from its own
    definition (``trinity_env.venv_dir``; ``JARVIS_VENV_DIR`` overrides).
    None when it cannot be asked. NEVER raises."""
    try:
        return Path(_load(script_dir, "backend/core/ouroboros/cli/trinity_env.py",
                          "_jarvis_trinity_env").venv_dir())
    except Exception:  # noqa: BLE001 -- without it, the repo-local candidates remain
        return None


def venv_python_candidates(script_dir: Path) -> List[Path]:
    """Interpreters of the project venv, in preference order, for this OS.

    ``JARVIS_BODY_VENV`` names the Body's venv explicitly (the Windows
    launcher honours the same variable and default). Without it, the hermetic
    venv comes first, then repo-local ``venv`` / ``.venv``, in the platform's
    layout (``bin/`` vs ``Scripts\\``)."""
    roots: List[Path] = []
    explicit = os.environ.get(BODY_VENV_ENV, "").strip()
    if explicit:
        roots.append(Path(explicit).expanduser())
    hermetic = hermetic_venv_root(script_dir)
    if hermetic is not None and not explicit:
        roots.append(hermetic)
    roots += [script_dir / "venv", script_dir / ".venv"]
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        if local_app_data and not explicit:
            roots.append(Path(local_app_data) / "JARVIS" / "venvs" / "body")
        names = [("Scripts", "python.exe")]
    else:
        names = [("bin", "python3"), ("bin", "python")]
    return [root / folder / exe for root in roots for folder, exe in names]


def sync_body_environment(script_dir: Path, venv_python: Path, label: str) -> None:
    """Bring the venv in step with its requirements file before code runs in
    it (``body_environment.sync``): a package added to the file after the
    venv was created never reached it. Never fatal: a missing ability is the
    pre-flight checklist's to report."""
    try:
        _load(script_dir, "backend/core/body_environment.py", "_jarvis_body_environment").sync(venv_python)
    except Exception as exc:  # noqa: BLE001 -- the venv runs as it is
        print(f"[{label}] venv requirements check unavailable: {exc}")


def fittest_interpreter(script_dir: Path, venv_python: Path, label: str) -> Any:
    """Whether to leave this interpreter for the project venv, judged by what
    each can import of the modules the kernel declares it needs
    (``interpreter_fitness``). None when the question cannot be asked: the
    venv then keeps its precedence."""
    try:
        fitness = _load(script_dir, "backend/core/interpreter_fitness.py", "_jarvis_interpreter_fitness")
        return fitness.choose(Path(sys.executable), venv_python,
                              fitness.declared_imports((script_dir / KERNEL_FILE).resolve(), script_dir))
    except Exception as exc:  # noqa: BLE001 -- the venv keeps its precedence
        print(f"[{label}] interpreter fitness check unavailable: {exc}", flush=True)
        return None


def ensure(script_dir: Path, relaunch: Sequence[str], *, label: str) -> None:
    """Run in the Body's interpreter (module docstring): return when this one
    is it, else relaunch with ``[interpreter, *flags, *relaunch]`` and never
    return on POSIX (on Windows, exit with the program's status).
    *relaunch* is what follows the interpreter: the script path and its
    arguments, or ``-m <module>`` and its arguments. *label* prefixes what is
    said ("KERNEL", "OV")."""
    if os.environ.get(SKIP_ENV) == "1":
        return
    if os.environ.get(REEXEC_ENV) == "1":         # already relaunched once: never loop
        return
    script_dir = Path(script_dir).resolve()
    venv_python = next((c for c in venv_python_candidates(script_dir) if c.exists()), None)
    if venv_python is not None:
        sync_body_environment(script_dir, venv_python, label)
    venv_root = None
    if venv_python is not None:
        try:
            venv_root = venv_python.parent.parent.resolve()
        except Exception:  # noqa: BLE001
            venv_root = venv_python.parent.parent

    def inside_venv() -> bool:
        if venv_root is None:
            return True  # No project venv: the current interpreter is the one to use.
        # Interpreter identity: a venv interpreter's sys.prefix IS the venv root.
        try:
            return Path(getattr(sys, "prefix", "")).resolve() == venv_root
        except Exception:  # noqa: BLE001
            return False

    wrong_interpreter = not inside_venv()
    if wrong_interpreter and not os.environ.get(BODY_VENV_ENV, "").strip():
        choice = fittest_interpreter(script_dir, venv_python, label)  # type: ignore[arg-type]
        if choice is not None and not choice.switch:
            print(f"[{label}] Staying on {sys.executable}: {choice.reason}", flush=True)
            wrong_interpreter = False
    needs_utf8 = sys.platform == "win32" and not sys.flags.utf8_mode
    if not wrong_interpreter and not needs_utf8:
        return

    target = venv_python if wrong_interpreter else Path(sys.executable)
    if wrong_interpreter:
        print(f"[{label}] Detected system Python without venv packages")
        print(f"[{label}] Current: {sys.executable}")
        print(f"[{label}] Switching to: {target}")
        os.environ["VIRTUAL_ENV"] = str(venv_root)
        os.environ["PYTHONNOUSERSITE"] = "1"
        venv_bin = str(target.parent)  # type: ignore[union-attr]
        existing_path = os.environ.get("PATH", "")
        os.environ["PATH"] = f"{venv_bin}{os.pathsep}{existing_path}" if existing_path else venv_bin
        os.environ["PYTHONPATH"] = os.pathsep.join(
            p for p in (str(script_dir), str(script_dir / "backend"),
                        os.environ.get("PYTHONPATH", "")) if p
        )
    os.environ[REEXEC_ENV] = "1"

    flags = ["-X", "utf8"] if sys.platform == "win32" else []
    code = hand_terminal_to([str(target)] + flags + list(relaunch))
    # POSIX never returns. Windows: the child's status, passed through
    # unchanged; it reports an unsigned 32-bit NTSTATUS (0xC0000005) while
    # os._exit takes a C int -- the same 32 bits, signed.
    width = 1 << 32
    code = int(code) % width
    os._exit(code - width if code >= width >> 1 else code)


__all__ = ["BODY_VENV_ENV", "KERNEL_FILE", "REEXEC_ENV", "SKIP_ENV", "ensure", "fittest_interpreter",
           "hand_terminal_to", "hermetic_venv_root", "sync_body_environment", "venv_python_candidates"]

"""A shell command never takes over the user's input: no app driven, no key or
click posted, no app brought to the front, no clipboard read or written.

WHY
---
2026-11-24, 22:05 (live session): Hands could not press Return in TextEdit,
so the planner asked ``run_command`` for ``osascript -e 'tell application
"TextEdit" to activate' -e 'tell application "System Events" to keystroke
"a" using command down' ...``. The safety classifier called it yellow and it
ran: it took the front app and the keyboard, around every guard Hands keeps
(secure input, the lock, the irreversible-action barrier, never taking the
cursor). Driving an app is Hands' work, through the app's own controls.

TWO LAYERS
----------
1. **What the command says** (:func:`refusal`): the command's structure
   (``system_control.shell_structure``), each program found behind its
   wrappers (``sudo``, ``env``, ``xargs``, ``find -exec``, ``sh -c``), is
   refused when
     * the program exists to drive apps or input (``command_policy.input_control.programs``:
       ``osascript`` -- AppleScript and JXA alike -- ``open``, ``cliclick``,
       the clipboard tools ...);
     * an interpreter's inline code reaches a GUI or input interface -- read as
       Python syntax for Python (its imports, ``__import__``/``importlib``
       with a name it computes, ``exec``/``eval``/``compile``, the programs
       it names in a literal), by the interfaces it names for any other
       language;
     * an interpreter or shell runs code that cannot be read: piped into it
       (``... | base64 -d | python3``), or redirected into it.
   It is refused before the safety gate is asked: never yellow, never
   approved by a person, since it is never Hands' way.
2. **What the command can reach** (:func:`sandboxed`, :func:`direct_pipeline`):
   every command runs in the shell inside a sandbox profile (``sandbox-exec``)
   that denies sending Apple Events, connecting to the window server (where
   posted keys and clicks go), the clipboard, the HID event client and
   launching apps -- code the first layer could not see through is stopped by
   the operating system. The one exception is a plain ``|`` pipeline of the
   few readers macOS will not run sandboxed (setuid ``ps``/``top``; the
   window-server reader ``system_profiler``) and the plain readers they are
   piped into: started directly, no shell, the system's own binaries, with
   a stripped environment and the system PATH.

Every list is the policy file's (``command_policy``). An unreadable policy
refuses the command: a check that cannot be made is not passed.
"""
from __future__ import annotations

import ast
import logging
import os
import re
import shutil
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: Where Hands is: said in every refusal, so the brain asks it instead.
REDIRECT = ("Driving an app, pressing keys, clicking, bringing an app to the front or using the clipboard "
            "is done with the app's own controls (operate_app), and moving a window to a display with "
            "move_window -- never by a shell command.")


class PolicyUnreadable(RuntimeError):
    """``command_policy`` could not be read: nothing is run."""


def policy() -> Dict[str, Any]:
    """``command_policy`` from the policy file. Raises :class:`PolicyUnreadable`."""
    try:
        from backend.core import policy_file

        found = policy_file.section("command_policy") or {}
    except Exception as exc:  # noqa: BLE001
        raise PolicyUnreadable(f"{type(exc).__name__}: {exc}") from exc
    if not isinstance(found.get("input_control"), dict) or not isinstance(found.get("containment"), dict):
        raise PolicyUnreadable("command_policy names no input_control or containment")
    return found


def _names(values: Any) -> Tuple[str, ...]:
    return tuple(str(v) for v in values or () if str(v))


def _program(word: str) -> str:
    """A program's name as policy lists it: its file's name, a version suffix
    dropped (``/usr/bin/python3.11`` is ``python``)."""
    name = os.path.basename(str(word or ""))
    return re.sub(r"[0-9.]+$", "", name) or name


def program_at(argv: Sequence[str], control: Optional[Dict[str, Any]] = None) -> Optional[int]:
    """Where the program *argv* really runs is: past the wrappers that run the
    next word (``sudo -u root``, ``env X=1``, ``nice -n 5`` --
    ``command_policy.input_control.wrappers``). None when it names none.
    Raises :class:`PolicyUnreadable`."""
    control = control if control is not None else policy()["input_control"]
    wrappers = set(_names(control.get("wrappers")))
    valued = set(_names(control.get("wrapper_options_with_value")))
    operands = control.get("wrapper_operands") or {}
    i, owed = 0, 0
    while i < len(argv):
        word = str(argv[i])
        if owed and not word.startswith("-"):
            owed -= 1                                   # timeout 5 ...: the 5 is timeout's
            i += 1
        elif _program(word) in wrappers or (i > 0 and "=" in word and not word.startswith("-")):
            owed = int(operands.get(_program(word), 0)) if isinstance(operands, dict) else 0
            i += 1
        elif i > 0 and word.startswith("-"):
            i += 2 if word in valued else 1
        else:
            break
    return i if i < len(argv) else None


def _nested(argv: Sequence[str], control: Dict[str, Any]) -> Tuple[Optional[int], List[List[str]]]:
    """Where the program of *argv* is (:func:`program_at`), and the commands it
    was handed to run itself (``xargs osascript``, ``find -exec open {} +``)."""
    i = program_at(argv, control)
    if i is None:
        return None, []
    handed: List[List[str]] = []
    runners = control.get("runners") or {}
    spec = runners.get(_program(argv[i])) if isinstance(runners, dict) else None
    if isinstance(spec, dict):
        starts = set(_names(spec.get("command_after")))
        ends = set(_names(spec.get("command_ends")))
        rest = list(argv[i + 1:])
        if spec.get("command_is_rest"):
            # xargs [options] command args: the first word that is not an option (or an option's value)
            vals = set(_names(spec.get("options_with_value")))
            j = 0
            while j < len(rest) and rest[j].startswith("-"):
                j += 2 if rest[j] in vals else 1
            if j < len(rest):
                handed.append(rest[j:])
        for k, word in enumerate(rest):
            if word in starts:
                tail = rest[k + 1:]
                stop = next((m for m, w in enumerate(tail) if w in ends), len(tail))
                if tail[:stop]:
                    handed.append(tail[:stop])
    return i, handed


def _literals(node: Any) -> List[str]:
    """The string literals an argument is made of (a string, or a list/tuple of them)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple)):
        return [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return []


def _python_reach(code: str, control: Dict[str, Any], depth: int = 0) -> str:
    """What *code* (Python) reaches that drives input, or "", read as Python:
    what it imports (statically, or by a name it gives ``__import__`` /
    ``importlib.import_module``), the code it hands ``exec``/``eval``/
    ``compile`` (read in turn; code it computes cannot be), and the programs
    the calls that run commands are given (``subprocess``, ``os.system``)."""
    modules = {m.casefold() for m in _names(control.get("gui_modules"))}
    importers = set(_names(control.get("python_import_calls")))
    evaluators = set(_names(control.get("python_eval_calls")))
    runners = set(_names(control.get("python_command_calls")))
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return "has Python that could not be read"
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            for name in names:
                if name.split(".")[0].casefold() in modules:
                    return f"uses {name} from Python, an interface that drives input"
        elif isinstance(node, ast.Call):
            func = node.func
            called = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            given = [v for a in node.args for v in _literals(a)]
            if called in importers:
                if not given:
                    return f"imports a module in Python by a name it computes ({called})"
                if any(v.split(".")[0].casefold() in modules for v in given):
                    return f"uses {given[0]} from Python, an interface that drives input"
            elif called in evaluators:
                if not given or len(given) != len(node.args):
                    return f"runs Python code it computes ({called})"
                if depth >= int(control.get("max_nesting") or 0):
                    return "nests code deeper than can be read"
                for inner in given:
                    reached = _python_reach(inner, control, depth + 1)
                    if reached:
                        return reached
            elif called in runners:
                for value in given:
                    reached = _command_text_reach(value, control)
                    if reached:
                        return reached
    return ""


def _token_reach(code: str, control: Dict[str, Any]) -> str:
    """What *code* (any other language) names that drives input, or ""."""
    folded = code.casefold()
    for token in _names(control.get("gui_tokens")):
        if token.casefold() in folded:
            return f"names {token}, an interface that drives input"
    return ""


def _command_text_reach(text: str, control: Dict[str, Any]) -> str:
    """Whether *text* -- handed to a call that runs a command -- runs a program
    that drives input: every word standing where a program does (the start,
    or after a joiner) is checked, past its wrappers."""
    programs = set(_names(control.get("programs")))
    for segment in re.split(r"[;|&\n]+|\$\(|`", text):
        words = segment.split()
        at = program_at(words, control) if words else None
        if at is not None and _program(words[at]) in programs:
            return f"runs {_program(words[at])}, which drives apps or input"
    return ""


def _inline_code(argv: Sequence[str], at: int, spec: Dict[str, Any]) -> Tuple[Optional[str], bool]:
    """``(inline code or None, reads code from stdin)`` for an interpreter's argv."""
    flags = set(_names(spec.get("inline")))
    rest = list(argv[at + 1:])
    for k, word in enumerate(rest):
        for flag in flags:
            if word == flag and k + 1 < len(rest):
                return rest[k + 1], False
            if word.startswith(flag) and len(word) > len(flag) and not word.startswith("--") and len(flag) == 2:
                return word[len(flag):], False                  # python -cCODE
    operands = [w for w in rest if not w.startswith("-") or w == "-"]
    return None, (not operands or operands[0] == "-")


def refusal(plan: Any, *, depth: int = 0) -> str:
    """Why a command of *plan* would take over the user's input -- in words, with
    :data:`REDIRECT` -- or "" when it would not. Raises :class:`PolicyUnreadable`."""
    found = policy()
    control = found["input_control"]
    reason = _refused(plan, control, depth)
    return f"it {reason}. {REDIRECT}" if reason else ""


def _refused(plan: Any, control: Dict[str, Any], depth: int) -> str:
    from system_control.shell_structure import ShellStructureError, parse

    programs = set(_names(control.get("programs")))
    interpreters = control.get("interpreters") or {}
    shells = set(_names(control.get("shells")))
    commands = list(plan.commands)
    joiners = list(getattr(plan, "joiners", ()) or ())
    for index, command in enumerate(commands):
        argv = [str(w) for w in command.argv]
        piped_in = index > 0 and joiners[index - 1] == "|"
        fed = piped_in or any(r.op in ("<", "<&") for r in command.redirects)
        pending = [argv]
        while pending:
            words = pending.pop()
            at, handed = _nested(words, control)
            pending.extend(handed)
            if at is None:
                continue
            name = _program(words[at])
            if name in programs:
                return f"runs {name}, which drives apps or input"
            builtins = _names(control.get("shell_builtins_running_code"))
            if name in shells or name in builtins:
                script = None
                if name in builtins:
                    script = " ".join(words[at + 1:])
                else:
                    # -c, alone or among other one-letter flags (bash -lc '...')
                    flag = next((k for k in range(at + 1, len(words)) if words[k].startswith("-")
                                 and not words[k].startswith("--") and "c" in words[k][1:]), None)
                    if flag is not None:
                        script = words[flag + 1] if flag + 1 < len(words) else ""
                if script is not None:
                    if depth >= int(control.get("max_nesting") or 0):
                        return "nests shells deeper than can be read"
                    try:
                        inner = parse(script)
                    except ShellStructureError as exc:
                        return f"hands a shell a script that cannot be read ({exc.reason})"
                    reason = _refused(inner, control, depth + 1)
                    if reason:
                        return reason
                elif fed and not [w for w in words[at + 1:] if not w.startswith("-")]:
                    return f"pipes code into {name}, which cannot be read before it runs"
                continue
            spec = interpreters.get(name) if isinstance(interpreters, dict) else None
            if isinstance(spec, dict):
                code, from_stdin = _inline_code(words, at, spec)
                if code is None and spec.get("program_is_first_operand"):
                    operands = [w for w in words[at + 1:] if not w.startswith("-")]
                    code, from_stdin = (operands[0], False) if operands else (None, from_stdin)
                if code is not None:
                    reached = (_python_reach(code, control) if spec.get("family") == "python"
                               else _token_reach(code, control))
                    if reached:
                        return reached
                elif from_stdin and fed:
                    return f"pipes code into {name}, which cannot be read before it runs"
    return ""


# -- the second layer --------------------------------------------------------------------------

def _protected(path: str, containment: Dict[str, Any]) -> bool:
    real = os.path.realpath(path)
    return any(real == d or real.startswith(d.rstrip("/") + "/") for d in _names(containment.get("system_dirs")))


def system_path() -> str:
    """The PATH a command runs with outside the sandbox: the protected system
    folders only (``command_policy.containment.system_dirs``)."""
    return ":".join(_names(policy()["containment"].get("system_dirs")))


def direct_pipeline(plan: Any) -> Optional[List[List[str]]]:
    """The stages of *plan* as programs to start directly -- no shell, outside
    the sandbox -- or None: it runs in the shell, inside the sandbox.

    Only a plain pipeline (``|`` alone joins it) qualifies, every stage of it:
    a program the policy names as running outside the sandbox
    (``command_policy.containment.uncontained``: the setuid ``ps``/``top``, the
    window-server reader ``system_profiler``, the plain readers they are piped
    into), the system's own copy (resolved in the protected system folders
    alone, never by the caller's PATH), with no wrapper, no redirection, no
    variable set for it, and no flag the policy names for it
    (``uncontained_flags_refused``: ``sort -o`` writes a file). Exemption is by
    name, never by folder: ``git`` aliases, ``sqlite3 .shell`` and ``ssh
    ProxyCommand`` run code. Raises :class:`PolicyUnreadable`."""
    found = policy()
    kept = found["containment"]
    outside = set(_names(kept.get("uncontained")))
    refused_flags = kept.get("uncontained_flags_refused") or {}
    if any(j != "|" for j in getattr(plan, "joiners", ()) or ()):
        return None
    path = system_path()
    stages: List[List[str]] = []
    for command in plan.commands:
        argv = [str(w) for w in command.argv]
        if not argv or command.redirects or command.env:
            return None
        name = _program(argv[0])
        if name not in outside or name != os.path.basename(argv[0]).rstrip("0123456789."):
            return None
        where = shutil.which(argv[0], path=path) if "/" not in argv[0] else argv[0]
        if where is None or not _protected(where, kept):
            return None
        flags = _names(refused_flags.get(name) if isinstance(refused_flags, dict) else ())
        if any(word == flag or word.startswith(flag + "=") or (flag.startswith("-") and not flag.startswith("--")
                                                                and len(flag) == 2 and word.startswith(flag))
               for word in argv[1:] for flag in flags):
            return None
        stages.append([os.path.realpath(where), *argv[1:]])
    return stages or None


def direct_environment(env: Dict[str, str]) -> Dict[str, str]:
    """*env* as a direct pipeline runs with: only the variables the policy keeps
    (``command_policy.containment.uncontained_env``), the system PATH."""
    keep = set(_names(policy()["containment"].get("uncontained_env")))
    out = {k: v for k, v in env.items() if k in keep}
    out["PATH"] = system_path()
    return out


def sandboxed(argv: List[str]) -> List[str]:
    """*argv* inside the sandbox profile the policy declares
    (``command_policy.containment.deny``). Raises :class:`PolicyUnreadable`."""
    kept = policy()["containment"]
    rules = _names(kept.get("deny"))
    if not rules:
        raise PolicyUnreadable("command_policy.containment.deny names nothing to deny")
    profile = "\n".join(["(version 1)", "(allow default)", *rules])
    return [str(kept.get("sandbox_exec") or ""), "-p", profile, *argv]


__all__ = ["PolicyUnreadable", "REDIRECT", "direct_environment", "direct_pipeline", "policy", "program_at", "refusal",
           "sandboxed", "system_path"]

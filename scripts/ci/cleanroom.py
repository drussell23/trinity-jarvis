"""cleanroom -- start one test command from an empty environment and only what the policy names.

    python -m scripts.ci.cleanroom --scratch DIR [--policy FILE] -- COMMAND [ARG...]

The environment a test file runs in is declared once, in ``brain_selection_policy.yaml ->
ci.runtime_env``, and this is the one place that builds it, for the comparison engine on the Mac
and for the shards on GitHub's machines alike. Nothing else of the caller's shell reaches the
test: on 2026-12-12 a profile exporting JARVIS_REPO_PATH made 13 battle_test files write into an
old checkout and pass on the Mac, where GitHub's machines failed them.

- ``pass_through`` names are copied from the caller's environment when it has them.
- ``set`` names get their declared values.
- ``comparison.thread_caps`` are set (``--uncapped``: not, for a file that tests threads); a caller
  may pass its own value for one of those names.
- ``per_file_dirs`` names each get a new empty folder inside ``--scratch`` (the caller's to remove).

``--policy`` defaults to this tree's own policy file; a comparison runs main's launcher with
main's policy for both of its sides (``--cwd`` names the side's tree the command starts in), so
both start in one environment. The command replaces this process (``exec``): the caller's
signals, timeouts and exit codes reach it directly. A policy without the section is refused
(exit 78), never run in an environment no one declared.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

#: The process exit code for a configuration that cannot be used (sysexits EX_CONFIG).
EX_CONFIG = 78
REPO = Path(__file__).resolve().parents[2]
POLICY = REPO / "backend" / "core" / "ouroboros" / "governance" / "brain_selection_policy.yaml"


class Undeclared(ValueError):
    """The policy does not declare the environment a test file starts in."""


def runtime_env(policy: Mapping[str, Any]) -> Dict[str, Any]:
    """The ``ci.runtime_env`` section of a parsed *policy*, checked for its three parts."""
    section = ((policy.get("ci") or {}).get("runtime_env")) or {}
    missing = [part for part in ("pass_through", "set", "per_file_dirs") if part not in section]
    if missing:
        raise Undeclared(f"brain_selection_policy.yaml has no ci.runtime_env {', '.join(missing)}")
    return section


def build(policy: Mapping[str, Any], caller: Mapping[str, str], scratch: Path, *, capped: bool = True) -> Dict[str, str]:
    """The environment one test file starts in: nothing of *caller* but the declared names.
    *capped* False leaves the thread caps off (a file marked ``pytest.mark.multithreaded``)."""
    section = runtime_env(policy)
    declared = ((policy.get("comparison") or {}).get("thread_caps") or {}) if capped else {}
    caps = {str(k): str(v) for k, v in declared.items()}
    env = {name: caller[name] for name in section["pass_through"] if name in caller}
    env.update({str(k): str(v) for k, v in (section["set"] or {}).items()})
    env.update({name: caller.get(name, value) for name, value in caps.items()})
    scratch.mkdir(parents=True, exist_ok=True)
    for name in section["per_file_dirs"]:
        env[name] = tempfile.mkdtemp(prefix=f"{name.lower()}-", dir=str(scratch))
    return env


def load_policy(path: Path) -> Dict[str, Any]:
    """*path* parsed by the repository's strict policy reader (a key named twice is refused)."""
    from backend.core import policy_file
    return policy_file.parse_strict(path.read_text(encoding="utf-8")) or {}


def _arguments(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m scripts.ci.cleanroom", description="start one test command in the declared environment")
    parser.add_argument("--scratch", required=True, type=Path, help="a folder of the caller's, for the per-file folders")
    parser.add_argument("--policy", type=Path, default=POLICY, help="the policy file (default: this tree's)")
    parser.add_argument("--cwd", type=Path, help="the folder the command starts in (default: this one)")
    parser.add_argument("--uncapped", action="store_true", help="no thread caps (a file that tests threads)")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- COMMAND [ARG...]")
    found = parser.parse_args(argv)
    found.command = found.command[1:] if found.command[:1] == ["--"] else found.command
    if not found.command:
        parser.error("no command after --")
    return found


def main(argv: Optional[Sequence[str]] = None) -> int:
    found = _arguments(argv)
    try:
        env = build(load_policy(found.policy), os.environ, found.scratch, capped=not found.uncapped)
    except (Undeclared, OSError) as exc:
        print(f"cleanroom: {exc}", file=sys.stderr)
        return EX_CONFIG
    command: List[str] = list(found.command)
    if found.cwd is not None:
        try:
            os.chdir(found.cwd)
        except OSError as exc:
            print(f"cleanroom: {exc}", file=sys.stderr)
            return EX_CONFIG
    os.execvpe(command[0], command, env)  # replaces this process: never returns


if __name__ == "__main__":
    sys.exit(main())

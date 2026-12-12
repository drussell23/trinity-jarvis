"""native_gate -- C and C++ reach a remote only after every guardrail preset passes.

The native guardrails (operator lock 2026-12-06, rules 1 and 2) are enforced by
the build itself: ``native/cmake/JarvisGuardrails.cmake`` turns every warning
into an error, bounds-checks the standard library and adds the sanitizer a
preset names; ``native/.clang-tidy`` holds rule 1 as checks; libFuzzer targets
run under ``ctest``. This module is what makes them REQUIRED: the pre-push hook
runs it, and a push that changes the native tree is refused unless every preset
the policy lists (``engineering.native_guardrails.presets``) configures, builds
and passes its tests.

WHAT IS BUILT IS WHAT GIT HOLDS
-------------------------------
The tree is exported from git -- the tip of the push, or the index for
``--staged`` -- into a fresh temporary directory, and built there from scratch.
A file edited after staging, an untracked file, or a stale build directory can
neither pass nor fail the change.

IT FAILS CLOSED
---------------
A policy section that is missing or malformed, git that cannot say what
changed, a tool that is not installed, a step that runs past
``step_timeout_s``: each refuses, and says which. A change that touches nothing
under ``source_dir`` is not judged (exit 0, and it says so).

NOTHING A STEP STARTS OUTLIVES IT
---------------------------------
``ctest`` starts the tests, and a test can start more. Each step runs in a
process group of its own, and the whole group is stopped when the step ends,
passed or not. A test that hangs (a broken lock-free queue spins forever) is
stopped with the step that ran it, instead of spinning on after the push.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import os
import signal
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import List, Optional, Sequence, Tuple

PASS, SKIP, FAIL = "pass", "skip", "fail"


@dataclass(frozen=True)
class Rule:
    source_dir: str
    presets: Tuple[str, ...]
    fuzz_seconds: int
    step_timeout_s: float


@dataclass(frozen=True)
class Step:
    preset: str
    stage: str
    argv: Tuple[str, ...]


@dataclass
class Verdict:
    status: str
    reason: str
    #: (step, output) for every step that ran, in order; the last one failed when status is FAIL.
    ran: List[Tuple[Step, str]] = field(default_factory=list)


# -- the rule -----------------------------------------------------------------------------------

def _whole_number(own: dict, key: str) -> int:
    value = own.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"engineering.native_guardrails.{key} is not a positive whole number")
    return value


def _source_dir(own: dict) -> str:
    value = own.get("source_dir")
    path = PurePosixPath(value) if isinstance(value, str) and value.strip() else None
    if path is None or path.is_absolute() or ".." in path.parts or str(path) == ".":
        raise ValueError("engineering.native_guardrails.source_dir is not a directory inside the repository")
    return str(path)


def _presets(own: dict) -> Tuple[str, ...]:
    value = own.get("presets")
    if not isinstance(value, list) or not value:
        raise ValueError("engineering.native_guardrails.presets is not a non-empty list")
    if not all(isinstance(p, str) and p.strip() == p and p for p in value) or len(set(value)) != len(value):
        raise ValueError("engineering.native_guardrails.presets must name each preset once, as written")
    return tuple(value)


def rule() -> Rule:
    """The policy's rule. Raises ``ValueError`` when the policy does not give it."""
    from backend.core import policy_file

    own = policy_file.section("engineering").get("native_guardrails")
    if not isinstance(own, dict):
        raise ValueError("engineering.native_guardrails is missing from the policy")
    return Rule(_source_dir(own), _presets(own), _whole_number(own, "fuzz_seconds"),
                float(_whole_number(own, "step_timeout_s")))


def plan(rule_: Rule) -> List[Step]:
    """Every step, in order: per preset, a fresh configure, a build, its tests."""
    steps: List[Step] = []
    for preset in rule_.presets:
        steps.append(Step(preset, "configure", ("cmake", "--preset", preset, "--fresh",
                                                f"-DJARVIS_FUZZ_SECONDS={rule_.fuzz_seconds}")))
        steps.append(Step(preset, "build", ("cmake", "--build", "--preset", preset)))
        steps.append(Step(preset, "test", ("ctest", "--preset", preset)))
    return steps


# -- what git holds -----------------------------------------------------------------------------

def _git(root: Path, *args: str) -> Optional[bytes]:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
    except OSError:
        return None
    return done.stdout if done.returncode == 0 else None


def touched(root: Path, source_dir: str, *, staged: bool = False, revs: Sequence[str] = ()) -> Optional[List[str]]:
    """Paths under *source_dir* the change touches: the index against HEAD
    (*staged*), else the commits *revs* select. None: git could not say."""
    if staged:
        args = ["diff", "--cached", "--name-only", "--no-renames"]
    else:
        args = ["log", "--name-only", "--format=", "--no-renames", *revs]
    out = _git(root, *args, "--", source_dir)
    if out is None:
        return None
    return sorted({line for line in out.decode("utf-8", "replace").splitlines() if line.strip()})


def tree_of(root: Path, *, staged: bool = False, revs: Sequence[str] = ()) -> Optional[str]:
    """The tree to build: the index as a tree object (*staged*), else the push's tip ``revs[0]``."""
    out = _git(root, "write-tree") if staged else _git(root, "rev-parse", "--verify", f"{revs[0]}^{{tree}}")
    return out.decode("ascii").strip() if out else None


def export(root: Path, tree: str, source_dir: str, dest: Path) -> bool:
    """*source_dir* as *tree* holds it, written under *dest*. False: git has no such directory there."""
    archive = _git(root, "archive", "--format=tar", tree, "--", source_dir)
    if not archive:
        return False
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(dest, filter="data")
    return (dest / source_dir).is_dir()


# -- running the steps --------------------------------------------------------------------------

def _own_group() -> dict:
    """How to start a step so that it and everything it starts form one group."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


async def stop_group(process: "asyncio.subprocess.Process") -> None:
    """Stop *process* and every process in its group, then reap it."""
    if os.name == "nt":
        killer = await asyncio.create_subprocess_exec("taskkill", "/T", "/F", "/PID", str(process.pid),
                                                      stdout=asyncio.subprocess.DEVNULL,
                                                      stderr=asyncio.subprocess.DEVNULL)
        await killer.wait()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # the group is already empty
    await process.wait()  # the step itself was in its group, so it was stopped with it


async def run_step(step: Step, cwd: Path, timeout_s: float) -> Tuple[bool, str]:
    """(passed, output). A missing tool or a step past *timeout_s* did not pass.
    Whatever the step started is stopped when it ends."""
    try:
        process = await asyncio.create_subprocess_exec(*step.argv, cwd=str(cwd), stdin=asyncio.subprocess.DEVNULL,
                                                       stdout=asyncio.subprocess.PIPE,
                                                       stderr=asyncio.subprocess.STDOUT, **_own_group())
    except OSError as exc:
        return False, f"{step.argv[0]} could not be started ({type(exc).__name__}: {exc}); is it installed?"
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        return False, f"{' '.join(step.argv)} ran past {timeout_s:g} s and was stopped"
    finally:
        await stop_group(process)
    return process.returncode == 0, out.decode("utf-8", "replace")


async def run_plan(steps: Sequence[Step], cwd: Path, timeout_s: float) -> Verdict:
    """Every step in order, stopping at the first that does not pass."""
    ran: List[Tuple[Step, str]] = []
    for step in steps:
        passed, output = await run_step(step, cwd, timeout_s)
        ran.append((step, output))
        if not passed:
            return Verdict(FAIL, f"{step.preset}: {step.stage} failed", ran)
    return Verdict(PASS, f"every preset passed ({', '.join(dict.fromkeys(s.preset for s in steps))})", ran)


# -- the gate -----------------------------------------------------------------------------------

def _judge(root: Path, rule_: Rule, *, staged: bool, revs: Sequence[str]) -> Verdict:
    files = touched(root, rule_.source_dir, staged=staged, revs=revs)
    if files is None:
        return Verdict(FAIL, "git cannot say which files the change touches")
    if not files:
        return Verdict(SKIP, f"the change touches nothing under {rule_.source_dir}/")
    tree = tree_of(root, staged=staged, revs=revs)
    if tree is None:
        return Verdict(FAIL, "git cannot give the tree the change records")
    with tempfile.TemporaryDirectory(prefix="native-gate-") as scratch:
        if not export(root, tree, rule_.source_dir, Path(scratch)):
            return Verdict(FAIL, f"{rule_.source_dir}/ is not in the tree the change records")
        source = Path(scratch) / rule_.source_dir
        return asyncio.run(run_plan(plan(rule_), source, rule_.step_timeout_s))


def gate(root: Path, *, staged: bool = False, revs: Sequence[str] = ()) -> Verdict:
    """The check a hook runs, on the index (*staged*) or the tip ``revs[0]`` of a push."""
    if not staged and not revs:
        return Verdict(FAIL, "nothing to judge: give --staged or the pushed revisions")
    try:
        rule_ = rule()
    except (ValueError, OSError) as exc:
        return Verdict(FAIL, f"the policy does not give the rule: {exc}")
    return _judge(root, rule_, staged=staged, revs=revs)


def render(verdict: Verdict) -> List[str]:
    """What the hook prints: the verdict, each step that ran, and the failing step's output."""
    lines = [f"native guardrails: {verdict.status} -- {verdict.reason}"]
    for step, _output in verdict.ran:
        lines.append(f"  {step.preset:<12} {step.stage:<9} {' '.join(step.argv)}")
    if verdict.status == FAIL and verdict.ran:
        lines.extend(["", verdict.ran[-1][1].rstrip()])
    return lines


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="native_gate", description="C and C++ pass every guardrail preset")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--staged", action="store_true", help="judge the index")
    # Last, and taking the rest verbatim: the hook passes rev-list limits such as
    # ``--not --remotes=origin`` for a new branch, which "+" would read as options.
    which.add_argument("--commits", nargs=argparse.REMAINDER, metavar="REV",
                       help="judge a push: its tip, then rev-list limits; last")
    args = parser.parse_args(argv)
    verdict = gate(args.root, staged=args.staged, revs=tuple(args.commits or ()))
    print("\n".join(render(verdict)), file=sys.stderr if verdict.status == FAIL else sys.stdout)
    return 1 if verdict.status == FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

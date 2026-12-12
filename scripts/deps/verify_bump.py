#!/usr/bin/env python3
"""Verify a dependency bump without touching the venv.

    python -B scripts/deps/verify_bump.py --scratch DIR --package 'pydantic==2.14.1' \
        --package 'pydantic-core==2.50.1' -- tests/core/test_x.py tests/core/test_y.py

What it does, in order:
1. Installs the packages (``--no-deps``; name every package that must move) into
   an overlay folder with ``pip install --target``, under backend/constraints.txt.
2. Runs the same tests without the overlay, then with it first on PYTHONPATH,
   one invocation per side. No bytecode is written anywhere
   (``PYTHONDONTWRITEBYTECODE=1``, ``python -B``, ``-p no:cacheprovider``):
   a newer pytest otherwise writes its assertion-rewrite caches into the venv's
   own ``__pycache__`` folders (2026-11-27: 307 files).
3. Checks the coupled stacks under the overlay (backend/core/dependency_stacks.py).
4. Checks that no file under the venv changed.

Exit 0: no stack breaks, no failure seen only with the overlay, and the venv is
untouched. Exit 1 otherwise; the report says which.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Set

REPO = Path(__file__).resolve().parents[2]
CONSTRAINTS = REPO / "backend" / "constraints.txt"

#: What keeps a run from writing into the venv, on every child.
HERMETIC = {"PYTHONDONTWRITEBYTECODE": "1"}


def child_env(base: Mapping[str, str], overlay: Optional[Path]) -> Dict[str, str]:
    """The environment of one side: hermetic always; *overlay* first on the path
    when given, ahead of anything the caller had there."""
    env = {**base, **HERMETIC}
    if overlay is None:
        env.pop("PYTHONPATH", None)
    else:
        rest = base.get("PYTHONPATH", "")
        env["PYTHONPATH"] = os.pathsep.join([str(overlay)] + ([rest] if rest else []))
    return env


def install_command(python: str, overlay: Path, packages: Sequence[str]) -> List[str]:
    return [python, "-B", "-m", "pip", "install", "--no-deps", "--no-compile", "--target", str(overlay),
            "-c", str(CONSTRAINTS), *packages]


def pytest_command(python: str, junit: Path, tests: Sequence[str]) -> List[str]:
    return [python, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--timeout=900",
            "--timeout-method=signal", f"--junitxml={junit}", *tests]


def stack_check_command(python: str) -> List[str]:
    return [python, "-B", "-c",
            "from backend.core import dependency_stacks as d\n"
            "found = d.breaks(d.load_constraints(), d.dependabot_stacks())\n"
            "print('\\n'.join(b.said() for b in found) or 'stacks hold')\n"
            "raise SystemExit(1 if found else 0)\n"]


def failures(junit: Path) -> Set[str]:
    """The ids of the tests that failed or errored in a junit report."""
    out: Set[str] = set()
    if not junit.exists():
        return out
    for case in ET.parse(junit).getroot().iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            out.add(f"{case.get('classname', '')}::{case.get('name', '')}")
    return out


def venv_changes(root: Path, since: float) -> List[Path]:
    """Every file under *root* modified at or after *since* (epoch seconds)."""
    changed: List[Path] = []
    for folder, _dirs, files in os.walk(root):
        for name in files:
            path = Path(folder) / name
            try:
                if path.stat().st_mtime >= since:
                    changed.append(path)
            except OSError:
                continue
    return sorted(changed)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scratch", required=True, type=Path, help="where the overlay and reports go")
    parser.add_argument("--package", action="append", required=True, help="a pinned package, e.g. pydantic==2.14.1")
    parser.add_argument("--python", default=sys.executable, help="the venv's interpreter")
    parser.add_argument("tests", nargs="+", help="the test files, the same list for both sides")
    args = parser.parse_args(argv)

    venv = Path(args.python).resolve().parents[1]
    overlay, reports = args.scratch / "overlay", args.scratch / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    began = time.time()
    run = lambda cmd, env: subprocess.run(cmd, cwd=str(REPO), env=env, check=False)  # noqa: E731

    if run(install_command(args.python, overlay, args.package), child_env(os.environ, None)).returncode:
        print("install failed: nothing was judged")
        return 1
    run(pytest_command(args.python, reports / "without.xml", args.tests), child_env(os.environ, None))
    run(pytest_command(args.python, reports / "with.xml", args.tests), child_env(os.environ, overlay))
    stacks = run(stack_check_command(args.python), child_env(os.environ, overlay)).returncode
    only_with = sorted(failures(reports / "with.xml") - failures(reports / "without.xml"))
    changed = venv_changes(venv, began)

    print(f"\nfailing only with the bump: {len(only_with)}")
    for test in only_with:
        print(f"  {test}")
    print(f"stacks: {'hold' if stacks == 0 else 'BROKEN (above)'}")
    print(f"venv files changed: {len(changed)}")
    for path in changed[:20]:
        print(f"  {path}")
    return 0 if not only_with and stacks == 0 and not changed else 1


if __name__ == "__main__":
    raise SystemExit(main())

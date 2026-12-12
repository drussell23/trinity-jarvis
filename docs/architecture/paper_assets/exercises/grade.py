#!/usr/bin/env python3
"""Prove the paper's exercises are sound.

    python3 docs/architecture/paper_assets/exercises/grade.py [--require-oracle] [part-vii ...]

For every Part folder (or the ones named):
  1. Each coding exercise in exercises.html names a starter, a test file and a reference solution
     (data-file attributes), and all three exist. Starters and solutions import only the standard library.
  2. Every reference solution passes its tests, oracle tests included (OV_EX_SOLUTIONS=1).
  3. Every unmodified starter FAILS its tests, so no test passes vacuously.
Skipped tests (an oracle whose real code cannot be imported) are reported; with --require-oracle
any skip is a failure, which is how an edition is graded.
Exit status 0 only if all three hold everywhere.
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
STDLIB = set(sys.stdlib_module_names) | {"__future__"}


def pytest(target: str, solutions: bool) -> subprocess.CompletedProcess:
    env = dict(os.environ, OV_EX_SOLUTIONS="1" if solutions else "0", PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-m", "pytest", target, "-q", "-rs", "-p", "no:randomly"],
                          cwd=HERE, env=env, capture_output=True, text=True, timeout=600)


def imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
            out.add(n.module.split(".")[0])
    return out


REQUIRE_ORACLE = False


def grade(part: Path) -> list[str]:
    errs: list[str] = []
    html = (part / "exercises.html").read_text(encoding="utf-8")
    coding = re.findall(r'<div class="exercise" id="(ex-[\d-]+)" data-kind="coding"[^>]*>([\s\S]*?)\n</div><!-- /exercise -->', html)
    tests = []
    for ex_id, body in coding:
        files = dict(re.findall(r'data-role="(starter|test|solution)" data-file="([^"]+)"', body))
        for role in ("starter", "test", "solution"):
            if role not in files:
                errs.append(f"{part.name}/{ex_id}: no {role} file named")
            elif not (part / files[role]).is_file():
                errs.append(f"{part.name}/{ex_id}: missing {files[role]}")
        if {"starter", "solution"} <= files.keys() and all((part / files[r]).is_file() for r in ("starter", "solution")):
            for r in ("starter", "solution"):
                bad = imports(part / files[r]) - STDLIB
                if bad:
                    errs.append(f"{part.name}/{files[r]}: imports outside the standard library: {sorted(bad)}")
            if (part / files["starter"]).read_text() == (part / files["solution"]).read_text():
                errs.append(f"{part.name}/{ex_id}: starter is identical to the solution")
        if "test" in files:
            tests.append(files["test"])
    if errs:
        return errs
    r = pytest(part.name, solutions=True)
    if r.returncode != 0:
        errs.append(f"{part.name}: reference solutions fail their tests:\n{r.stdout[-3000:]}{r.stderr[-1500:]}")
    else:
        skipped = re.findall(r"^SKIPPED .*$", r.stdout, re.M)
        if skipped:
            print(f"  {part.name}: {len(skipped)} skipped:\n    " + "\n    ".join(skipped))
            if REQUIRE_ORACLE:
                errs.append(f"{part.name}: {len(skipped)} tests skipped under --require-oracle")
        print(f"  {part.name}: solutions pass ({r.stdout.strip().splitlines()[-1] if r.stdout.strip() else 'ok'})")
    for t in tests:
        r = pytest(f"{part.name}/{t}", solutions=False)
        if r.returncode == 0:
            errs.append(f"{part.name}/{t}: the unmodified starter passes its tests (vacuous tests)")
        elif r.returncode not in (1,):
            errs.append(f"{part.name}/{t}: pytest could not run the starter's tests (exit {r.returncode}):\n{r.stdout[-1500:]}{r.stderr[-800:]}")
    if not errs:
        print(f"  {part.name}: {len(tests)} starters fail their tests as they should")
    return errs


def main(argv: list[str]) -> int:
    global REQUIRE_ORACLE
    if "--require-oracle" in argv:
        REQUIRE_ORACLE = True
        argv = [a for a in argv if a != "--require-oracle"]
    parts = [HERE / a for a in argv] if argv else sorted(p for p in HERE.iterdir() if (p / "exercises.html").is_file())
    errs: list[str] = []
    for p in parts:
        errs += grade(p)
    if errs:
        print("EXERCISES FAILED:\n  " + "\n  ".join(errs))
        return 1
    print(f"exercises ok: {len(parts)} Parts")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

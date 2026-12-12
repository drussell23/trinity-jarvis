#!/usr/bin/env python3
"""The native parts a run's tests declare, built once per run and shared by every machine of the pool.

    python ci/public/native.py names PLAN POOL          the artifact names the pool's files declare
    python ci/public/native.py key NAMES TREE...         one digest of every product's cache key
    python ci/public/native.py build NAMES TREE...       build each product in each tree

The repository's own builder (``backend.core.native_build``) does the work: its fingerprint,
its content-addressed cache (``JARVIS_NATIVE_CACHE_DIR``), its log (``JARVIS_LOG_DIR``). Its cache
key covers the sources, the build command, each tool's version and the machine, so a product
restored under the same key is the product the tests would have built. Every machine that then
points ``JARVIS_NATIVE_CACHE_DIR`` at the shared folder restores instead of compiling.

NAMES is a comma-separated list; a TREE is a checkout (the branch's, and the base's).
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import List

DECLARED = re.compile(r"""pytest\.mark\.native\(\s*((?:["'][\w.-]+["']\s*,?\s*)+)\)""")
NAME = re.compile(r"""["']([\w.-]+)["']""")
KEY = ("import sys; from backend.core import native_build as n; a = n.ARTIFACTS[sys.argv[1]](); "
       "print(n.cache_key(a, n.fingerprint(a)))")


def names(plan: str, pool: str) -> List[str]:
    """Every artifact a file of *pool* declares (``pytest.mark.native("name", ...)``)."""
    shards = json.loads(Path(plan).read_text())
    files = {path for job in shards["jobs"] if job["pool"] == pool for path in shards["files"][job["shard"]]}
    found = set()
    for path in files:
        source = Path(path).read_text(errors="replace") if Path(path).is_file() else ""
        for declared in DECLARED.finditer(source):
            found |= set(NAME.findall(declared.group(1)))
    return sorted(found)


def key(artifacts: List[str], trees: List[str]) -> str:
    """One digest of every product's cache key in every tree; '' when any is unknown (then nothing
    is cached across runs, and each run builds)."""
    digest = hashlib.sha256()
    for tree in trees:
        for name in artifacts:
            done = subprocess.run([sys.executable, "-c", KEY, name], cwd=tree, capture_output=True, text=True)
            one = done.stdout.strip() if done.returncode == 0 else ""
            if not one:
                return ""
            digest.update(f"{name}\0{one}\0".encode())
    return digest.hexdigest()


def build(artifacts: List[str], trees: List[str]) -> int:
    """Each product in each tree, with the builder's own CLI; the number that failed."""
    failed = 0
    for tree in trees:
        done = subprocess.run([sys.executable, "-m", "backend.core.native_build", *artifacts], cwd=tree)
        failed += 1 if done.returncode else 0
    return failed


def main() -> int:
    verb, args = sys.argv[1], sys.argv[2:]
    if verb == "names":
        print(",".join(names(args[0], args[1])))
        return 0
    artifacts = [name for name in args[0].split(",") if name]
    if verb == "key":
        print(key(artifacts, args[1:]))
        return 0
    return 1 if build(artifacts, args[1:]) else 0


if __name__ == "__main__":
    sys.exit(main())

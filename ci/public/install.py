#!/usr/bin/env python3
"""Install what the test workflow's policy names for one pool: its system packages, then the
requirements every pool needs and the pool's own.

    python ci/public/install.py POOL
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

POLICY = Path(__file__).with_name("policy.json")


def run(*command: str) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, check=True)


def apt(spec: Dict[str, Any]) -> None:
    # Only the distribution's own package lists: a third-party list the image carries can
    # be unsigned for a while, and nothing asked for here comes from one.
    own = next(path for path in spec["package_lists"] if Path("/etc/apt", path).is_file())
    run("sudo", "apt-get", "update", "-qq", "-o", f"Dir::Etc::sourcelist={own}", "-o", "Dir::Etc::sourceparts=-",
        "-o", "APT::Get::List-Cleanup=0")
    run("sudo", "apt-get", "install", "-y", "-qq", *spec["packages"])


def brew(spec: Dict[str, Any]) -> None:
    present = subprocess.run(["brew", "list", "--formula", "-1"], capture_output=True, text=True, check=True).stdout.split()
    missing = [name for name in spec["packages"] if name not in present]
    if missing:
        os.environ.setdefault("HOMEBREW_NO_AUTO_UPDATE", "1")
        os.environ.setdefault("HOMEBREW_NO_INSTALL_CLEANUP", "1")
        run(shutil.which("brew") or "brew", "install", "--quiet", *missing)


INSTALLERS = {"apt": apt, "brew": brew}


def main() -> None:
    policy = json.loads(POLICY.read_text())
    spec = policy["pools"][sys.argv[1]]
    if spec["packages"]:
        INSTALLERS[spec["installer"]](spec)
    # The pool's environment holds for every later step of the job (GitHub's GITHUB_ENV file).
    if os.environ.get("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"], "a") as later:
            later.writelines(f"{name}={value}\n" for name, value in spec.get("env", {}).items())
    os.environ.update(spec.get("env", {}))
    for requirements in policy["requirements"] + spec.get("requirements", []):
        run(sys.executable, "-m", "pip", "install", "-q", "-r", requirements)


if __name__ == "__main__":
    main()

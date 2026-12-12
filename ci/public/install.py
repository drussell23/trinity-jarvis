#!/usr/bin/env python3
"""Install what the test workflow's policy names: system packages, then requirements."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

POLICY = Path(__file__).with_name("policy.json")


def run(*command: str) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, check=True)


def main() -> None:
    policy = json.loads(POLICY.read_text())
    if policy["system_packages"]:
        # Only the distribution's own package lists: a third-party list the image carries can
        # be unsigned for a while, and nothing asked for here comes from one.
        own = next(path for path in policy["system_package_lists"] if Path("/etc/apt", path).is_file())
        run("sudo", "apt-get", "update", "-qq", "-o", f"Dir::Etc::sourcelist={own}", "-o", "Dir::Etc::sourceparts=-",
            "-o", "APT::Get::List-Cleanup=0")
        run("sudo", "apt-get", "install", "-y", "-qq", *policy["system_packages"])
    for requirements in policy["requirements"]:
        run(sys.executable, "-m", "pip", "install", "-q", "-r", requirements)


if __name__ == "__main__":
    main()

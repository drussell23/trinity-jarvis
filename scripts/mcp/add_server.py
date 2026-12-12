#!/usr/bin/env python3
"""Add or replace one server in .jarvis/mcp.yaml, keeping the others.

    add_server.py <config-path> <name> '<json entry>'

Refuses a file it did not create, so a hand-written config is never rewritten.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import yaml

MARKER = "# managed by scripts/mcp/add_server.py\n"


def main() -> int:
    path, name, entry = Path(sys.argv[1]), sys.argv[2], json.loads(sys.argv[3])
    data = {"servers": {}}
    if path.exists():
        text = path.read_text()
        if not text.startswith(MARKER):
            print(f"{path} is yours, so add this entry by hand:\n"
                  f"{yaml.safe_dump({name: entry}, sort_keys=False)}", file=sys.stderr)
            return 1
        data = yaml.safe_load(text) or data
    data.setdefault("servers", {})[name] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(MARKER + yaml.safe_dump(data, sort_keys=False))
    print(f"{name} written to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

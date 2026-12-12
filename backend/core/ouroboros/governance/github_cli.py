"""
github_cli - the one way the organism READS GitHub through the ``gh`` CLI.

Each reader used to spawn ``gh`` its own way (the M10 cadence runner, the
issue sensor, the Orange PR reviewer). Here a read is: an argument list (no
shell, nothing interpolated), the JSON it prints, bounded by the policy's
``github_cli.timeout_s`` and killed when it runs past it. A missing ``gh``,
an unauthenticated one, a non-zero exit, unparseable output or a timeout is
an ANSWER -- ``(None, why)`` -- never an exception, so a caller can tell
"GitHub says nothing is open" from "GitHub could not be asked".

Reads only: nothing here creates, comments, labels or pushes (the zero-push
air-gap, ``remote_push_guard``, is untouched). NEVER raises (but for a
cancellation).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("Ouroboros.GitHubCLI")


def policy() -> Optional[Dict[str, Any]]:
    """``github_cli``, validated; None when it does not hold (nothing is asked)."""
    try:
        from backend.core import policy_file
        found = policy_file.section("github_cli")
        out = {"timeout_s": float(found["timeout_s"]), "max_output_bytes": int(found["max_output_bytes"]),
               "open_prs_limit": int(found["open_prs_limit"]), "open_prs_ttl_s": float(found["open_prs_ttl_s"])}
        if min(out.values()) <= 0:
            raise ValueError("every github_cli bound is positive")
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[GitHubCLI] github_cli is not in the policy (%s): GitHub is not asked", exc)
        return None


async def gh_json(*args: str, cwd: Optional[str] = None) -> Tuple[Optional[Any], str]:
    """``gh <args>``'s JSON, or ``(None, why)``. *args*: the arguments after
    ``gh`` (a read: ``pr list ...``, ``pr view ...``). NEVER raises (but for a
    cancellation, which kills the process it started)."""
    found = policy()
    if found is None:
        return None, "no github_cli policy"
    try:
        # Its own process group: gh starts children (git, credential
        # helpers), and a child left holding the pipes would keep the read
        # open past its timeout -- the whole group ends with it.
        proc = await asyncio.create_subprocess_exec(
            "gh", *[str(a) for a in args], cwd=cwd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL, start_new_session=True)
    except FileNotFoundError:
        return None, "gh is not installed"
    except Exception as exc:  # noqa: BLE001
        return None, f"gh could not start: {type(exc).__name__}"
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=found["timeout_s"])
    except BaseException as exc:  # timeout or cancellation: nothing it started outlives the ask
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            await proc.communicate()
        except Exception:  # noqa: BLE001
            pass
        if isinstance(exc, asyncio.TimeoutError):
            return None, f"gh took longer than {found['timeout_s']:g} s"
        raise
    if proc.returncode != 0:
        return None, f"gh exited {proc.returncode}: {err.decode(errors='replace').strip()[:160]}"
    if len(out) > found["max_output_bytes"]:
        return None, f"gh printed more than {found['max_output_bytes']} bytes"
    try:
        return json.loads(out.decode("utf-8") or "null"), ""
    except ValueError as exc:
        return None, f"gh printed no JSON ({exc})"


_OPEN: Dict[str, Tuple[float, Dict[str, Tuple[int, ...]]]] = {}


async def open_pr_files(cwd: str) -> Tuple[Optional[Dict[str, Tuple[int, ...]]], str]:
    """The files the repository's open pull requests change -> those PRs'
    numbers, or ``(None, why)`` when GitHub could not be asked. Read once
    per ``open_prs_ttl_s`` for *cwd* (a pass of discovery asks many
    times). At most ``open_prs_limit`` PRs; a list cut at the limit is said.
    NEVER raises (but for a cancellation)."""
    found = policy()
    if found is None:
        return None, "no github_cli policy"
    held = _OPEN.get(cwd)
    if held is not None and time.monotonic() - held[0] < found["open_prs_ttl_s"]:
        return held[1], ""
    data, why = await gh_json("pr", "list", "--state", "open", "--limit", str(found["open_prs_limit"]),
                              "--json", "number,files", cwd=cwd)
    if why:
        return None, why
    if not isinstance(data, list):
        return None, "gh pr list did not print a list"
    if len(data) >= found["open_prs_limit"]:
        logger.info("[GitHubCLI] %d open pull requests read: the limit -- others may be open", len(data))
    files: Dict[str, Tuple[int, ...]] = {}
    for pr in data:
        number = pr.get("number") if isinstance(pr, dict) else None
        if isinstance(number, bool) or not isinstance(number, int):
            continue
        for f in pr.get("files") or ():
            path = str(f.get("path") or "").replace("\\", "/").strip() if isinstance(f, dict) else ""
            if path:
                files[path] = tuple(sorted(set(files.get(path, ())) | {number}))
    _OPEN[cwd] = (time.monotonic(), files)
    return files, ""


def reset_for_tests() -> None:
    _OPEN.clear()


__all__ = ["gh_json", "open_pr_files", "policy", "reset_for_tests"]

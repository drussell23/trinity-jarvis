"""Trinity's only view of the simulated vehicle: an MCP server over stdio.

Two tools. ``read_telemetry`` reads the last snapshot the bridge wrote.
``propose_mission`` writes a waypoint proposal for a human to approve. There is
no tool to approve, upload, arm or take off, and this process holds no link.
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from typing import Any, Dict, Mapping

from backend.mavsim.contract import (
    Envelope,
    proposal_path,
    read_telemetry,
    spool_dir,
    telemetry_state,
    validate_proposal,
    write_json_atomic,
)

_TOOLS = [
    {
        "name": "read_telemetry",
        "description": "Last simulated vehicle state the bridge recorded, with its age.",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "propose_mission",
        "description": "Propose simulated waypoints for a human to review. Does not fly anything.",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {"waypoints": {"type": "array"}, "rationale": {"type": "string"}},
        },
    },
]


def _text(payload: Mapping[str, Any], *, error: bool = False) -> Dict[str, Any]:
    return {"isError": error, "content": [{"type": "text", "text": json.dumps(payload)}]}


def _read_telemetry() -> Dict[str, Any]:
    spool = spool_dir()
    envelope = Envelope.load(spool)
    telemetry = read_telemetry(spool)
    now = time.time()
    return _text({
        "state": telemetry_state(telemetry, now=now, max_age_s=envelope.max_telemetry_age_s),
        "telemetry": telemetry,
    })


def _propose(arguments: Mapping[str, Any]) -> Dict[str, Any]:
    spool = spool_dir()
    now = time.time()
    proposal = {
        "id": uuid.uuid4().hex[:12],
        "waypoints": arguments.get("waypoints"),
        "rationale": str(arguments.get("rationale", ""))[:500],
        "created_at": now,
    }
    reasons = validate_proposal(proposal, read_telemetry(spool), Envelope.load(spool), now=now)
    if reasons:
        # A normal result, not an error: the reasons are what the planner needs.
        return _text({"accepted": False, "reasons": reasons})
    write_json_atomic(proposal_path(spool, proposal["id"]), proposal)
    return _text({"accepted": True, "id": proposal["id"], "status": "awaiting human approval"})


def handle(message: Mapping[str, Any]) -> Dict[str, Any]:
    """The result for one JSON-RPC request. Raises on an unknown method."""
    method, params = message.get("method"), message.get("params") or {}
    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion", "2025-11-25"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "trinity-mavsim", "version": "1"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": _TOOLS}
    if method == "tools/call":
        name = params.get("name")
        if name == "read_telemetry":
            return _read_telemetry()
        if name == "propose_mission":
            return _propose(params.get("arguments") or {})
        return _text({"error": "unknown tool"}, error=True)
    raise ValueError(f"unknown method {method!r}")


def main() -> None:
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if "id" not in message:
            continue
        reply: Dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
        try:
            reply["result"] = handle(message)
        except Exception as exc:  # noqa: BLE001 — a bad request must not end the server
            reply["error"] = {"code": -32603, "message": type(exc).__name__}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()

"""One MCP client per process, shared by O+V and the assistant.

The sterile client itself lives in ``governance/mcp_tool_client.py``. This owns
its lifetime: the first holder starts it, and the last to leave stops it, so one
user cannot pull a connection out from under another.

Per process, not per machine. The supervisor hosting O+V and ``backend.main``
serving the assistant are separate processes, so each has its own client and its
own child processes. A server that needs to be one instance, such as God's Eye
View, is already one container that both connect to.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import asyncio
import logging
import threading
from pathlib import Path
from typing import Any, Optional, Set

logger = logging.getLogger("JARVIS.MCPService")

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_config() -> Any:
    """The usual search, then this repository's own config. The assistant does
    not always run from the repo root, and the search starts at the cwd."""
    from backend.core.ouroboros.governance.mcp_tool_client import (
        MCPClientConfig,
        resolve_config_path,
    )

    path = resolve_config_path()
    if path:
        return MCPClientConfig.from_file(path)
    fallback = _sd.workspace_dir(_REPO_ROOT) / "mcp.yaml"   # this checkout's workspace
    if fallback.is_file():
        return MCPClientConfig.from_file(str(fallback))
    return MCPClientConfig(enabled=False)


class SharedMCPService:
    def __init__(self) -> None:
        self._client: Optional[Any] = None
        self._client_guard = threading.Lock()
        self._holders: Set[str] = set()
        self._start_task: Optional["asyncio.Task[None]"] = None

    @property
    def client(self) -> Any:
        """The one client. Constructing it starts nothing."""
        with self._client_guard:
            if self._client is None:
                from backend.core.ouroboros.governance.mcp_tool_client import GovernanceMCPClient

                self._client = GovernanceMCPClient(_load_config())
            return self._client

    async def acquire(self, holder: str) -> Any:
        """Join as ``holder``, connecting if this is the first. Returns once the
        servers have connected or failed; a failed server has no tools."""
        client = self.client
        self._holders.add(holder)
        task = self._start_task
        if task is None:
            task = self._start_task = asyncio.ensure_future(client.start())
        # Shielded: a caller's timeout must not cancel a start others rely on.
        await asyncio.shield(task)
        return client

    async def release(self, holder: str) -> None:
        """Leave. The last holder to leave stops the servers."""
        self._holders.discard(holder)
        if self._holders or self._client is None:
            return
        client, task = self._client, self._start_task
        self._client, self._start_task = None, None
        if task is not None and not task.done():
            task.cancel()
        await client.stop()


_service = SharedMCPService()


def shared_mcp_service() -> SharedMCPService:
    return _service

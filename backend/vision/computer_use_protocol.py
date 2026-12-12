"""How the computer-use loop speaks Anthropic's computer tool, by version.

The loop (``lean_loop._loop_computer_use``) asks three things of a tool
version and nothing else: the tool definition to send, the calls Claude made
in a response, and each call's action and arguments. The version is the one
the policy names for the ``computer_use`` job
(``assistant_models.jobs.computer_use.computer_use_tool_version``), so a
model that speaks a newer version (``computer_toolset_20260801``, whose
calls are named by their action) is one class here and one line of policy --
the loop does not change.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Type


@dataclass(frozen=True)
class Call:
    """One action Claude asked for: answer it with a tool_result for ``id``."""

    id: str
    action: str
    params: Dict[str, Any] = field(default_factory=dict)
    #: Empty when the call is one this protocol carries out; else why not.
    refusal: str = ""


class Protocol:
    version = ""

    def tools(self, display_width: int, display_height: int) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def calls(self, content: Any) -> List[Call]:
        raise NotImplementedError


class Computer20251124(Protocol):
    """``computer_20251124`` (beta ``computer-use-2025-11-24``): one tool named
    ``computer``; the action is ``input["action"]``."""

    version = "computer_20251124"
    NAME = "computer"

    def tools(self, display_width: int, display_height: int) -> List[Dict[str, Any]]:
        return [{"type": self.version, "name": self.NAME,
                 "display_width_px": int(display_width), "display_height_px": int(display_height)}]

    def calls(self, content: Any) -> List[Call]:
        out: List[Call] = []
        for block in content or ():
            if getattr(block, "type", None) != "tool_use":
                continue
            block_id = str(getattr(block, "id", ""))
            if getattr(block, "name", None) != self.NAME:
                out.append(Call(block_id, "", {}, f"Unknown tool: {getattr(block, 'name', None)}"))
                continue
            given = getattr(block, "input", None)
            params = dict(given) if isinstance(given, Mapping) else {}
            out.append(Call(block_id, str(params.get("action") or "screenshot"), params))
        return out


PROTOCOLS: Dict[str, Type[Protocol]] = {cls.version: cls for cls in (Computer20251124,)}


def for_spec(spec: Mapping[str, Any]) -> Protocol:
    """The protocol a job's policy entry names. Raises ValueError for one this
    loop does not speak (the job is then not available, said so)."""
    version = str(spec.get("computer_use_tool_version") or "")
    cls = PROTOCOLS.get(version)
    if cls is None:
        raise ValueError(f"computer_use_tool_version {version!r} is not one the loop speaks "
                         f"({', '.join(sorted(PROTOCOLS)) or 'none'})")
    return cls()


__all__ = ["Call", "Computer20251124", "PROTOCOLS", "Protocol", "for_spec"]

"""Local fakes for governed web research tests: a policy, a client, a clock.

No test in this family touches the network. The client answers from a table
of ``url -> (status, headers, body)`` and records every request it was asked
to make, so a test can prove a refused hop was never requested at all.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

from backend.core import policy_file
from backend.core.ouroboros.governance.web_research import policy as web_policy


def raw_section() -> Dict[str, Any]:
    """A deep copy of the shipped ``web_research`` section."""
    return copy.deepcopy(policy_file.section(web_policy.SECTION))


def found(**changes: Any) -> web_policy.WebPolicy:
    raw = raw_section()
    raw.update(changes)
    parsed = web_policy.parse(raw)
    assert parsed is not None
    return parsed


class _Content:
    def __init__(self, body: bytes) -> None:
        self._body = body
        self.asked: List[int] = []

    async def read(self, n: int = -1) -> bytes:
        self.asked.append(n)
        return self._body if n < 0 else self._body[:n]


class _Response:
    def __init__(self, url: str, status: int, headers: Dict[str, str], body: bytes) -> None:
        self.url, self.status, self.headers, self.content = url, status, dict(headers), _Content(body)

    async def __aenter__(self) -> "_Response":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None


@dataclass
class FakeClient:
    """``url -> (status, headers, body)``; every request is recorded."""

    pages: Dict[str, Tuple[int, Dict[str, str], bytes]] = field(default_factory=dict)
    requests: List[Tuple[str, str, Dict[str, Any]]] = field(default_factory=list)
    raise_for: Dict[str, BaseException] = field(default_factory=dict)
    responses: List[_Response] = field(default_factory=list)

    def _answer(self, method: str, url: str, **kw: Any) -> _Response:
        self.requests.append((method, url, kw))
        if url in self.raise_for:
            raise self.raise_for[url]
        status, headers, body = self.pages.get(url, (404, {}, b"not here"))
        self.responses.append(_Response(url, status, headers, body))
        return self.responses[-1]

    def get(self, url: str, **kw: Any) -> _Response:
        return self._answer("GET", url, **kw)

    def post(self, url: str, **kw: Any) -> _Response:
        return self._answer("POST", url, **kw)

    @property
    def urls(self) -> List[str]:
        return [u for _, u, _ in self.requests]


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def redirect(to: str, status: int = 302) -> Tuple[int, Dict[str, str], bytes]:
    return status, {"Location": to}, b""


def ok(body: bytes = b"<p>hello</p>", **headers: str) -> Tuple[int, Dict[str, str], bytes]:
    return 200, dict({"Content-Type": "text/html"}, **headers), body

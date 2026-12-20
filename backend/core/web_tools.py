"""
The live web: look something up and answer it from the pages read, or read one page.

Two tools the planner sees with their arguments (``@agent_action``), over
``intelligence.web_research_service`` (search, read, gather). The answer is
written by the conversation's own brain (``core.voice_brain_lane``) grounded
ONLY in the sources; when that lane cannot serve, the service's own extractive
summary is the answer. Nothing here is kept: the conversation remembers.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, List, Optional, Sequence

from backend.core.action_contract import agent_action
from backend.core.host_platform import today_display

logger = logging.getLogger(__name__)

_ANSWER_RULES = (
    "Answer the question using ONLY the numbered sources. Cite them inline as [n]. Be concise "
    "(a short paragraph). Questions about \"this year\", \"latest\" or \"now\" mean relative to "
    "today: if the sources only cover an earlier period, say so plainly instead of presenting "
    "old information as current. If the sources do not answer it, say what they do show.")


def _env_int(name: str, default: int, minimum: int) -> int:
    try:
        return max(int(os.getenv(name, "").strip() or default), minimum)
    except ValueError:
        return default


def _service() -> Any:
    from backend.intelligence.web_research_service import get_web_research_service
    return get_web_research_service()


@agent_action(
    "read_web_page",
    summary="Read one web page and return its text.",
    requires={"url": "the page's full address"},
    optional={"max_chars": {"type": "integer", "description": "how much of the page's text at most"}},
    returns="result (the page: title, url, text)",
)
async def read_web_page(payload: Dict[str, Any]) -> Dict[str, Any]:
    url = str(payload.get("url") or "").strip()
    if not url:
        raise ValueError("read_web_page needs the page's url")
    limit = int(payload.get("max_chars") or _env_int("JARVIS_WEB_READ_MAX_CHARS", 12000, 1000))
    page = await _service().read_page(url=url, max_chars=limit)
    return {"status": "success", "success": True, "action": "read_web_page", "result": page}


@agent_action(
    "web_research",
    summary=("Look something up on the live web -- news, facts, anything current -- and answer it "
             "from the pages actually read, with numbered sources."),
    optional={"query": "what to search for, when it differs from the request in the user's words",
              "max_sources": {"type": "integer", "description": "how many pages to read at most"},
              "include_types": {"type": "array", "items": {"type": "string"},
                                "description": "only these result types (e.g. news)"}},
    returns="answer (a short paragraph citing [n]), sources (title, url), result (the answer and its sources)",
    reflex=True,
)
async def web_research(payload: Dict[str, Any]) -> Dict[str, Any]:
    goal = str(payload.get("goal") or payload.get("command") or "").strip()
    query = _query_of(payload)
    if not query:
        raise ValueError("web_research needs something to look up: a query or the request")
    try:
        report = await _research(query, payload)
    except Exception as exc:  # noqa: BLE001 -- offline, blocked, provider down
        logger.warning("[WebTools] research failed for %r: %s", query, exc)
        return {"status": "error", "success": False, "action": "web_answer",
                "result": f"I couldn't search the web just now ({type(exc).__name__}: {exc})."}
    sources = _usable_sources(report)
    if not sources:
        return {"status": "success", "success": True, "action": "web_answer", "report": report, "sources": [],
                "result": f"I searched the web for \"{query}\" but found no usable sources."}
    answer = await compose_answer(goal or query, report, sources)
    return _answered(query, answer, report, sources)


def _query_of(payload: Dict[str, Any]) -> str:
    """The research query: explicit, else the classifier's extraction, else the goal."""
    for key in ("query", "topic", "search_query", "goal", "command"):
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    return ""


def _type_filter(raw: Any) -> Optional[Sequence[str]]:
    if raw is None:
        return None
    items = raw if isinstance(raw, (list, tuple, set)) else str(raw).split(",")
    return [str(item).strip() for item in items if str(item).strip()] or None


async def _research(query: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    return await _service().research(
        query=query,
        max_results=int(payload.get("max_results") or _env_int("JARVIS_WEB_ANSWER_MAX_RESULTS", 8, 1)),
        max_sources=int(payload.get("max_sources") or _env_int("JARVIS_WEB_ANSWER_MAX_SOURCES", 5, 1)),
        include_types=_type_filter(payload.get("include_types")))


def _usable_sources(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The pages actually read: one that blocked the reader (a bot wall) has
    nothing to say about the query. Unread search hits are the fallback when
    nothing could be read."""
    found = [s for s in report.get("sources", []) if s.get("url")]
    return [s for s in found if s.get("read_success")] or found


def _answered(query: str, answer: str, report: Dict[str, Any],
              sources: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    listed = "\n".join(f"[{i}] {s.get('title') or s.get('domain') or s['url']} - {s['url']}"
                       for i, s in enumerate(sources, 1))
    return {"status": "success", "success": True, "action": "web_answer", "query": query,
            "result": f"{answer}\n\nSources:\n{listed}", "answer": answer, "report": report,
            "sources": [{"title": s.get("title", ""), "url": s["url"]} for s in sources]}


def _grounding(report: Dict[str, Any], sources: Sequence[Dict[str, Any]]) -> str:
    blocks = [f"[{i}] {s.get('title', '')} ({s['url']})\n"
              f"{(s.get('content_excerpt') or s.get('snippet') or '').strip()}"
              for i, s in enumerate(sources, 1)]
    points = "\n".join(f"- {p}" for p in report.get("key_points", []) if isinstance(p, str))
    text = "\n\n".join(blocks) + (f"\n\nKey points:\n{points}" if points else "")
    return text[:_env_int("JARVIS_WEB_ANSWER_CONTEXT_CHARS", 6000, 1000)]


async def compose_answer(goal: str, report: Dict[str, Any], sources: Sequence[Dict[str, Any]]) -> str:
    """The answer to *goal* from *sources*, by the fast brain; the service's
    extractive summary when that lane cannot serve (off, not configured, a
    fault -- logged)."""
    from backend.core import voice_brain_lane as lane

    answer = ""
    try:
        if lane.brain_config(lane.FAST) is not None:
            answer = await lane.complete(
                lane.FAST,
                [{"role": "system", "content": f"Today is {today_display()}. {_ANSWER_RULES}"},
                 {"role": "user", "content": f"Question: {goal}\n\nSources:\n{_grounding(report, sources)}"}],
                caller_id="web_answer", max_tokens=_env_int("JARVIS_WEB_ANSWER_MAX_TOKENS", 400, 64))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- the extractive summary still answers
        logger.info("[WebTools] the brain lane could not compose (%s: %s); extractive summary",
                    type(exc).__name__, exc)
    return answer or str(report.get("summary") or "").strip() or "Here is what I found."

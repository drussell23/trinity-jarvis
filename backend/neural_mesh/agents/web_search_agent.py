"""
JARVIS Neural Mesh - Web Search Agent

Provides structured internet research capabilities:
- Search live web results
- Read pages safely
- Synthesize reports with source attribution
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from ..base.base_neural_mesh_agent import BaseNeuralMeshAgent
from backend.core.action_contract import agent_action, dispatch_action
from ..data_models import AgentMessage, KnowledgeType, MessagePriority, MessageType

from backend.core.host_platform import today_display
from backend.intelligence.web_research_service import get_web_research_service

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
        return max(value, minimum)
    except ValueError:
        return default


class WebSearchAgent(BaseNeuralMeshAgent):
    """Neural Mesh agent for internet research and synthesis."""

    def __init__(self) -> None:
        super().__init__(
            agent_name="web_search_agent",
            agent_type="intelligence",
            capabilities={
                "web_search",
                "web_research",
                "read_web_page",
                "source_synthesis",
                "report_generation",
                "current_information_lookup",
            },
            version="1.0.0",
            dependencies={"context_tracker_agent"},
            description="Performs live internet research and structured synthesis",
        )
        self._service = get_web_research_service()
        self._history: List[Dict[str, Any]] = []
        self._history_limit = _env_int("JARVIS_WEBSEARCH_AGENT_HISTORY_LIMIT", 200, minimum=20)

    async def on_initialize(self, **kwargs) -> None:
        await self._service.initialize()

        # Optional subscription for cross-agent request/response flows.
        if self.message_bus is not None:
            await self.subscribe(MessageType.CUSTOM, self._handle_custom_request)

        logger.info("WebSearchAgent initialized")

    async def on_start(self) -> None:
        logger.info("WebSearchAgent started")

    async def on_stop(self) -> None:
        logger.info("WebSearchAgent stopping (history=%d)", len(self._history))

    @staticmethod
    def _query_of(payload: Dict[str, Any]) -> str:
        """The research query: explicit, else the classifier's extraction, else the goal."""
        for key in ("query", "topic", "search_query", "goal", "command"):
            value = str(payload.get(key) or "").strip()
            if value:
                return value
        return ""

    async def execute_task(self, payload: Dict[str, Any]) -> Any:
        """Run the declared action *payload* names (``@agent_action`` below:
        the one list of what this agent does; ``action_contract.dispatch_action``).
        Generic dispatchers (the core-context facade, a TaskEnvelope) know
        the user's GOAL, not this agent's verbs, and send no action or
        "execute": for a research agent a goal means find out and answer."""
        action = str((payload or {}).get("action", "")).strip().lower()
        if action in ("", "execute"):
            payload = {**(payload or {}), "action": "web_research"}
        return await dispatch_action(self, payload)

    @agent_action(
        "read_web_page",
        summary="Read one web page and return its text.",
        requires={"url": "the page's full address"},
        optional={"max_chars": {"type": "integer", "description": "how much of the page's text at most"}},
        returns="result (the page: title, url, text)",
    )
    async def _read_page(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        url = str(payload.get("url") or "").strip()
        if not url:
            raise ValueError("read_web_page needs the page's url")
        page = await self._service.read_page(
            url=url, max_chars=int(payload.get("max_chars") or _env_int("JARVIS_WEB_READ_MAX_CHARS", 12000, 1000)))
        response = {"status": "success", "success": True, "action": "read_web_page", "result": page}
        await self._record_history(response)
        return response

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
    async def _answer(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Research the goal on the live web and answer it from the sources read.

        The answer is composed by the Mind (J-Prime) grounded ONLY in the
        sources, with [n] citations. When the Mind is unreachable the
        research service's own extractive summary is the answer.
        """
        goal = str(payload.get("goal") or payload.get("command") or "").strip()
        query = self._query_of(payload)
        if not query:
            raise ValueError("web_research needs something to look up: a query or the request")
        try:
            report = await self._service.research(
                query=query,
                max_results=int(payload.get("max_results", _env_int("JARVIS_WEB_ANSWER_MAX_RESULTS", 8, 1))),
                max_sources=int(payload.get("max_sources", _env_int("JARVIS_WEB_ANSWER_MAX_SOURCES", 5, 1))),
                include_types=self._parse_type_filter(payload.get("include_types")),
            )
        except Exception as exc:  # noqa: BLE001 -- offline, blocked, provider down
            logger.warning("[WebSearchAgent] research failed for %r: %s", query, exc)
            return {"status": "error", "success": False, "action": "web_answer",
                    "result": f"I couldn't search the web just now ({type(exc).__name__}: {exc})."}

        found = [s for s in report.get("sources", []) if s.get("url")]
        # Ground (and cite) only pages that were actually read: a page that
        # blocked the reader (a bot wall) has nothing to say about the query.
        # Unread search hits are the fallback when nothing could be read.
        sources = [s for s in found if s.get("read_success")] or found
        if not sources:
            return {"status": "success", "success": True, "action": "web_answer",
                    "result": f"I searched the web for \"{query}\" but found no usable sources.",
                    "report": report, "sources": []}

        answer = await self._compose_answer(goal or query, report, sources)
        listed = "\n".join(f"[{i}] {s.get('title') or s.get('domain') or s['url']} - {s['url']}"
                           for i, s in enumerate(sources, 1))
        response = {
            "status": "success",
            "success": True,
            "action": "web_answer",
            "query": query,
            "result": f"{answer}\n\nSources:\n{listed}",
            "answer": answer,
            "sources": [{"title": s.get("title", ""), "url": s["url"]} for s in sources],
            "report": report,
        }
        await self._record_history(response)
        await self._store_knowledge(query=query, report=report, knowledge_type=KnowledgeType.FACT)
        return response

    async def _compose_answer(self, goal: str, report: Dict[str, Any],
                              sources: Sequence[Dict[str, Any]]) -> str:
        budget = _env_int("JARVIS_WEB_ANSWER_CONTEXT_CHARS", 6000, minimum=1000)
        blocks: List[str] = []
        for i, src in enumerate(sources, 1):
            text = (src.get("content_excerpt") or src.get("snippet") or "").strip()
            blocks.append(f"[{i}] {src.get('title', '')} ({src['url']})\n{text}")
        points = "\n".join(f"- {p}" for p in report.get("key_points", []) if isinstance(p, str))
        context = ("\n\n".join(blocks) + (f"\n\nKey points:\n{points}" if points else ""))[:budget]
        system = (
            f"Today is {today_display()}. "
            "Answer the question using ONLY the numbered sources. Cite them "
            "inline as [n]. Be concise (a short paragraph). Questions about "
            "\"this year\", \"latest\" or \"now\" mean relative to today: if the "
            "sources only cover an earlier period, say so plainly instead of "
            "presenting old information as current. If the sources do not "
            "answer it, say what they do show."
        )
        prompt = f"Question: {goal}\n\nSources:\n{context}"
        max_tokens = _env_int("JARVIS_WEB_ANSWER_MAX_TOKENS", 400, minimum=64)
        # The brain the conversation already uses (remote: no local model in
        # RAM on the voice path); the local Mind only when that lane cannot serve.
        remote = await self._compose_with_lane(system, prompt, max_tokens)
        if remote:
            return remote
        try:
            from backend.core.prime_client import get_prime_client

            client = await get_prime_client()
            response = await asyncio.wait_for(
                client.generate(
                    prompt=prompt,
                    system_prompt=system,
                    max_tokens=max_tokens,
                    temperature=0.2,
                ),
                timeout=float(os.getenv("JARVIS_WEB_ANSWER_TIMEOUT_S", "45")),
            )
            text = (getattr(response, "content", "") or "").strip()
            if text and getattr(response, "source", "") != "degraded":
                return text
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- the extractive summary still answers
            logger.info("[WebSearchAgent] Mind unavailable for synthesis (%s); extractive summary", exc)
        return str(report.get("summary") or "").strip() or "Here is what I found."

    @staticmethod
    async def _compose_with_lane(system: str, prompt: str, max_tokens: int) -> str:
        """The answer from the voice brain lane's fast brain ("" when the lane
        cannot serve: switched off, not configured, a fault -- logged)."""
        try:
            from backend.core import voice_brain_lane as lane

            if lane.brain_config(lane.FAST) is None:
                return ""
            return await lane.complete(lane.FAST, [{"role": "system", "content": system},
                                                   {"role": "user", "content": prompt}],
                                       caller_id="web_answer", max_tokens=max_tokens)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- the next composer answers
            logger.info("[WebSearchAgent] voice brain lane unavailable for synthesis (%s: %s)",
                        type(exc).__name__, exc)
            return ""

    async def _handle_custom_request(self, message: AgentMessage) -> None:
        msg_type = str(message.payload.get("type", "")).strip().lower()
        if msg_type not in {"web_search_request", "web_research_request"}:
            return

        try:
            result = await self.execute_task(message.payload)
        except Exception as exc:
            result = {"status": "error", "error": str(exc)}

        if not self.message_bus:
            return
        if not message.from_agent or message.from_agent == self.agent_name:
            return

        await self.publish(
            to_agent=message.from_agent,
            message_type=MessageType.CUSTOM,
            payload={
                "type": "web_research_response",
                "request_id": message.message_id,
                "result": result,
            },
            priority=MessagePriority.NORMAL,
        )

    async def _record_history(self, record: Dict[str, Any]) -> None:
        self._history.append({
            "timestamp": datetime.utcnow().isoformat(),
            "record": record,
        })
        if len(self._history) > self._history_limit:
            self._history = self._history[-self._history_limit:]

    async def _store_knowledge(
        self,
        query: str,
        report: Dict[str, Any],
        knowledge_type: KnowledgeType,
    ) -> None:
        if not self.knowledge_graph:
            return
        try:
            self.note_knowledge(
                knowledge_type=knowledge_type,
                data={
                    "query": query,
                    "summary": report.get("summary") or report.get("report", {}).get("summary", ""),
                    "sources": report.get("sources") or report.get("report", {}).get("sources", []),
                },
                confidence=0.75,
                tags={"web_research", "live_information"},
            )
        except Exception as exc:
            logger.debug("WebSearchAgent knowledge write skipped: %s", exc)

    @staticmethod
    def _parse_type_filter(raw: Optional[Any]) -> Optional[Sequence[str]]:
        if raw is None:
            return None
        if isinstance(raw, (list, tuple, set)):
            values = [str(item).strip() for item in raw if str(item).strip()]
            return values or None
        values = [token.strip() for token in str(raw).split(",") if token.strip()]
        return values or None


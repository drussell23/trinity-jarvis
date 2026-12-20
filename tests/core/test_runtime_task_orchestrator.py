"""Tests for RuntimeTaskOrchestrator — universal task dispatcher."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.runtime_task_orchestrator import (
    RuntimeTaskOrchestrator,
    TaskResolution,
    TaskResult,
    StepResolution,
)


async def _resolved_without_acting(step, ctx):
    """A stand-in for ``_resolve_step`` that resolves without acting. The real
    one can carry a step out while resolving it (the core-contexts facade
    answers with the result), and a test of decomposition must not open the
    operator's browser (tests/desktop_guard.py)."""
    return StepResolution(step_goal=step["goal"], resolution=TaskResolution.UNRESOLVABLE,
                          agent_name=None, capability_used=None, synthesized=False,
                          error="not carried out in this test")


class TestTaskResolution:
    def test_enum_values(self):
        assert TaskResolution.EXISTING_AGENT == "existing_agent"
        assert TaskResolution.EPHEMERAL_TOOL == "ephemeral_tool"
        assert TaskResolution.GOVERNANCE_OP == "governance_op"
        assert TaskResolution.UNRESOLVABLE == "unresolvable"


class TestRuntimeTaskOrchestrator:
    @pytest.mark.asyncio
    async def test_execute_with_no_deps(self):
        """With no dependencies injected, falls back gracefully."""
        orch = RuntimeTaskOrchestrator()
        result = await orch.execute("do something")
        assert isinstance(result, TaskResult)
        assert result.original_query == "do something"

    @pytest.mark.asyncio
    async def test_decompose_fallback_single_step(self):
        """What the Mind left unnamed is one step, never split by guessing."""
        orch = RuntimeTaskOrchestrator()
        result = await orch.execute("do something simple")
        assert len(result.steps) == 1
        assert result.steps[0].step_goal == "do something simple"

    @pytest.mark.asyncio
    async def test_resolve_existing_agent(self):
        registry = AsyncMock()
        agent_info = MagicMock()
        agent_info.agent_name = "synthesized_booking_agent"
        agent_info.load = 0.1
        registry.find_by_capability = AsyncMock(return_value=[agent_info])
        registry.get_agent = AsyncMock(return_value=agent_info)

        # A capability no binding declares resolves through the registry,
        # where synthesized and graduated agents register.
        orch = RuntimeTaskOrchestrator(registry=registry)
        step = {"goal": "book a table", "capability": "restaurant_booking",
                "classification_source": "jprime"}
        res = await orch._resolve_step(step, {})
        assert res.resolution == TaskResolution.EXISTING_AGENT
        assert res.agent_name == "synthesized_booking_agent"
        registry.find_by_capability.assert_awaited_with("restaurant_booking")

    @pytest.mark.asyncio
    async def test_resolve_code_change_to_governance(self):
        gls = AsyncMock()
        gls.submit = AsyncMock(return_value=MagicMock())
        orch = RuntimeTaskOrchestrator(gls=gls)
        result = await orch.execute("fix bug in auth.py")
        assert any(s.resolution == TaskResolution.GOVERNANCE_OP for s in result.steps)

    @pytest.mark.asyncio
    async def test_resolve_ephemeral_synthesis(self):
        prime = AsyncMock()
        prime.generate = AsyncMock(return_value=MagicMock(
            content="async def execute(): return {'success': True}",
            tokens_used=50,
            source="mock",
        ))
        orch = RuntimeTaskOrchestrator(prime_client=prime)
        result = await orch.execute("convert this CSV to JSON")
        assert any(s.synthesized for s in result.steps)

    @pytest.mark.asyncio
    async def test_unresolvable_step(self):
        orch = RuntimeTaskOrchestrator()
        result = await orch.execute("do something impossible with no tools")
        assert any(s.resolution == TaskResolution.UNRESOLVABLE for s in result.steps)

    @pytest.mark.asyncio
    async def test_consciousness_records_outcome(self):
        consciousness = AsyncMock()
        consciousness.record_operation_outcome = AsyncMock()
        orch = RuntimeTaskOrchestrator(consciousness=consciousness)
        await orch.execute("test task")
        consciousness.record_operation_outcome.assert_called_once()

    def test_is_code_change(self):
        assert RuntimeTaskOrchestrator._is_code_change("fix bug in auth.py")
        assert RuntimeTaskOrchestrator._is_code_change("implement the new feature")
        assert not RuntimeTaskOrchestrator._is_code_change("search youtube for videos")
        assert not RuntimeTaskOrchestrator._is_code_change("open my email")

    def test_extract_url(self):
        assert "youtube.com" in RuntimeTaskOrchestrator._extract_url("go to youtube")
        assert "google.com" in RuntimeTaskOrchestrator._extract_url("search on google")
        assert "example.com" in RuntimeTaskOrchestrator._extract_url("visit https://example.com/page")

    def test_build_summary(self):
        steps = [
            StepResolution("step1", TaskResolution.EXISTING_AGENT, "agent1", "cap1", False),
            StepResolution("step2", TaskResolution.EPHEMERAL_TOOL, None, None, True, error="failed"),
        ]
        summary = RuntimeTaskOrchestrator._build_summary("test", steps)
        # What the user hears says a step failed, in words meant for them --
        # not the failed step's exception text.
        assert "1 of 2" in summary and "something went wrong in that step" in summary


# ---------------------------------------------------------------------------
# Structured dispatch integration tests
# ---------------------------------------------------------------------------


class TestStructuredDispatch:
    """Tests that dispatch uses live agent instances, not dummy dicts."""

    @pytest.mark.asyncio
    async def test_a_mind_named_capability_reaches_its_tool_with_the_structured_goal(self):
        """A step the Mind assigned web_research runs that tool with the
        step's own fields, and what it answered is the result."""
        from backend.core import web_tools

        research = AsyncMock(return_value={"summary": "", "sources": [
            {"url": "https://example.org", "title": "E", "read_success": True}]})
        compose = AsyncMock(return_value="The Dodgers won [1].")
        orch = RuntimeTaskOrchestrator()
        with patch.object(web_tools, "_service", return_value=MagicMock(research=research)), \
             patch.object(web_tools, "compose_answer", compose):
            result = await orch.execute(
                query="find out who won the world series",
                context={"capability": "web_research", "classification_source": "jprime",
                         "search_query": "world series winner"})

        research.assert_awaited_once()
        assert research.await_args.kwargs["query"] == "world series winner"
        assert compose.await_args.args[0] == "find out who won the world series"
        assert result.success is True and "The Dodgers won" in str(result.steps[0].result)
        assert "Dodgers" in result.summary  # the agent's answer IS the reply

    @pytest.mark.asyncio
    async def test_classifier_browser_decision_outranks_keyword_agents(self):
        """A step the classifier marked as a browser task takes the
        open-then-see path even when a registry agent matches its keywords."""
        registry = AsyncMock()
        registry.find_by_capability = AsyncMock(return_value=[
            MagicMock(agent_name="web_search_agent", load=0.0),
        ])
        keyword_agent = AsyncMock()
        orch = RuntimeTaskOrchestrator(registry=registry)
        orch._live_agents["web_search_agent"] = keyword_agent

        with patch.object(orch, "_dispatch_to_vision", AsyncMock(return_value={
            "success": True, "result": "Opened https://www.youtube.com/results?search_query=nba",
        })) as vision:
            result = await orch.execute(
                query="search youtube for nba",
                context={"provider": "youtube", "search_query": "nba", "action_category": "browser"},
            )

        vision.assert_awaited_once()
        keyword_agent.execute_task.assert_not_called()
        assert result.steps[0].resolution == TaskResolution.VISION_ACTION
        assert result.summary.startswith("Opened")

    @pytest.mark.asyncio
    async def test_unserved_capability_is_reported_as_a_gap_and_routing_continues(self):
        """A capability nothing serves goes to the GapSignalBus (synthesis)
        and the remaining routes still run."""
        registry = AsyncMock()
        registry.find_by_capability = AsyncMock(return_value=[])
        orch = RuntimeTaskOrchestrator(registry=registry)
        bus = MagicMock()
        with patch("backend.neural_mesh.synthesis.gap_signal_bus.get_gap_signal_bus",
                   return_value=bus):
            step = {"goal": "book a table", "capability": "restaurant_booking",
                    "classification_source": "jprime"}
            assert await orch._resolve_named_capability(step, step["goal"], 0.0) is None
        event = bus.emit.call_args[0][0]
        assert event.task_type == "restaurant_booking" and event.goal == "book a table"

    @pytest.mark.asyncio
    async def test_mind_decided_step_is_not_redecided_by_keyword(self):
        """No capability from the Mind is a decision: the goal's words
        ("look up", "news") must not pull a keyword-matched agent in."""
        registry = AsyncMock()
        registry.find_by_capability = AsyncMock(return_value=[
            MagicMock(agent_name="web_search_agent", load=0.0),
        ])
        orch = RuntimeTaskOrchestrator(registry=registry)
        step = {"goal": "look up the news", "classification_source": "jprime"}
        res = await orch._resolve_step(step, {})
        assert res.agent_name != "web_search_agent"
        registry.find_by_capability.assert_not_called()

    @pytest.mark.asyncio
    async def test_unknown_agent_raises_not_fallthrough(self):
        """Unknown agent id → explicit RuntimeError, no fallback to chat."""
        registry = AsyncMock()
        # Return empty for capability lookup → unresolvable
        registry.find_by_capability = AsyncMock(return_value=[])
        registry.get_agent = AsyncMock(return_value=None)

        orch = RuntimeTaskOrchestrator(registry=registry)
        result = await orch.execute("do something with unknown_agent")
        # Should mark as UNRESOLVABLE, not fake success
        assert any(s.resolution == TaskResolution.UNRESOLVABLE for s in result.steps)
        assert not result.success

    @pytest.mark.asyncio
    async def test_structured_fields_propagated_to_step(self):
        """Context fields (provider, url, search_query) flow into step dict."""
        orch = RuntimeTaskOrchestrator()
        fields = {
            "provider": "youtube",
            "search_query": "dogs",
            "url": "https://www.youtube.com/results?search_query=dogs",
        }
        resolved = AsyncMock(side_effect=_resolved_without_acting)
        with patch.object(orch, "_resolve_step", resolved):       # the step is read, not carried out
            result = await orch.execute(query="search youtube for dogs", context=dict(fields))
        assert result.steps[0].step_goal == "search youtube for dogs"
        assert resolved.await_args is not None
        step = resolved.await_args.args[0]
        assert {k: step.get(k) for k in fields} == fields


class TestIntentClassifierStructuredFields:
    """Tests that IntentClassifier emits structured routing fields."""

    def test_youtube_search_emits_provider_and_query(self):
        from backend.core.intent_classifier import get_intent_classifier, CommandIntent
        classifier = get_intent_classifier()
        result = classifier.classify("search youtube for nba highlights")
        assert result.intent == CommandIntent.ACTION
        assert result.provider == "youtube"
        assert result.search_query  # should have extracted "nba highlights"
        # Classifier does NOT emit URLs — agents resolve those
        assert result.url == ""

    def test_google_search_emits_structured_fields(self):
        from backend.core.intent_classifier import get_intent_classifier, CommandIntent
        classifier = get_intent_classifier()
        result = classifier.classify("search google for python tutorials")
        assert result.intent == CommandIntent.ACTION
        assert result.provider == "google"
        assert result.search_query  # "python tutorials" or similar
        assert result.url == ""  # no URL — agent resolves

    def test_open_app_emits_target_app(self):
        from backend.core.intent_classifier import get_intent_classifier, CommandIntent
        classifier = get_intent_classifier()
        result = classifier.classify("open apple music")
        assert result.intent == CommandIntent.ACTION
        assert result.target_app == "Apple Music"

    def test_query_has_no_structured_fields(self):
        from backend.core.intent_classifier import get_intent_classifier, CommandIntent
        classifier = get_intent_classifier()
        result = classifier.classify("what is the weather today")
        assert result.intent == CommandIntent.QUERY
        assert result.provider == ""
        assert result.url == ""


class TestAgentBindings:
    """Tests for the declarative agent bindings manifest."""

    def test_load_bindings_returns_all_defaults(self):
        from backend.core.agent_bindings import load_bindings
        bindings = load_bindings()
        assert "web_search_agent" in bindings
        assert "mail_calendar_agent" in bindings
        assert not {"visual_browser_agent", "google_workspace_agent", "execution_tier_router"} & set(bindings)
        assert len(bindings) >= 10

    def test_binding_has_capabilities(self):
        from backend.core.agent_bindings import load_bindings
        bindings = load_bindings()
        web = bindings["web_search_agent"]
        assert "web_research" in web.capabilities
        assert "read_web_page" in web.capabilities

    def test_binding_has_import_spec(self):
        from backend.core.agent_bindings import load_bindings
        bindings = load_bindings()
        web = bindings["web_search_agent"]
        assert web.is_tools and web.tools().__name__ == web.module == "backend.core.web_tools"

    @pytest.mark.asyncio
    async def test_a_tool_module_is_dispatched_by_its_action_and_creates_no_agent(self):
        from backend.core import web_tools
        page = AsyncMock(return_value={"title": "T"})
        orch = RuntimeTaskOrchestrator()
        with patch.object(web_tools, "_service", return_value=MagicMock(read_page=page)):
            out = await orch._dispatch_to_agent("web_search_agent", "read it", {
                "goal": "read it", "capability": "read_web_page", "args": {"url": "https://example.org"}})
        assert out["result"] == {"title": "T"} and page.await_args.kwargs["url"] == "https://example.org"
        assert orch._live_agents == {}

    @pytest.mark.asyncio
    async def test_a_tool_call_that_does_not_fit_its_contract_never_runs(self):
        from backend.core import web_tools
        orch = RuntimeTaskOrchestrator()
        with patch.object(web_tools, "_service", side_effect=AssertionError("it ran")):
            out = await orch._dispatch_to_agent("web_search_agent", "read it", {
                "goal": "read it", "capability": "read_web_page", "args": {}})
        assert out["success"] is False and out["invalid_request"]["problems"]


class TestDispatchToABoundOwner:
    """Who runs a resolved step: nobody when it is not set up here, the live
    agent, the registry's, or an error that says there is none."""

    STEP = {"goal": "book a table", "capability": "restaurant_booking"}

    @staticmethod
    def _bound(monkeypatch, **binding):
        from backend.core import agent_bindings
        stand_in = MagicMock(is_tools=False, capabilities=["restaurant_booking"], **binding)
        monkeypatch.setattr(agent_bindings, "get_agent_bindings", lambda: {"booking_agent": stand_in})

    @pytest.mark.asyncio
    async def test_one_that_is_not_set_up_says_what_it_needs_and_runs_nothing(self, monkeypatch):
        from backend.core import optional_dependencies
        noted = []
        monkeypatch.setattr(optional_dependencies, "note_missing", lambda *a: noted.append(a))
        self._bound(monkeypatch, missing_requirements=lambda: ["opentable.client", "maps"])
        orch = RuntimeTaskOrchestrator()
        orch._get_live_agent = AsyncMock(side_effect=AssertionError("it ran"))
        out = await orch._dispatch_to_agent("booking_agent", "book a table", self.STEP)
        assert out == {"success": False, "result": "booking agent is not set up on this machine: "
                                                   "it needs opentable.client, maps installed"}
        assert noted == [("opentable", "booking agent"), ("maps", "booking agent")]

    @pytest.mark.asyncio
    async def test_the_live_agent_gets_the_action_and_its_answer_is_the_answer(self, monkeypatch):
        self._bound(monkeypatch, missing_requirements=lambda: [])
        agent = MagicMock(execute_task=AsyncMock(return_value={"booked": True}))
        orch = RuntimeTaskOrchestrator(registry=MagicMock(get_agent=AsyncMock(side_effect=AssertionError("asked"))))
        orch._get_live_agent = AsyncMock(return_value=agent)
        assert await orch._dispatch_to_agent("booking_agent", "book a table", self.STEP) == {"booked": True}
        assert agent.execute_task.await_args.args[0]["action"] == "restaurant_booking"

    @pytest.mark.asyncio
    async def test_an_agent_only_the_registry_holds_runs_from_there(self, monkeypatch):
        from backend.core import agent_bindings
        monkeypatch.setattr(agent_bindings, "get_agent_bindings", dict)
        held = MagicMock(execute_task=AsyncMock(return_value={"booked": True}))
        orch = RuntimeTaskOrchestrator(registry=MagicMock(get_agent=AsyncMock(return_value=held)))
        orch._get_live_agent = AsyncMock(return_value=None)
        assert await orch._dispatch_to_agent("booking_agent", "book a table", self.STEP) == {"booked": True}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("live, held", [(None, None), (object(), None), (None, object())])
    async def test_with_nobody_able_to_run_it_that_is_an_error_not_a_success(self, monkeypatch, live, held):
        from backend.core import agent_bindings
        monkeypatch.setattr(agent_bindings, "get_agent_bindings", dict)
        for registry in (MagicMock(get_agent=AsyncMock(return_value=held)), None):
            orch = RuntimeTaskOrchestrator(registry=registry)
            orch._get_live_agent = AsyncMock(return_value=live)
            with pytest.raises(RuntimeError, match="no live instance"):
                await orch._dispatch_to_agent("booking_agent", "book a table", self.STEP)


class TestActsOnlyOnTheOpenedWindow:
    @pytest.mark.asyncio
    async def test_no_screen_action_when_the_opened_window_is_not_in_front(self):
        """Screen work after an open clicks and types into the foreground
        window; if the opened one is not there, nothing may be typed."""
        from backend.core.desktop_open import OpenOutcome

        orch = RuntimeTaskOrchestrator()
        opened = OpenOutcome(True, "url", "https://news.example", "https://news.example",
                             "shell", in_front=False)
        lean = MagicMock()
        with patch.object(orch, "_resolve_open_target", AsyncMock(return_value={
                "open": "url", "url": "https://news.example", "completes_goal": False,
                "remaining": "click the top story"})), \
             patch("backend.core.desktop_open.open_url", AsyncMock(return_value=opened)), \
             patch("backend.vision.lean_loop.LeanVisionLoop.get_instance", return_value=lean):
            result = await orch._dispatch_to_vision("open the news and click the top story", {})
        lean.run.assert_not_called()
        assert result["success"] is False and "front" in result["result"]


class TestBuiltInRoutes:
    @pytest.mark.asyncio
    async def test_open_route_capability_goes_to_open_then_see(self):
        orch = RuntimeTaskOrchestrator()
        step = {"goal": "open notepad", "capability": "open_for_user",
                "classification_source": "jprime"}
        res = await orch._resolve_step(step, {})
        assert res.resolution == TaskResolution.VISION_ACTION
        assert res.capability_used == "open_for_user"

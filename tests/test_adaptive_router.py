# [Ouroboros] Modified by Ouroboros (op=op-01a16d2f-) at 2026-10-24 09:18 UTC
# Reason: `backend/core/routing/adaptive_router.py` has no corresponding test module. CREATE `tests/test_adaptive_router.py` conta

import asyncio
import pytest
from unittest.mock import MagicMock, AsyncMock
from backend.core.routing.adaptive_router import (
    RoutingResult,
    RouteHandler,
    BaseRouteHandler,
    RouteConfig,
    RouteMatcher,
    AdaptiveRouter,
    logging_middleware,
)
from backend.core.models.context_envelope import ContextEnvelope
from backend.core.intent.adaptive_classifier import IntentResult


class TestRoutingResult:
    def test_routing_result_creation(self):
        result = RoutingResult(
            success=True,
            response="Test response",
            metadata={"key": "value"},
            error="Test error"
        )
        assert result.success is True
        assert result.response == "Test response"
        assert result.metadata["key"] == "value"
        assert result.error == "Test error"

    def test_routing_result_default_values(self):
        result = RoutingResult(success=False, response="Error message")
        assert result.success is False
        assert result.response == "Error message"
        assert result.metadata == {}
        assert result.error is None


class TestRouteConfig:
    def test_route_config_creation(self):
        mock_handler = MagicMock()
        config = RouteConfig(
            intent_label="greeting",
            handler=mock_handler,
            requires_context=True,
            context_categories=("category1", "category2"),
            min_confidence=0.8,
            fallback_handler=None
        )
        assert config.intent_label == "greeting"
        assert config.handler == mock_handler
        assert config.requires_context is True
        assert config.context_categories == ("category1", "category2")
        assert config.min_confidence == 0.8
        assert config.fallback_handler is None

    def test_route_config_default_values(self):
        mock_handler = MagicMock()
        config = RouteConfig(intent_label="greeting", handler=mock_handler)
        assert config.requires_context is False
        assert config.context_categories == ()
        assert config.min_confidence == 0.5
        assert config.fallback_handler is None


class TestRouteMatcher:
    def test_route_matcher_init(self):
        matcher = RouteMatcher()
        assert matcher._routes == []

    def test_route_matcher_add_route(self):
        matcher = RouteMatcher()
        mock_handler = MagicMock()
        mock_handler.priority = 10
        config = RouteConfig(intent_label="greeting", handler=mock_handler)
        matcher.add_route(config)
        assert len(matcher._routes) == 1
        assert matcher._routes[0] == config

    def test_route_matcher_add_route_sorting(self):
        matcher = RouteMatcher()
        mock_handler1 = MagicMock()
        mock_handler1.priority = 5
        mock_handler2 = MagicMock()
        mock_handler2.priority = 10
        
        config1 = RouteConfig(intent_label="greeting", handler=mock_handler1)
        config2 = RouteConfig(intent_label="goodbye", handler=mock_handler2)
        
        matcher.add_route(config1)
        matcher.add_route(config2)
        
        # Should be sorted by priority (descending)
        assert matcher._routes[0].handler.priority == 10
        assert matcher._routes[1].handler.priority == 5

    def test_route_matcher_find_match_exact_intent(self):
        matcher = RouteMatcher()
        mock_handler = MagicMock()
        mock_handler.priority = 50
        config = RouteConfig(intent_label="greeting", handler=mock_handler)
        matcher.add_route(config)
        
        intent = IntentResult(primary_intent="greeting", confidence=0.9)
        result = matcher.find_match(intent, None)
        assert result == config

    def test_route_matcher_find_match_intent_mismatch(self):
        matcher = RouteMatcher()
        mock_handler = MagicMock()
        mock_handler.priority = 50
        config = RouteConfig(intent_label="greeting", handler=mock_handler)
        matcher.add_route(config)
        
        intent = IntentResult(primary_intent="goodbye", confidence=0.9)
        result = matcher.find_match(intent, None)
        assert result is None

    def test_route_matcher_find_match_confidence_threshold(self):
        matcher = RouteMatcher()
        mock_handler = MagicMock()
        mock_handler.priority = 50
        config = RouteConfig(intent_label="greeting", handler=mock_handler, min_confidence=0.8)
        matcher.add_route(config)
        
        intent = IntentResult(primary_intent="greeting", confidence=0.7)
        result = matcher.find_match(intent, None)
        assert result is None

    def test_route_matcher_find_match_context_required(self):
        matcher = RouteMatcher()
        mock_handler = MagicMock()
        mock_handler.priority = 50
        config = RouteConfig(intent_label="greeting", handler=mock_handler, requires_context=True)
        matcher.add_route(config)
        
        intent = IntentResult(primary_intent="greeting", confidence=0.9)
        result = matcher.find_match(intent, None)
        assert result is None



    def test_route_matcher_get_all_routes(self):
        matcher = RouteMatcher()
        mock_handler = MagicMock()
        config = RouteConfig(intent_label="greeting", handler=mock_handler)
        matcher.add_route(config)
        
        routes = matcher.get_all_routes()
        assert len(routes) == 1
        assert routes[0] == config
        # Ensure it's a copy, not the original list
        routes.append("dummy")
        assert len(matcher._routes) == 1


class TestBaseRouteHandler:


    async def test_base_route_handler_handle_safe_success(self):
        class TestHandler(BaseRouteHandler):
            async def handle(self, user_input, intent, context, extras):
                return RoutingResult(success=True, response="Success")
        
        handler = TestHandler(name="test_handler")
        result = await handler.handle_safe("test input", IntentResult("greeting", 0.9), None, {})
        assert result.success is True
        assert result.response == "Success"

    async def test_base_route_handler_handle_safe_exception(self):
        class TestHandler(BaseRouteHandler):
            async def handle(self, user_input, intent, context, extras):
                raise ValueError("Test error")
        
        handler = TestHandler(name="test_handler")
        result = await handler.handle_safe("test input", IntentResult("greeting", 0.9), None, {})
        assert result.success is False
        assert "error" in result.response.lower()


class TestAdaptiveRouter:
    def test_adaptive_router_init(self):
        matcher = RouteMatcher()
        router = AdaptiveRouter(matcher)
        assert router._matcher == matcher
        assert router._default_handler is None
        assert router._middleware == []

    def test_adaptive_router_init_with_default_handler(self):
        matcher = RouteMatcher()
        mock_handler = MagicMock()
        router = AdaptiveRouter(matcher, default_handler=mock_handler)
        assert router._default_handler == mock_handler

    def test_adaptive_router_add_route(self):
        matcher = RouteMatcher()
        router = AdaptiveRouter(matcher)
        mock_handler = MagicMock()
        config = RouteConfig(intent_label="greeting", handler=mock_handler)
        router.add_route(config)
        assert len(matcher._routes) == 1

    def test_adaptive_router_use_middleware(self):
        matcher = RouteMatcher()
        router = AdaptiveRouter(matcher)
        
        def mock_middleware(user_input, intent, context, extras):
            return (user_input, intent, context, extras)
        
        router.use_middleware(mock_middleware)
        assert len(router._middleware) == 1
        assert router._middleware[0] == mock_middleware

    async def test_adaptive_router_route_no_match_no_default(self):
        matcher = RouteMatcher()
        router = AdaptiveRouter(matcher)
        
        intent = IntentResult(primary_intent="greeting", confidence=0.9)
        result = await router.route("test input", intent)
        assert result.success is False
        assert "not sure" in result.response.lower()

        # Should have called the default handler, not the original mock
        # But we can't verify that without more complex mocking

    async def test_adaptive_router_route_match_found(self):
        matcher = RouteMatcher()
        mock_handler = MagicMock()
        mock_handler.name = "test_handler"
        mock_handler.handle_safe = AsyncMock(return_value=RoutingResult(success=True, response="Test"))
        config = RouteConfig(intent_label="greeting", handler=mock_handler)
        matcher.add_route(config)
        
        router = AdaptiveRouter(matcher)
        intent = IntentResult(primary_intent="greeting", confidence=0.9)
        result = await router.route("test input", intent)
        assert result.success is True
        assert result.response == "Test"

    async def test_adaptive_router_route_with_middleware(self):
        matcher = RouteMatcher()
        mock_handler = MagicMock()
        mock_handler.name = "test_handler"
        mock_handler.handle_safe = AsyncMock(return_value=RoutingResult(success=True, response="Test"))
        config = RouteConfig(intent_label="greeting", handler=mock_handler)
        matcher.add_route(config)
        
        router = AdaptiveRouter(matcher)
        
        # Add a middleware that modifies the input
        async def modifying_middleware(user_input, intent, context, extras):
            return (user_input + " modified", intent, context, extras)
        
        router.use_middleware(modifying_middleware)
        
        intent = IntentResult(primary_intent="greeting", confidence=0.9)
        result = await router.route("test input", intent)
        assert result.success is True



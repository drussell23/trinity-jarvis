# [Ouroboros] Modified by Ouroboros (op=op-01a135b2-) at 2026-10-13 14:43 UTC
# Reason: [auto] uncovered_module: test_dependency_analyzer.py  `backend/intelligence/dependency_analyzer.py` has no corresponding

from __future__ import annotations
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from pathlib import Path
from backend.intelligence.dependency_analyzer import (
    DependencyAnalyzer,
    DependencyConfig,
    SymbolType,
    VisibilityScope,
    SymbolLocation,
    Symbol,
    Dependency,
    DependencyType,
    APIUsage,
    ImpactLevel,
    BreakingChange,
    CircularDependency,
    DeadCode,
    ImpactAnalysis,
    SymbolExtractor,
    DependencyGraph,
)

class _FakeFileReader:
    def __init__(self, content=""):
        self.content = content
        self.calls = []

    async def read_file(self, path):
        self.calls.append(path)
        return self.content


class _FakeAnalyzer:
    def __init__(self):
        self.analyzed_files = []

    async def analyze_file(self, file_path):
        self.analyzed_files.append(file_path)
        return {}, []


def test_dependency_config_defaults():
    config = DependencyConfig()
    assert config.MAX_TRANSITIVE_DEPTH == 10
    assert config.MAX_FILES_ANALYZE == 10000
    assert config.GRAPH_CACHE_TTL == 3600
    assert config.TRACK_CALL_ARGUMENTS is True
    assert config.TRACK_ATTRIBUTE_ACCESS is True
    assert config.DETECT_DEAD_CODE is True
    assert config.CROSS_REPO_ENABLED is True


def test_symbol_visibility_scopes():
    # Test public symbol
    sym1 = Symbol(
        name="public_func",
        qualified_name="module.public_func",
        symbol_type=SymbolType.FUNCTION,
        location=SymbolLocation(Path("test.py"), 1, 0),
        visibility=VisibilityScope.PUBLIC
    )
    assert sym1.is_public() is True

    # Test protected symbol
    sym2 = Symbol(
        name="_protected_func",
        qualified_name="module._protected_func",
        symbol_type=SymbolType.FUNCTION,
        location=SymbolLocation(Path("test.py"), 1, 0),
        visibility=VisibilityScope.PROTECTED
    )
    assert sym2.is_public() is False

    # Test private symbol
    sym3 = Symbol(
        name="__private_func",
        qualified_name="module.__private_func",
        symbol_type=SymbolType.FUNCTION,
        location=SymbolLocation(Path("test.py"), 1, 0),
        visibility=VisibilityScope.PRIVATE
    )
    assert sym3.is_public() is False


@pytest.mark.asyncio
async def test_symbol_extractor_basic_extraction():
    source = "def hello(): pass"
    extractor = SymbolExtractor(Path("test.py"), source)
    symbols, dependencies = extractor.extract()
    assert len(symbols) >= 1
    assert len(dependencies) == 0


@pytest.mark.asyncio
async def test_dependency_graph_operations():
    graph = DependencyGraph()
    
    # Test adding symbol
    symbol = Symbol(
        name="test_func",
        qualified_name="module.test_func",
        symbol_type=SymbolType.FUNCTION,
        location=SymbolLocation(Path("test.py"), 1, 0),
        visibility=VisibilityScope.PUBLIC
    )
    graph.add_symbol(symbol)
    
    # Test adding dependency
    dep = Dependency(
        source="module.test_func",
        target="builtins.print",
        dependency_type=DependencyType.CALL,
        location=SymbolLocation(Path("test.py"), 1, 0)
    )
    graph.add_dependency(dep)
    
    # Test getting dependents
    dependents = graph.get_dependents("module.test_func")
    assert isinstance(dependents, set)
    
    # Test getting dependencies
    deps = graph.get_dependencies("module.test_func")
    assert isinstance(deps, set)




@pytest.mark.asyncio
async def test_dependency_analyzer_file_analysis():
    # Mock file reader to avoid actual I/O
    with patch('backend.intelligence.dependency_analyzer.Path.read_text', return_value='def test(): pass'):
        analyzer = DependencyAnalyzer()
        result = await analyzer.analyze_file(Path("test.py"))
        assert isinstance(result, tuple)
        assert len(result) == 2




@pytest.mark.asyncio
async def test_impact_analysis_edge_cases():
    # Test impact calculation with no dependents
    graph = DependencyGraph()
    symbol = Symbol(
        name="test_func",
        qualified_name="module.test_func",
        symbol_type=SymbolType.FUNCTION,
        location=SymbolLocation(Path("test.py"), 1, 0),
        visibility=VisibilityScope.PUBLIC
    )
    graph.add_symbol(symbol)
    
    impact = graph.calculate_impact("module.test_func")
    assert impact == ImpactLevel.MINIMAL


@pytest.mark.asyncio
async def test_api_usage_edge_cases():
    # Test API usage with empty usages
    api_usage = APIUsage(symbol="test.symbol")
    assert api_usage.usage_count == 0
    assert len(api_usage.files_using) == 0


@pytest.mark.asyncio
async def test_circular_dependency_repr():
    cycle = CircularDependency(
        cycle=["a", "b", "c"],
        cycle_type="call",
        severity=3
    )
    assert str(cycle) == "a -> b -> c -> a"


@pytest.mark.asyncio
async def test_dead_code_repr():
    symbol = Symbol(
        name="test_func",
        qualified_name="module.test_func",
        symbol_type=SymbolType.FUNCTION,
        location=SymbolLocation(Path("test.py"), 1, 0),
        visibility=VisibilityScope.PUBLIC
    )
    dead_code = DeadCode(symbol=symbol, reason="unused", confidence=0.9)
    assert dead_code.symbol == symbol
    assert dead_code.reason == "unused"
    assert dead_code.confidence == 0.9


@pytest.mark.asyncio
async def test_breaking_change_repr():
    change = BreakingChange(
        symbol="test.symbol",
        change_type="removed",
        affected_files={Path("test.py")}
    )
    assert change.symbol == "test.symbol"
    assert change.change_type == "removed"
    assert len(change.affected_files) == 1

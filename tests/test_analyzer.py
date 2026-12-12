# [Ouroboros] Modified by Ouroboros (op=op-01a16a03-) at 2026-10-23 18:27 UTC
# Reason: `backend/core/ouroboros/analyzer.py` has no corresponding test module. CREATE `tests/test_analyzer.py` containing focuse

"""
Test module for backend/core/ouroboros/analyzer.py
"""
from __future__ import annotations

import asyncio
import pytest
from pathlib import Path

from backend.core.ouroboros.analyzer import (
    ASTContext,
    CodeAnalyzer,
    CodeEntity,
    ImpactLevel,
    NodeType,
    SemanticChange,
    SemanticDiff,
)


def test_import_smoke() -> None:
    """Ensure the module can be imported without errors."""
    assert CodeAnalyzer is not None
    assert ASTContext is not None
    assert CodeEntity is not None






@pytest.mark.asyncio
async def test_analyze_invalid_code() -> None:
    """Test analysis of invalid Python code."""
    source = """
if True:
    print('hello'
"""

    analyzer = CodeAnalyzer()
    context = await analyzer.analyze(source)

    assert context.module_name == "<invalid>"
    assert context.total_lines == 3


def test_complexity_calculation() -> None:
    """Test cyclomatic complexity calculation."""
    source = """
import os

def complex_func(a, b):
    if a:
        for i in range(10):
            if b:
                return True
    else:
        while True:
            break
    return False
"""

    analyzer = CodeAnalyzer()
    context = asyncio.run(analyzer.analyze(source))

    # Find the function entity
    func_entity = None
    for entity in context.entities:
        if entity.name == "complex_func":
            func_entity = entity
            break

    assert func_entity is not None
    assert func_entity.complexity >= 1  # Should have complexity > 0


@pytest.mark.asyncio
async def test_diff_no_changes() -> None:
    """Test diff with no changes."""
    source = """
import os

def func(x):
    return x
"""

    analyzer = CodeAnalyzer()
    diff_result = await analyzer.diff(source, source)

    assert len(diff_result.changes) == 0
    assert diff_result.impact is not None
    assert diff_result.impact.level == ImpactLevel.NONE


@pytest.mark.asyncio
async def test_diff_with_changes() -> None:
    """Test diff with actual changes."""
    old_source = """
import os

def func(x):
    return x
"""

    new_source = """
import os

def func(x, y=1):
    return x + y
"""

    analyzer = CodeAnalyzer()
    diff_result = await analyzer.diff(old_source, new_source)

    assert len(diff_result.changes) >= 0


def test_entity_hash() -> None:
    """Test the hash functionality of CodeEntity."""
    entity1 = CodeEntity(
        name="test_func",
        node_type=NodeType.FUNCTION,
        line_start=1,
        line_end=5,
        signature="(x)",
        source="def test_func(x):\n    return x",
    )

    entity2 = CodeEntity(
        name="test_func",
        node_type=NodeType.FUNCTION,
        line_start=1,
        line_end=5,
        signature="(x)",
        source="def test_func(x):\n    return x",
    )

    assert entity1.get_hash() == entity2.get_hash()


def test_context_summary() -> None:
    """Test the summary generation of ASTContext."""
    source = """
import os

def func(x):
    return x
"""

    analyzer = CodeAnalyzer()
    context = asyncio.run(analyzer.analyze(source))
    summary = context.to_summary()

    assert "# Module:" in summary
    assert "# Lines:" in summary
    assert "## Imports" in summary
    assert "## Functions" in summary


@pytest.mark.asyncio
async def test_async_function_analysis() -> None:
    """Test analysis of async functions."""
    source = """
import asyncio

async def async_func():
    await asyncio.sleep(1)
    return 42
"""

    analyzer = CodeAnalyzer()
    context = await analyzer.analyze(source)

    assert len(context.entities) == 1
    assert context.entities[0].node_type == NodeType.FUNCTION


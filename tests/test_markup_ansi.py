# [Ouroboros] Modified by Ouroboros (op=op-01a16a5b-) at 2026-10-23 20:04 UTC
# Reason: `backend/core/ouroboros/ui/markup_ansi.py` has no corresponding test module. CREATE `tests/test_markup_ansi.py` containi

"""Tests for markup_ansi module.

This file tests the three public functions in
backend/core/ouroboros/ui/markup_ansi.py:

* markup_to_ansi()
* markup_to_plain()
* toolbar_fragments()
"""
from __future__ import annotations

import io
from typing import Any

import pytest

from backend.core.ouroboros.ui.markup_ansi import (
    markup_to_ansi,
    markup_to_plain,
    toolbar_fragments,
)


class _FakeConsole:
    def __init__(self, is_terminal: bool = True, color_system: str | None = "truecolor", width: int = 80):
        self.is_terminal = is_terminal
        self.color_system = color_system
        self.width = width


def test_markup_to_ansi_import_smoke() -> None:
    """Ensure the module can be imported and all expected functions are present."""
    assert callable(markup_to_ansi)
    assert callable(markup_to_plain)
    assert callable(toolbar_fragments)




def test_markup_to_ansi_with_console() -> None:
    """Test markup_to_ansi with a fake console object."""
    console = _FakeConsole(is_terminal=False, color_system="standard", width=100)
    result = markup_to_ansi("[red]test[/red]", console=console)
    assert '\x1b[31m' in result  # red
    assert 'test' in result


def test_markup_to_ansi_with_width() -> None:
    """Test that width parameter is passed through correctly."""
    result = markup_to_ansi("Hello", width=50)
    # Should produce some ANSI codes and text
    assert 'Hello' in result


    

def test_markup_to_plain_normal_case() -> None:
    """Test normal operation of markup_to_plain with standard Rich markup."""
    result = markup_to_plain("[bold]Hello[/bold] [cyan]World[/cyan]")
    assert result == "Hello World"


def test_markup_to_plain_handles_exceptions() -> None:
    """Test that markup_to_plain degrades gracefully on errors."""
    # This should never raise, even if rich.markup.render fails
    result = markup_to_plain(None)
    assert isinstance(result, str)


def test_toolbar_fragments_normal_case() -> None:
    """Test normal operation of toolbar_fragments with standard Rich markup."""
    from prompt_toolkit.formatted_text import ANSI
    
    result = toolbar_fragments("[bold]test[/bold]")
    assert isinstance(result, ANSI)
    # The value inside should be a string containing ANSI codes
    assert 'test' in str(result.value)  # .value contains the actual ANSI string


def test_toolbar_fragments_handles_exceptions() -> None:
    """Test that toolbar_fragments degrades gracefully on errors."""
    # Mock the ANSI constructor to raise an exception
    import prompt_toolkit.formatted_text
    
    original_ansi = prompt_toolkit.formatted_text.ANSI
    try:
        def failing_ansi_constructor(value):
            raise Exception("Test failure")
        
        prompt_toolkit.formatted_text.ANSI = failing_ansi_constructor
        result = toolbar_fragments("[bold]test[/bold]")
        # Should fall back to plain text
        assert isinstance(result, str)  # Plain string fallback
    finally:
        prompt_toolkit.formatted_text.ANSI = original_ansi


def test_toolbar_fragments_with_console() -> None:
    """Test toolbar_fragments with a fake console."""
    from prompt_toolkit.formatted_text import ANSI
    
    console = _FakeConsole(is_terminal=False, color_system="standard", width=100)
    result = toolbar_fragments("[red]test[/red]", console=console)
    assert isinstance(result, ANSI)

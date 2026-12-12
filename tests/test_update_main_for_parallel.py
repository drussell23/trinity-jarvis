# [Ouroboros] Modified by Ouroboros (op=op-01a1357c-) at 2026-10-13 13:46 UTC
# Reason: [auto] uncovered_module: test_update_main_for_parallel.py  `backend/update_main_for_parallel.py` has no corresponding te

from __future__ import annotations
import os
import sys
from pathlib import Path
import tempfile
import shutil
import pytest

# Add the repository root to Python path
_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from backend.update_main_for_parallel import update_main_py


def test_update_main_py_import_smoke_test() -> None:
    """Test that the module can be imported without errors."""
    assert callable(update_main_py)


def test_update_main_py_missing_main_file() -> None:
    """Test behavior when main.py does not exist in current directory."""
    # Create a temporary directory
    with tempfile.TemporaryDirectory() as tmpdir:
        original_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            # Should return False when main.py doesn't exist
            result = update_main_py()
            assert result is False
        finally:
            os.chdir(original_cwd)


def test_update_main_py_already_updated() -> None:
    """Test behavior when main.py already contains OPTIMIZE_STARTUP."""
    with tempfile.TemporaryDirectory() as tmpdir:
        original_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            # Create a mock main.py with OPTIMIZE_STARTUP
            with open('main.py', 'w') as f:
                f.write('OPTIMIZE_STARTUP = True\nprint("Hello")\n')
            
            # Should return True when already updated
            result = update_main_py()
            assert result is True
        finally:
            os.chdir(original_cwd)


def test_update_main_py_with_fastapi_import() -> None:
    """Test behavior with a main.py that has FastAPI import."""
    with tempfile.TemporaryDirectory() as tmpdir:
        original_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            # Create a mock main.py with FastAPI import
            with open('main.py', 'w') as f:
                f.write('from fastapi import FastAPI\napp = FastAPI()\n')
            
            # Should not fail and return True
            result = update_main_py()
            assert result is True
        finally:
            os.chdir(original_cwd)


def test_update_main_py_no_fastapi_import() -> None:
    """Test behavior when main.py doesn't have FastAPI import."""
    with tempfile.TemporaryDirectory() as tmpdir:
        original_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            # Create a mock main.py without FastAPI import
            with open('main.py', 'w') as f:
                f.write('import os\nprint("Hello")\n')
            
            # Should return False when can't find FastAPI import
            result = update_main_py()
            assert result is False
        finally:
            os.chdir(original_cwd)

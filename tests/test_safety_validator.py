# [Ouroboros] Modified by Ouroboros (op=op-01a1578f-) at 2026-10-20 04:46 UTC
# Reason: `backend/macos_helper/autonomy/safety_validator.py` has no corresponding test module. CREATE `tests/test_safety_validato

from __future__ import annotations
import asyncio
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
import pytest
from unittest.mock import AsyncMock, MagicMock, patch, call

from backend.macos_helper.autonomy.safety_validator import (
    SafetyLevel,
    ConstraintType,
    CheckSeverity,
    ValidationResult,
    SafetyConstraint,
    SafetyCheck,
    RiskFactor,
    RiskAssessment,
    SafetyCheckResult,
    SafetyValidatorConfig,
    SafetyValidator,
    get_safety_validator,
    start_safety_validator,
    stop_safety_validator,
)


class TestSafetyValidator:


    @pytest.mark.asyncio
    async def test_start_already_running(self):
        """Test start when already running."""
        validator = SafetyValidator()
        validator._is_running = True
        
        await validator.start()
        
        assert validator._is_running is True

    @pytest.mark.asyncio
    async def test_start_success(self):
        """Test successful start."""
        validator = SafetyValidator()
        
        await validator.start()
        
        assert validator._is_running is True

    @pytest.mark.asyncio
    async def test_stop_not_running(self):
        """Test stop when not running."""
        validator = SafetyValidator()
        
        await validator.stop()
        
        assert validator._is_running is False

    @pytest.mark.asyncio
    async def test_stop_success(self):
        """Test successful stop."""
        validator = SafetyValidator()
        validator._is_running = True
        
        await validator.stop()
        
        assert validator._is_running is False


    @pytest.mark.asyncio
    async def test_is_running(self):
        """Test is_running property."""
        validator = SafetyValidator()
        
        # Test when not running
        assert validator.is_running is False
        
        # Test when running
        validator._is_running = True
        assert validator.is_running is True






    @pytest.mark.asyncio
    async def test_remove_constraint_not_found(self):
        """Test removing a constraint that doesn't exist."""
        validator = SafetyValidator()
        
        result = validator.remove_constraint("nonexistent")
        
        assert result is False


    @pytest.mark.asyncio
    async def test_enable_constraint_success(self):
        """Test enabling a constraint that exists."""
        validator = SafetyValidator()
        
        # Add a constraint first
        constraint = SafetyConstraint(
            name="test_constraint",
            description="Test constraint",
            constraint_type=ConstraintType.PATH_RESTRICTION,
            severity=CheckSeverity.WARNING,
            condition=lambda x: True,
            error_message="Constraint failed"
        )
        validator.add_constraint(constraint)
        
        result = validator.enable_constraint("test_constraint")
        
        assert result is True
        assert validator._constraints[0].enabled is True


    @pytest.mark.asyncio
    async def test_enable_constraint_not_found(self):
        """Test enabling a constraint that doesn't exist."""
        validator = SafetyValidator()
        
        result = validator.enable_constraint("nonexistent")
        
        assert result is False




    @pytest.mark.asyncio
    async def test_disable_constraint_not_found(self):
        """Test disabling a constraint that doesn't exist."""
        validator = SafetyValidator()
        
        result = validator.disable_constraint("nonexistent")
        
        assert result is False






    @pytest.mark.asyncio
    async def test_get_safety_validator_singleton(self):
        """Test that get_safety_validator returns the same instance."""
        validator1 = get_safety_validator()
        validator2 = get_safety_validator()
        
        assert validator1 is validator2


    @pytest.mark.asyncio
    async def test_start_safety_validator(self):
        """Test start_safety_validator function."""
        # Mock the SafetyValidator.start method to avoid actual start logic
        with patch('backend.macos_helper.autonomy.safety_validator.SafetyValidator.start') as mock_start:
            mock_start.return_value = None
            
            validator = await start_safety_validator()
            
            assert isinstance(validator, SafetyValidator)
            mock_start.assert_called_once()



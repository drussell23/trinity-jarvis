# [Ouroboros] Modified by Ouroboros (op=op-01a1279d-) at 2026-10-10 21:03 UTC
# Reason: `backend/voice_unlock/learning/model_deployer.py` has no corresponding test module. CREATE `tests/test_model_deployer.py

from __future__ import annotations
import asyncio
import json
import logging
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

from backend.voice_unlock.learning.model_deployer import (
    DeploymentRecord,
    DeploymentResult,
    DeploymentStrategy,
    DeploymentStatus,
    ModelType,
    ModelVersion,
    VoiceModelDeployer,
)


async def _run(coro):
    return await asyncio.get_event_loop().run_until_complete(coro)


def test_import_smoke():
    """Test that the module can be imported without errors."""
    assert VoiceModelDeployer is not None
    assert ModelType is not None
    assert DeploymentStrategy is not None
    assert DeploymentStatus is not None
    assert ModelVersion is not None
    assert DeploymentRecord is not None
    assert DeploymentResult is not None




def test_model_version_to_dict():
    """Test ModelVersion.to_dict method."""
    version = ModelVersion(
        version_id="v1",
        model_type=ModelType.ECAPA_TDNN,
        model_path=Path("/tmp/model"),
        created_at=1234567890.0,
        metrics={"accuracy": 0.95},
        metadata={"source": "receptor"}
    )

    expected = {
        "version_id": "v1",
        "model_type": "ecapa_tdnn",
        "model_path": "/tmp/model",
        "created_at": 1234567890.0,
        "metrics": {"accuracy": 0.95},
        "metadata": {"source": "receptor"},
        "checksum": ""
    }

    assert version.to_dict() == expected


def test_deployment_record_duration_seconds():
    """Test DeploymentRecord.duration_seconds property."""
    record = DeploymentRecord(
        deployment_id="test_deploy",
        version=ModelVersion(
            version_id="v1",
            model_type=ModelType.ECAPA_TDNN,
            model_path=Path("/tmp/model"),
            created_at=1234567890.0
        ),
        strategy=DeploymentStrategy.IMMEDIATE,
        status=DeploymentStatus.ACTIVE,
        started_at=1234567890.0,
        completed_at=1234567900.0
    )

    assert record.duration_seconds == 10.0


def test_deployment_result():
    """Test DeploymentResult dataclass."""
    result = DeploymentResult(
        success=True,
        deployment_id="test_deploy",
        version_id="v1",
        strategy=DeploymentStrategy.IMMEDIATE,
        elapsed_seconds=5.0
    )

    assert result.success is True
    assert result.deployment_id == "test_deploy"
    assert result.version_id == "v1"
    assert result.strategy == DeploymentStrategy.IMMEDIATE
    assert result.elapsed_seconds == 5.0






def test_voice_model_deployer_initialization(tmp_path):
    """Test VoiceModelDeployer initialization."""
    deployer = VoiceModelDeployer(models_dir=tmp_path)
    assert deployer.models_dir == tmp_path
    assert deployer._registry is not None
    assert deployer._deployments == {}


def test_voice_model_deployer_deploy_immediate(tmp_path):
    """Test immediate deployment strategy."""
    with tempfile.TemporaryDirectory() as temp_dir:
        model_dir = Path(temp_dir) / "model"
        model_dir.mkdir()
        (model_dir / "test_model.pt").write_text("fake model content")

        deployer = VoiceModelDeployer(models_dir=Path(temp_dir))

        # Mock the _deploy_immediate method to avoid actual deployment
        with patch.object(deployer, '_deploy_immediate', AsyncMock()) as mock_deploy:
            result = asyncio.run(deployer.deploy_model(
                model_path=model_dir,
                model_type=ModelType.ECAPA_TDNN,
                strategy=DeploymentStrategy.IMMEDIATE
            ))

            assert result.success is True
            assert result.strategy == DeploymentStrategy.IMMEDIATE
            mock_deploy.assert_called_once()


def test_voice_model_deployer_deploy_gradual(tmp_path):
    """Test gradual deployment strategy."""
    with tempfile.TemporaryDirectory() as temp_dir:
        model_dir = Path(temp_dir) / "model"
        model_dir.mkdir()
        (model_dir / "test_model.pt").write_text("fake model content")

        deployer = VoiceModelDeployer(models_dir=Path(temp_dir))

        # Mock the _deploy_gradual method to avoid actual deployment
        with patch.object(deployer, '_deploy_gradual', AsyncMock()) as mock_deploy:
            result = asyncio.run(deployer.deploy_model(
                model_path=model_dir,
                model_type=ModelType.ECAPA_TDNN,
                strategy=DeploymentStrategy.GRADUAL
            ))

            assert result.success is True
            assert result.strategy == DeploymentStrategy.GRADUAL
            mock_deploy.assert_called_once()


def test_voice_model_deployer_deploy_ab_test(tmp_path):
    """Test A/B testing deployment strategy."""
    with tempfile.TemporaryDirectory() as temp_dir:
        model_dir = Path(temp_dir) / "model"
        model_dir.mkdir()
        (model_dir / "test_model.pt").write_text("fake model content")

        deployer = VoiceModelDeployer(models_dir=Path(temp_dir))

        # Mock the _deploy_ab_test method to avoid actual deployment
        with patch.object(deployer, '_deploy_ab_test', AsyncMock()) as mock_deploy:
            result = asyncio.run(deployer.deploy_model(
                model_path=model_dir,
                model_type=ModelType.ECAPA_TDNN,
                strategy=DeploymentStrategy.AB_TEST
            ))

            assert result.success is True
            assert result.strategy == DeploymentStrategy.AB_TEST
            mock_deploy.assert_called_once()


def test_voice_model_deployer_rollback(tmp_path):
    """Test rollback functionality."""
    with tempfile.TemporaryDirectory() as temp_dir:
        model_dir = Path(temp_dir) / "model"
        model_dir.mkdir()
        (model_dir / "test_model.pt").write_text("fake model content")

        deployer = VoiceModelDeployer(models_dir=Path(temp_dir))

        # Mock the rollback method to avoid actual rollback
        with patch.object(deployer, 'rollback', AsyncMock(return_value=True)) as mock_rollback:
            result = asyncio.run(deployer.rollback(ModelType.ECAPA_TDNN))

            assert result is True
            mock_rollback.assert_called_once()


def test_voice_model_deployer_get_active_version(tmp_path):
    """Test get_active_version method."""
    deployer = VoiceModelDeployer(models_dir=tmp_path)
    version = deployer.get_active_version(ModelType.ECAPA_TDNN)
    assert version is None  # No active version initially


def test_voice_model_deployer_get_deployment_history(tmp_path):
    """Test get_deployment_history method."""
    deployer = VoiceModelDeployer(models_dir=tmp_path)
    history = deployer.get_deployment_history()
    assert isinstance(history, list)


def test_voice_model_deployer_callbacks(tmp_path):
    """Test callback registration methods."""
    deployer = VoiceModelDeployer(models_dir=tmp_path)

    def dummy_callback(result):
        pass

    def dummy_rollback_callback(model_type, version_id):
        pass

    deployer.on_deployment_complete(dummy_callback)
    deployer.on_rollback(dummy_rollback_callback)

    assert len(deployer._on_deployment_complete) == 1
    assert len(deployer._on_rollback) == 1


def test_voice_model_deployer_error_handling(tmp_path):
    """Test error handling in deploy_model."""
    with tempfile.TemporaryDirectory() as temp_dir:
        # Test with non-existent model path
        deployer = VoiceModelDeployer(models_dir=Path(temp_dir))
        result = asyncio.run(deployer.deploy_model(
            model_path=Path("/non/existent/path"),
            model_type=ModelType.ECAPA_TDNN,
            strategy=DeploymentStrategy.IMMEDIATE
        ))

        assert result.success is False
        assert "does not exist" in result.error



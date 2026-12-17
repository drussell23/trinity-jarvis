import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from backend.neural_mesh.synthesis.gap_signal_bus import CapabilityGapEvent, GapSignalBus
from backend.core.ouroboros.governance.intake.sensors.capability_gap_sensor import (
    CapabilityGapSensor,
)


def _evt(task_type="vision_action", target_app="xcode"):
    return CapabilityGapEvent(
        goal="open prefs",
        task_type=task_type,
        target_app=target_app,
        source="primary_fallback",
    )


@pytest.mark.asyncio
async def test_sensor_submits_envelope_for_gap():
    bus = GapSignalBus(maxsize=10)
    mock_router = AsyncMock()
    mock_router.submit = AsyncMock()

    with patch(
        "backend.core.ouroboros.governance.intake.sensors.capability_gap_sensor.make_envelope"
    ) as mock_envelope:
        mock_envelope.return_value = MagicMock()
        sensor = CapabilityGapSensor(intake_router=mock_router, repo="jarvis", bus=bus)
        task = asyncio.create_task(
            asyncio.wait_for(sensor._poll_once(), timeout=0.5)
        )
        bus.emit(_evt())
        try:
            await task
        except asyncio.TimeoutError:
            pass

    mock_envelope.assert_called_once()
    call_kwargs = mock_envelope.call_args[1] if mock_envelope.call_args[1] else {}
    call_args = mock_envelope.call_args[0] if mock_envelope.call_args[0] else ()
    # source="capability_gap" must be in the call
    all_args = list(call_args) + list(call_kwargs.values())
    assert any("capability_gap" in str(a) for a in all_args) or \
           call_kwargs.get("source") == "capability_gap"


def test_sensor_location():
    """Sensor must be in the sensors/ subdirectory, not directly in intake/."""
    import importlib
    mod = importlib.import_module(
        "backend.core.ouroboros.governance.intake.sensors.capability_gap_sensor"
    )
    assert hasattr(mod, "CapabilityGapSensor")


def test_capability_gap_in_valid_sources():
    from backend.core.ouroboros.governance.intake.intent_envelope import _VALID_SOURCES
    assert "capability_gap" in _VALID_SOURCES


def test_capability_gap_sensor_is_built_by_the_intake_layer():
    """The intake layer builds the sensor on its own router (the mesh agent
    initializer's starter for it had no caller and went with the mesh)."""
    import ast
    import importlib.util
    src = importlib.util.find_spec(
        "backend.core.ouroboros.governance.intake.intake_layer_service"
    )
    tree = ast.parse(open(src.origin).read())
    built = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and getattr(node.func, "id", "") == "CapabilityGapSensor"]
    assert built and {kw.arg for kw in built[0].keywords} >= {"intake_router", "repo"}

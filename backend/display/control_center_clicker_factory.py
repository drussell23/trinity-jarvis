#!/usr/bin/env python3
"""
Control Center Clicker Factory
===============================

Provides the best available Control Center clicker based on what's initialized.

Priority order:
1. SAI-Enhanced Clicker (Situational Awareness)
2. Adaptive Clicker (Multi-method detection)
3. Basic Clicker (Fallback)

Usage:
    from display.control_center_clicker_factory import get_best_clicker

    # Get best available clicker
    clicker = get_best_clicker(vision_analyzer=analyzer)

    # Use it
    async with clicker as c:
        result = await c.click("control_center")

Author: JARVIS Contributors
Date: October 2025
Version: 1.0.0
"""

import logging
from typing import Optional, Any

logger = logging.getLogger(__name__)


def _clear_singletons() -> None:
    """Reset the clicker singletons so the next call builds fresh instances."""
    logger.info("[CLICKER-FACTORY] Force new instance requested, clearing singletons")
    try:
        import backend.display.adaptive_control_center_clicker as acc
        acc._adaptive_clicker = None
    except Exception:
        pass
    try:
        import backend.display.sai_enhanced_control_center_clicker as sai
        sai._sai_clicker = None
    except Exception:
        pass


def _sai_clicker(vision_analyzer, cache_ttl: int, enable_verification: bool):
    """SAI-enhanced clicker, or None when SAI or its clicker is unavailable."""
    try:
        from backend.display.sai_enhanced_control_center_clicker import get_sai_clicker
        from backend.vision.situational_awareness import get_sai_engine
    except ImportError as e:
        logger.debug(f"[CLICKER-FACTORY] SAI clicker not available: {e}")
        return None
    try:
        get_sai_engine()
        clicker = get_sai_clicker(
            vision_analyzer=vision_analyzer,
            cache_ttl=cache_ttl,
            enable_verification=enable_verification,
            enable_sai=True
        )
    except Exception:
        logger.info("[CLICKER-FACTORY] SAI not available, trying Adaptive...")
        return None
    logger.info("[CLICKER-FACTORY] ✅ Using SAI-Enhanced Clicker")
    return clicker


def _adaptive_clicker(vision_analyzer, cache_ttl: int, enable_verification: bool):
    """Adaptive clicker, or None when it cannot be loaded."""
    try:
        from backend.display.adaptive_control_center_clicker import AdaptiveControlCenterClicker
        clicker = AdaptiveControlCenterClicker(
            vision_analyzer=vision_analyzer,
            cache_ttl=cache_ttl,
            enable_verification=enable_verification
        )
    except ImportError as e:
        logger.error(f"[CLICKER-FACTORY] Adaptive clicker not available: {e}")
        return None
    except Exception as e:
        logger.error(f"[CLICKER-FACTORY] Error loading Adaptive clicker: {e}")
        return None
    logger.info("[CLICKER-FACTORY] ✅ Using Adaptive Clicker")
    return clicker


def _basic_clicker(vision_analyzer):
    """Basic clicker; raises RuntimeError when even that is unavailable."""
    try:
        from backend.display.control_center_clicker import ControlCenterClicker
        clicker = ControlCenterClicker(vision_analyzer=vision_analyzer)
    except Exception as e:
        logger.error(f"[CLICKER-FACTORY] ❌ No clicker available: {e}")
        raise RuntimeError("No Control Center clicker available")
    logger.warning("[CLICKER-FACTORY] ⚠️  Using Basic Clicker (fallback)")
    return clicker


def get_best_clicker(
    vision_analyzer=None,
    cache_ttl: int = 86400,
    enable_verification: bool = True,
    force_new: bool = False
):
    """
    Get the best available Control Center clicker

    Args:
        vision_analyzer: Claude Vision analyzer
        cache_ttl: Cache TTL in seconds
        enable_verification: Enable click verification
        force_new: Force creation of new instance (bypass singleton)

    Returns:
        Best available clicker instance
    """
    if force_new:
        _clear_singletons()
    clicker = _sai_clicker(vision_analyzer, cache_ttl, enable_verification)
    if clicker is None:
        clicker = _adaptive_clicker(vision_analyzer, cache_ttl, enable_verification)
    if clicker is None:
        clicker = _basic_clicker(vision_analyzer)
    return clicker


def get_clicker_info() -> dict:
    """
    Get information about available clickers

    Returns:
        Dict with clicker availability info
    """
    info = {
        'sai_available': False,
        'adaptive_available': False,
        'basic_available': False,
        'recommended': 'unknown'
    }

    # Check SAI
    try:
        from backend.vision.situational_awareness import get_sai_engine
        get_sai_engine()
        info['sai_available'] = True
    except Exception:
        pass

    # Check Adaptive
    try:
        from backend.display.adaptive_control_center_clicker import AdaptiveControlCenterClicker  # noqa: F401
        info['adaptive_available'] = True
    except Exception:
        pass

    # Check Basic
    try:
        from backend.display.control_center_clicker import ControlCenterClicker  # noqa: F401
        info['basic_available'] = True
    except Exception:
        pass

    for name in ('sai', 'adaptive', 'basic'):
        if info[f'{name}_available']:
            info['recommended'] = name
            break
    return info


# ============================================================================
# Convenience Functions
# ============================================================================

async def click_control_center(vision_analyzer=None, **kwargs):
    """
    Convenience function to click Control Center using best available method

    Args:
        vision_analyzer: Vision analyzer
        **kwargs: Additional arguments

    Returns:
        Click result
    """
    clicker = get_best_clicker(vision_analyzer=vision_analyzer)

    async with clicker as c:
        result = await c.click("control_center", **kwargs)
        return result


async def connect_to_device(device_name: str, vision_analyzer=None, **kwargs):
    """
    Convenience function to connect to AirPlay device

    Args:
        device_name: Device name
        vision_analyzer: Vision analyzer
        **kwargs: Additional arguments

    Returns:
        Connection result
    """
    clicker = get_best_clicker(vision_analyzer=vision_analyzer)

    async with clicker as c:
        if hasattr(c, 'connect_to_device'):
            result = await c.connect_to_device(device_name, **kwargs)
        else:
            # Fallback for basic clicker
            logger.warning("[FACTORY] Clicker doesn't support connect_to_device, using basic flow")
            result = await c.click("control_center")

        return result


# ============================================================================
# Example Usage
# ============================================================================

async def main():
    """Demo clicker factory"""
    logging.basicConfig(level=logging.INFO)

    print("\n" + "=" * 80)
    print("Control Center Clicker Factory - Demo")
    print("=" * 80)

    # Get clicker info
    print("\n📊 Available Clickers:")
    info = get_clicker_info()
    print(f"   SAI: {'✅' if info['sai_available'] else '❌'}")
    print(f"   Adaptive: {'✅' if info['adaptive_available'] else '❌'}")
    print(f"   Basic: {'✅' if info['basic_available'] else '❌'}")
    print(f"\n   Recommended: {info['recommended'].upper()}")

    # Get best clicker
    print("\n🎯 Getting best clicker...")
    try:
        clicker = get_best_clicker()
        print(f"   Got: {clicker.__class__.__name__}")

        # Use it
        print("\n🖱️  Clicking Control Center...")
        result = await click_control_center()
        print(f"   Success: {result.success if hasattr(result, 'success') else result.get('success')}")

    except Exception as e:
        print(f"   ❌ Error: {e}")

    print("\n" + "=" * 80)
    print("✅ Demo complete!")
    print("=" * 80)


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())

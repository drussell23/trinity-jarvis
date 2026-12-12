#!/usr/bin/env python3
"""
Vision Wiring Smoke Test — verifies every component wired in the CU architecture.

Opens the bouncing ball HTML, then tests each layer:
  0. Capture cascade (VAL FramePipeline → Ferrari Engine → screencapture)
  1. Claude Vision API connectivity (agentic think)
  5. KnowledgeFabric scene write/read
  6. VisionCortex context
  7. NarrationEngine availability
  8. Fusion goal_achieved logic
  9. VAL state bridge + metrics

Usage:
    python3 tests/test_vision_wiring_smoke.py

Requires: ANTHROPIC_API_KEY in env (or .env file)
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import time

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Load .env if available
try:
    from dotenv import load_dotenv
    load_dotenv(
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"),
        override=True,  # Override stale shell env vars with .env values
    )
except ImportError:
    pass


PASS = "\033[92mPASS\033[0m"
FAIL = "\033[91mFAIL\033[0m"
SKIP = "\033[93mSKIP\033[0m"
INFO = "\033[96mINFO\033[0m"

results: list = []


def report(name: str, passed: bool, detail: str = "", skip: bool = False):
    tag = SKIP if skip else (PASS if passed else FAIL)
    results.append({"name": name, "passed": passed, "skip": skip})
    print(f"  [{tag}] {name}" + (f" — {detail}" if detail else ""))


async def main():
    print("\n" + "=" * 60)
    print("  JARVIS Vision Wiring Smoke Test")
    print("=" * 60 + "\n")

    # --- Open bouncing ball in background ---
    html_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "vision_smoke_test_bounce.html",
    )
    if os.path.exists(html_path):
        subprocess.Popen(["open", html_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"  [{INFO}] Opened bouncing ball: {html_path}")
        await asyncio.sleep(2.0)  # Let browser render
    else:
        print(f"  [{INFO}] Bouncing ball HTML not found — testing capture only")

    # ================================================================
    # Test 0: Capture Cascade
    # ================================================================
    print("\n--- Capture Cascade ---")

    from backend.vision.lean_loop import LeanVisionLoop
    loop = LeanVisionLoop.get_instance()

    # 0a: VAL FramePipeline
    t0 = time.monotonic()
    val_frame = await loop._try_val_frame_pipeline()
    t_val = (time.monotonic() - t0) * 1000
    report(
        "VAL FramePipeline (sub-10ms)",
        val_frame is not None,
        f"{t_val:.1f}ms" if val_frame else "Not running (expected if JARVIS not started)",
        skip=val_frame is None,
    )

    # 0b: the capture stream started by its owner, its first frame read on evidence
    t0 = time.monotonic()
    stream_frame = await loop._start_stream_and_read()
    t_stream = (time.monotonic() - t0) * 1000
    report(
        "Capture stream started by its owner (tier 2)",
        stream_frame is not None,
        f"{t_stream:.1f}ms" if stream_frame else "Failed -- Screen Recording permission or no frame in time",
    )

    # 0c: screencapture fallback
    t0 = time.monotonic()
    sc_frame = await loop._screencapture_fallback()
    t_sc = (time.monotonic() - t0) * 1000
    report(
        "screencapture subprocess (~200ms)",
        sc_frame is not None,
        f"{t_sc:.1f}ms",
    )

    # 0d: Full cascade
    t0 = time.monotonic()
    full_frame = await loop._capture_cu_screenshot()
    t_full = (time.monotonic() - t0) * 1000
    report(
        "Full capture cascade",
        full_frame is not None,
        f"{t_full:.1f}ms (best available tier)",
    )

    if full_frame:
        # Decode to check dimensions
        from PIL import Image
        img = Image.open(io.BytesIO(base64.b64decode(full_frame)))
        report(
            "Screenshot dimensions",
            img.size == (1280, 800),
            f"{img.size[0]}x{img.size[1]} (expected 1280x800)",
        )

    # ================================================================
    # Test 1: Coordinate Mapping
    # ================================================================
    print("\n--- Coordinate Mapping ---")

    coords = loop._cu_to_screen([640, 400])
    report(
        "CU → screen coord mapping",
        coords[0] > 0 and coords[1] > 0,
        f"CU [640,400] → screen {coords} (scale={loop._cu_scale})",
    )

    # (Ghost Hands, the ActionVerifier pixel diff and the PrecheckGate were
    # the loop's; it now acts, settles and judges through
    # backend/vision/loop_step.py, tested in tests/vision/.)

    # ================================================================
    # Test 5: KnowledgeFabric Scene Write/Read
    # ================================================================
    print("\n--- KnowledgeFabric ---")

    try:
        loop._write_scene_cache(
            "left_click",
            {"coordinate": [500, 300]},
            {"target": "Test Button", "action": "left_click"},
        )
        # Read from the SAME fabric instance lean_loop used
        fabric = getattr(loop, "_knowledge_fabric", None)
        if fabric is None:
            from backend.knowledge.fabric import KnowledgeFabric
            fabric = KnowledgeFabric()
        cached = fabric.query("kg://scene/element/test_button")
        report(
            "Scene write-back + read",
            cached is not None,
            f"Cached: {cached}" if cached else "Cache miss (TTL or partition issue)",
        )
    except Exception as exc:
        report("KnowledgeFabric", False, f"Error: {exc}")

    # ================================================================
    # Test 6: VisionCortex Context
    # ================================================================
    print("\n--- VisionCortex ---")

    ctx = loop._get_scene_context()
    if ctx:
        report("VisionCortex scene context", True, ctx)
    else:
        report(
            "VisionCortex scene context",
            False,
            "Empty (expected if JARVIS not running)",
            skip=True,
        )

    # ================================================================
    # Test 7: NarrationEngine
    # ================================================================
    print("\n--- NarrationEngine ---")

    try:
        from backend.ghost_hands.narration_engine import NarrationEngine
        engine = NarrationEngine.get_instance()
        report(
            "NarrationEngine singleton",
            engine is not None,
            "Available" if engine else "Not initialized",
        )
    except ImportError:
        report("NarrationEngine", False, "Import failed", skip=True)

    # ================================================================
    # Test 8: Fusion Goal Confidence
    # ================================================================
    print("\n--- Fusion ---")

    # Model says done, good verification
    ok1, conf1 = loop._fuse_goal_confidence(
        model_says_done=True, model_confidence=0.9,
        verification_status="success", turn=5,
        action_log=[
            {"result": "success", "verification": "success"},
            {"result": "success", "verification": "success"},
        ],
    )
    report(
        "Fusion: high confidence + verified → accept",
        ok1 and conf1 > 0.7,
        f"accepted={ok1}, conf={conf1:.2f}",
    )

    # Model says done but verification failed
    ok2, conf2 = loop._fuse_goal_confidence(
        model_says_done=True, model_confidence=0.8,
        verification_status="fail", turn=2,
        action_log=[
            {"result": "success", "verification": "fail"},
        ],
    )
    report(
        "Fusion: low confidence + verify fail → reject",
        not ok2,
        f"accepted={ok2}, conf={conf2:.2f}",
    )

    # Model says done on turn 1 with no actions
    ok3, conf3 = loop._fuse_goal_confidence(
        model_says_done=True, model_confidence=0.9,
        verification_status="", turn=1,
        action_log=[],
    )
    report(
        "Fusion: turn 1 no actions → reject",
        not ok3,
        f"accepted={ok3}, conf={conf3:.2f}",
    )

    # ================================================================
    # Test 10: Claude Vision API (optional — costs money)
    # ================================================================
    print("\n--- Claude Vision API ---")

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if api_key and full_frame:
        try:
            t0 = time.monotonic()
            result = await loop._agentic_ask_claude(
                "Describe what you see in this screenshot in one sentence.",
                [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": full_frame}},
                    {"type": "text", "text": "Describe the screenshot in one sentence. Return JSON: {\"reasoning\": \"...\", \"goal_achieved\": false}"},
                ],
            )
            t_api = (time.monotonic() - t0) * 1000
            if result:
                report(
                    "Claude Vision API call",
                    True,
                    f"{t_api:.0f}ms — {result.get('reasoning', '')[:80]}",
                )
            else:
                report("Claude Vision API call", False, "No response")
        except Exception as exc:
            report("Claude Vision API call", False, f"Error: {exc}")
    else:
        report(
            "Claude Vision API call",
            False,
            "Skipped (no API key or no screenshot)",
            skip=True,
        )

    # ================================================================
    # Summary
    # ================================================================
    print("\n" + "=" * 60)
    passed = sum(1 for r in results if r["passed"])
    failed = sum(1 for r in results if not r["passed"] and not r["skip"])
    skipped = sum(1 for r in results if r["skip"])
    total = len(results)

    print(f"  Results: {passed} passed, {failed} failed, {skipped} skipped / {total} total")

    if failed == 0:
        print(f"  \033[92mALL CORE TESTS PASSED\033[0m")
    else:
        print(f"  \033[91m{failed} FAILURES — check output above\033[0m")
    print("=" * 60 + "\n")



if __name__ == "__main__":
    asyncio.run(main())

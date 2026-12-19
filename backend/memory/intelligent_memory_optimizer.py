"""
Intelligent Memory Optimizer for JARVIS

This module provides advanced memory optimization capabilities for JARVIS, automatically
freeing memory to enable resource-intensive features like LangChain mode, from
JARVIS's own memory and the OS's caches only:
- Python garbage collection and cache clearing
- System cache purging
- Inactive memory purging

It once also terminated "helper" processes, closed high-memory applications,
SIGSTOPped background apps and closed browser tabs: other apps are the
operator's, and are never killed, closed or suspended to make room
(tests/core/test_no_external_kills.py).

Example:
    >>> optimizer = IntelligentMemoryOptimizer()
    >>> success, report = await optimizer.optimize_for_langchain()
    >>> print(f"Optimization {'succeeded' if success else 'failed'}")
"""

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    try:
        from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
    except ModuleNotFoundError:  # run as a file: the checkout this file is in
        import sys as _sys
        from pathlib import Path as _Path

        _sys.path.insert(0, str(next(p for p in _Path(__file__).resolve().parents
                                     if (p / "backend" / "core" / "state_dirs.py").is_file())))
        from backend.core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import sys
import psutil
import asyncio
import logging
import subprocess
import gc
import ctypes
from typing import List, Dict, Tuple, Optional, Any, TYPE_CHECKING
from datetime import datetime
import json
from pathlib import Path

from backend.core.memory_types import PressureTier

# Import optimization config
try:
    from .optimization_config import optimization_config, AppProfile
except ImportError:
    from optimization_config import optimization_config, AppProfile

if TYPE_CHECKING:
    from backend.core.memory_budget_broker import MemoryBudgetBroker

logger = logging.getLogger(__name__)

class IntelligentMemoryOptimizer:
    """Advanced memory optimization system for JARVIS.
    
    This class provides intelligent memory management capabilities, automatically
    freeing memory through various strategies to enable resource-intensive features
    like LangChain mode. It uses a multi-layered approach combining garbage collection,
    process management, cache clearing, and application optimization.
    
    Attributes:
        is_macos: Whether running on macOS
        target_memory_percent: Target memory usage percentage for optimization
        optimization_history: History of optimization attempts
    """

    def __init__(self):
        """Initialize the memory optimizer with platform detection and default settings."""
        self.is_macos = sys.platform == "darwin"
        self.target_memory_percent = 45  # Target for LangChain mode
        self.optimization_history = []

        # MCP broker integration -- when registered, decision-making
        # psutil calls are replaced with broker snapshots for consistency.
        self._mcp_active: bool = False
        self._broker: Optional["MemoryBudgetBroker"] = None

    # -----------------------------------------------------------------
    # MCP broker integration
    # -----------------------------------------------------------------

    def register_with_broker(self, broker: "MemoryBudgetBroker") -> None:
        """Register with the MCP memory budget broker.

        Once registered, decision-making memory reads (optimization loop
        checks, target comparisons, status reporting) use the broker's
        cached snapshot instead of raw ``psutil``.  Effectiveness
        measurements (before/after deltas around cache clears, purges)
        intentionally remain on raw ``psutil`` for accurate hardware
        readings.

        Args:
            broker: The ``MemoryBudgetBroker`` singleton.
        """
        self._broker = broker
        self._mcp_active = True
        logger.info(
            "[IntelligentMemoryOptimizer] Registered with MCP broker "
            "(mcp_active=True)"
        )

    def _get_memory_percent_from_broker(self) -> Optional[float]:
        """Return memory usage percent from broker snapshot, or None.

        Returns ``None`` when MCP is not active or no snapshot is
        available yet, signalling the caller to fall back to psutil.
        """
        if not self._mcp_active or self._broker is None:
            return None
        snap = self._broker.latest_snapshot
        if snap is None:
            return None
        try:
            used = snap.physical_total - snap.physical_free
            return (used / snap.physical_total) * 100.0
        except (AttributeError, ZeroDivisionError):
            return None

    def _get_memory_snapshot_from_broker(self) -> Optional[Any]:
        """Return a dict-like memory snapshot from the broker.

        Returns a dict with ``percent``, ``used``, ``total`` keys
        matching the fields callers expect from ``psutil.virtual_memory()``.
        Returns ``None`` when the broker path is unavailable.
        """
        if not self._mcp_active or self._broker is None:
            return None
        snap = self._broker.latest_snapshot
        if snap is None:
            return None
        try:
            used = snap.physical_total - snap.physical_free
            pct = (used / snap.physical_total) * 100.0
            return {
                "percent": pct,
                "used": used,
                "total": snap.physical_total,
            }
        except (AttributeError, ZeroDivisionError):
            return None

    async def optimize_for_langchain(
        self, aggressive: bool = False
    ) -> Tuple[bool, Dict[str, Any]]:
        """Attempt to free memory to enable LangChain mode.

        Executes a series of optimization strategies to reduce memory usage below
        the target threshold. Strategies are applied in order of effectiveness
        and safety, from garbage collection to application termination.

        Args:
            aggressive: If True, will close high-memory apps like IDEs without prompting

        Returns:
            Tuple containing:
                - success: Whether target memory usage was achieved
                - report: Detailed optimization report with metrics and actions taken

        Example:
            >>> optimizer = IntelligentMemoryOptimizer()
            >>> success, report = await optimizer.optimize_for_langchain(aggressive=True)
            >>> print(f"Freed {report['memory_freed_mb']} MB")
        """
        logger.info(
            f"Starting {'aggressive' if aggressive else 'intelligent'} memory optimization for LangChain"
        )

        # Site 1: initial memory snapshot -- use broker when active
        broker_pct = self._get_memory_percent_from_broker()
        if broker_pct is not None:
            initial_percent = broker_pct
        else:
            initial_percent = psutil.virtual_memory().percent

        report = {
            "initial_percent": initial_percent,
            "target_percent": self.target_memory_percent,
            "actions_taken": [],
            "memory_freed_mb": 0,
            "final_percent": 0,
            "success": False,
            "aggressive_mode": aggressive,
        }

        # If already below target, we're good
        if initial_percent <= self.target_memory_percent:
            report["success"] = True
            report["final_percent"] = initial_percent
            return True, report

        # Calculate how much memory we need to free
        memory_to_free_mb = self._calculate_memory_to_free()
        logger.info(f"Need to free {memory_to_free_mb:.0f} MB to reach target")

        # Try optimization strategies in order.
        # JARVIS's own memory and the OS's caches only: another app is never
        # killed, closed, suspended or has its tabs closed to make room
        # (tests/core/test_no_external_kills.py).
        strategies = [
            ("garbage_collection", self._optimize_python_memory),
            ("clear_caches", self._clear_system_caches),
            ("purge_memory", self._purge_inactive_memory),
        ]

        for strategy_name, strategy_func in strategies:
            # Site 2: loop check -- use broker when active
            loop_pct = self._get_memory_percent_from_broker()
            if loop_pct is None:
                loop_pct = psutil.virtual_memory().percent
            if loop_pct <= self.target_memory_percent:
                break

            try:
                freed_mb = await strategy_func()
                if freed_mb > 0:
                    report["actions_taken"].append(
                        {
                            "strategy": strategy_name,
                            "freed_mb": freed_mb,
                            "timestamp": datetime.now().isoformat(),
                        }
                    )
                    report["memory_freed_mb"] += freed_mb
                    logger.info(f"{strategy_name} freed {freed_mb:.0f} MB")
            except Exception as e:
                logger.warning(f"Strategy {strategy_name} failed: {e}")

        # Site 3: final memory check -- use broker when active
        final_pct = self._get_memory_percent_from_broker()
        if final_pct is None:
            final_pct = psutil.virtual_memory().percent
        report["final_percent"] = final_pct
        report["success"] = final_pct <= self.target_memory_percent

        # Save optimization history
        self._save_optimization_report(report)

        return report["success"], report

    def _calculate_memory_to_free(self) -> float:
        """Calculate how much memory needs to be freed to reach target.

        Returns:
            Amount of memory in MB that needs to be freed
        """
        # Site 4: use broker snapshot when active
        broker_snap = self._get_memory_snapshot_from_broker()
        if broker_snap is not None:
            current_used_mb = broker_snap["used"] / (1024 * 1024)
            target_used_mb = (broker_snap["total"] * self.target_memory_percent / 100) / (1024 * 1024)
        else:
            mem = psutil.virtual_memory()
            current_used_mb = mem.used / (1024 * 1024)
            target_used_mb = (mem.total * self.target_memory_percent / 100) / (1024 * 1024)
        return max(0, current_used_mb - target_used_mb)

    async def _optimize_python_memory(self) -> float:
        """Optimize Python's memory usage through garbage collection and cache clearing.
        
        Performs comprehensive Python memory optimization including:
        - Full garbage collection cycles
        - Function cache clearing
        - Regular expression cache purging
        
        Returns:
            Amount of memory freed in MB
        """
        before_mb = psutil.Process().memory_info().rss / (1024 * 1024)

        # Force garbage collection
        gc.collect(2)  # Full collection

        # Clear all caches we can find
        import functools
        import re

        # Clear functools caches safely
        try:
            # Get all objects in memory
            for obj in gc.get_objects():
                if hasattr(obj, 'cache_clear') and callable(obj.cache_clear):
                    try:
                        obj.cache_clear()
                    except Exception:
                        pass
        except Exception:
            pass

        # Clear re caches
        re.purge()

        after_mb = psutil.Process().memory_info().rss / (1024 * 1024)
        return max(0, before_mb - after_mb)

    async def _clear_system_caches(self) -> float:
        """Clear system caches (macOS specific).
        
        Clears various system caches including DNS cache, memory pressure,
        and compiler caches to free up memory.
        
        Returns:
            Amount of memory freed in MB
        """
        if not self.is_macos:
            return 0

        before = psutil.virtual_memory().available / (1024 * 1024)

        try:
            # Clear DNS cache (non-sudo version)
            subprocess.run(
                ["dscacheutil", "-flushcache"],
                capture_output=True,
                timeout=5,
                stderr=subprocess.DEVNULL,
            )

            # Try memory pressure without sudo first
            result = subprocess.run(
                ["memory_pressure", "-l", "warn"], capture_output=True, timeout=5
            )
            if result.returncode == 0:
                await asyncio.sleep(1)

            # Clear Swift/Python caches
            subprocess.run(
                [
                    "swift-frontend",
                    "-typecheck",
                    "-Xfrontend",
                    "-debug-time-compilation",
                ],
                capture_output=True,
                timeout=2,
                stderr=subprocess.DEVNULL,
            )

            # Force macOS to compress memory
            vm_stat = subprocess.run(["vm_stat"], capture_output=True, text=True)
            if vm_stat.returncode == 0:
                # Parse and trigger compression
                subprocess.run(
                    ["sysctl", "vm.compressor_mode=4"],
                    capture_output=True,
                    stderr=subprocess.DEVNULL,
                )

        except Exception as e:
            logger.debug(f"Cache clearing error: {e}")

        after = psutil.virtual_memory().available / (1024 * 1024)
        return max(0, after - before)

    async def _purge_inactive_memory(self) -> float:
        """Purge inactive memory pages from system memory.
        
        Uses various system-level techniques to force the OS to free
        inactive memory pages and compress memory where possible.
        
        Returns:
            Amount of memory freed in MB
        """
        if not self.is_macos:
            return 0

        before = psutil.virtual_memory().available / (1024 * 1024)

        try:
            # Try alternative memory pressure techniques
            # 1. Force garbage collection in all Python processes
            gc.collect(2)

            # 2. Use memory_pressure tool
            subprocess.run(
                ["memory_pressure", "-l", "critical", "-s", "1"],
                capture_output=True,
                timeout=5,
                stderr=subprocess.DEVNULL,
            )

            # 3. Clear file caches
            subprocess.run(["sync"], capture_output=True, timeout=2)

            # 4. Drop clean caches (doesn't require sudo)
            with open("/proc/sys/vm/drop_caches", "w", errors="ignore") as f:
                f.write("1")

        except Exception:
            pass

        await asyncio.sleep(2)  # Wait for operations to complete
        after = psutil.virtual_memory().available / (1024 * 1024)
        return max(0, after - before)

    def _save_optimization_report(self, report: Dict):
        """Save optimization report for analysis and debugging.
        
        Args:
            report: Optimization report dictionary to save
        """
        reports_dir = _state_dirs().data_dir / "memory_reports"
        reports_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_file = reports_dir / f"optimization_{timestamp}.json"

        with open(report_file, "w") as f:
            json.dump(report, f, indent=2)

    async def get_optimization_suggestions(self) -> List[str]:
        """Get suggestions for manual memory optimization.
        
        Analyzes current system state to provide actionable suggestions
        for manual memory optimization, prioritizing high-impact actions.
        
        Returns:
            List of optimization suggestions as human-readable strings
            
        Example:
            >>> optimizer = IntelligentMemoryOptimizer()
            >>> suggestions = await optimizer.get_optimization_suggestions()
            >>> for suggestion in suggestions:
            ...     print(f"- {suggestion}")
        """
        suggestions = []

        # Analyze current memory usage
        for proc in psutil.process_iter(["name", "memory_percent"]):
            try:
                if proc.info["memory_percent"] > 5:
                    suggestions.append(
                        f"Close {proc.info['name']} (using {proc.info['memory_percent']:.1f}% memory)"
                    )
            except Exception:
                continue

        # Check browser tabs
        if self.is_macos:
            try:
                # Check Chrome tabs
                script = """
                tell application "Google Chrome"
                    return count of tabs of window 1
                end tell
                """
                result = subprocess.run(
                    ["osascript", "-e", script], capture_output=True, text=True
                )
                tab_count = int(result.stdout.strip())
                if tab_count > 5:
                    suggestions.append(
                        f"Close some Chrome tabs (currently {tab_count} open)"
                    )
            except Exception:
                pass

        # Check for high-memory apps
        for proc in psutil.process_iter(["name", "memory_percent"]):
            try:
                if proc.info["memory_percent"] > 5:
                    name = proc.info["name"]
                    if any(
                        ide in name.lower() for ide in ["cursor", "code", "intellij"]
                    ):
                        suggestions.insert(
                            0,
                            f"Close {name} IDE (using {proc.info['memory_percent']:.1f}% memory)",
                        )
                    elif any(
                        app in name.lower() for app in ["whatsapp", "slack", "discord"]
                    ):
                        suggestions.append(
                            f"Close {name} (using {proc.info['memory_percent']:.1f}% memory)"
                        )
            except Exception:
                continue

        return suggestions[:5]  # Return top 5 suggestions

# Integration with JARVIS
class MemoryOptimizationAPI:
    """API endpoints for memory optimization integration with JARVIS.
    
    Provides a high-level interface for memory optimization operations,
    designed to be used by JARVIS's main system for enabling resource-intensive
    features like LangChain mode.
    
    Attributes:
        optimizer: IntelligentMemoryOptimizer instance for performing optimizations
    """

    def __init__(self):
        """Initialize the API with a memory optimizer instance."""
        self.optimizer = IntelligentMemoryOptimizer()

    async def optimize_for_mode(self, target_mode: str = "langchain") -> Dict:
        """Optimize memory for a specific operational mode.
        
        Args:
            target_mode: The mode to optimize for (currently supports "langchain")
            
        Returns:
            Dictionary containing optimization results:
                - success: Whether optimization succeeded
                - report: Detailed optimization report
                - message: Human-readable status message
                - error: Error message if mode is unsupported
                
        Example:
            >>> api = MemoryOptimizationAPI()
            >>> result = await api.optimize_for_mode("langchain")
            >>> if result["success"]:
            ...     print("LangChain mode enabled!")
        """
        if target_mode == "langchain":
            success, report = await self.optimizer.optimize_for_langchain()
            return {
                "success": success,
                "report": report,
                "message": (
                    "Memory optimization completed"
                    if success
                    else "Could not free enough memory"
                ),
            }
        else:
            return {"error": "Unsupported mode"}

    async def get_suggestions(self) -> Dict:
        """Get memory optimization suggestions for manual intervention.
        
        Returns:
            Dictionary containing:
                - suggestions: List of optimization suggestions
                - current_memory_percent: Current system memory usage percentage
                
        Example:
            >>> api = MemoryOptimizationAPI()
            >>> result = await api.get_suggestions()
            >>> print(f"Memory usage: {result['current_memory_percent']}%")
            >>> for suggestion in result['suggestions']:
            ...     print(f"- {suggestion}")
        """
        suggestions = await self.optimizer.get_optimization_suggestions()
        # Site 8: status reporting -- use broker when active
        broker_pct = self.optimizer._get_memory_percent_from_broker()
        if broker_pct is not None:
            current_pct = broker_pct
        else:
            current_pct = psutil.virtual_memory().percent
        return {
            "suggestions": suggestions,
            "current_memory_percent": current_pct,
        }

if __name__ == "__main__":
    # Test the optimizer
    async def test():
        """Test function to demonstrate optimizer capabilities."""
        optimizer = IntelligentMemoryOptimizer()
        print("Testing Memory Optimizer...")

        # Get current status
        mem = psutil.virtual_memory()
        print(f"Current memory: {mem.percent}%")

        # Get suggestions
        suggestions = await optimizer.get_optimization_suggestions()
        print("\nSuggestions:")
        for s in suggestions:
            print(f"- {s}")

        # Try optimization
        print("\nAttempting optimization...")
        success, report = await optimizer.optimize_for_langchain()

        print(f"\nSuccess: {success}")
        print(f"Final memory: {report['final_percent']}%")
        print(f"Memory freed: {report['memory_freed_mb']:.0f} MB")
        print("\nActions taken:")
        for action in report["actions_taken"]:
            print(f"- {action['strategy']}: {action['freed_mb']:.0f} MB")

    asyncio.run(test())
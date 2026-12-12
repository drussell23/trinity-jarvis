# [Ouroboros] Modified by Ouroboros (op=op-01a1355a-) at 2026-10-13 13:11 UTC
# Reason: [auto] uncovered_module: test_delegation.py  `backend/neural_mesh/crew/delegation.py` has no corresponding test module. 

import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch
sys.path.insert(0, str(Path(__file__).parent.parent))
from backend.neural_mesh.crew.delegation import (
    DelegationScore,
    DelegationDecision,
    BaseDelegationStrategy,
    CapabilityMatchStrategy,
    LoadBalanceStrategy,
    PriorityBasedStrategy,
    ExpertiseScoreStrategy,
    AvailabilityStrategy,
    HybridStrategy,
    RoundRobinStrategy,
    TaskDelegationManager,
    TaskRouter,
)
async def run_all_tests():
    """Run all tests"""
    print("\n" + "="*80)
    print(" Delegation - Comprehensive Test Suite")
    print("="*80)

    tests = [
        ("Import Smoke Test", test_import_smoke),
        ("Delegation Score Comparison", test_delegation_score_comparison),
        ("Base Strategy Select Agent", test_base_strategy_select_agent),
        ("Capability Match Strategy", test_capability_match_strategy),
        ("Load Balance Strategy", test_load_balance_strategy),
        ("Priority Based Strategy", test_priority_based_strategy),
        ("Expertise Score Strategy", test_expertise_score_strategy),
        ("Availability Strategy", test_availability_strategy),
        ("Hybrid Strategy", test_hybrid_strategy),
        ("Round Robin Strategy", test_round_robin_strategy),
        ("Task Delegation Manager Initialization", test_task_delegation_manager_initialization),
        ("Task Router Initialization", test_task_router_initialization),
    ]

    results = []
    for name, test_func in tests:
        try:
            result = await test_func()
            results.append((name, result))
        except Exception as e:
            print(f"\n❌ Test '{name}' FAILED with exception: {e}")
            import traceback
            traceback.print_exc()
            results.append((name, False))

    # Summary
    print("\n" + "="*80)
    print(" TEST SUMMARY")
    print("="*80 + "\n")

    passed = sum(1 for _, result in results if result)
    total = len(results)

    for name, result in results:
        status = "✅ PASSED" if result else "❌ FAILED"
        print(f"{status}: {name}")

    print(f"\nTotal: {passed}/{total} tests passed")

    if passed == total:
        print("\n🎉 ALL TESTS PASSED!\n")
    else:
        print(f"\n⚠️  {total - passed} test(s) failed\n")

    return passed == total

if __name__ == "__main__":
    success = asyncio.run(run_all_tests())
    sys.exit(0 if success else 1)


async def test_import_smoke():
    """Test that the delegation module can be imported without errors."""
    print("Testing import smoke...")
    try:
        # This should not raise any import errors
        assert DelegationScore is not None
        assert DelegationDecision is not None
        assert BaseDelegationStrategy is not None
        assert CapabilityMatchStrategy is not None
        assert LoadBalanceStrategy is not None
        assert PriorityBasedStrategy is not None
        assert ExpertiseScoreStrategy is not None
        assert AvailabilityStrategy is not None
        assert HybridStrategy is not None
        assert RoundRobinStrategy is not None
        assert TaskDelegationManager is not None
        assert TaskRouter is not None
        print("✅ Import smoke test passed")
        return True
    except Exception as e:
        print(f"❌ Import smoke test failed: {e}")
        return False


async def test_delegation_score_comparison():
    """Test DelegationScore comparison logic."""
    print("Testing delegation score comparison...")
    try:
        score1 = DelegationScore(
            agent_id="agent1",
            agent_name="Agent 1",
            overall_score=0.8,
            capability_score=0.9,
            availability_score=0.7,
            workload_score=0.8,
            performance_score=0.9,
            priority_score=0.8,
        )
        score2 = DelegationScore(
            agent_id="agent2",
            agent_name="Agent 2",
            overall_score=0.6,
            capability_score=0.7,
            availability_score=0.8,
            workload_score=0.7,
            performance_score=0.8,
            priority_score=0.7,
        )
        
        # Test __lt__ method (should be reversed for min-heap)
        assert score1 < score2, "Score1 should be less than score2 (higher score = better)"
        print("✅ Delegation score comparison test passed")
        return True
    except Exception as e:
        print(f"❌ Delegation score comparison test failed: {e}")
        return False


async def test_base_strategy_select_agent():
    """Test BaseDelegationStrategy select_agent method."""
    print("Testing base strategy select agent...")
    try:
        # Create mock crew and agents
        mock_crew = MagicMock()
        mock_agent1 = MagicMock(id="agent1", name="Agent 1", is_available=True, workload=0.2)
        mock_agent2 = MagicMock(id="agent2", name="Agent 2", is_available=False, workload=0.5)
        
        mock_crew.agents = {
            "agent1": mock_agent1,
            "agent2": mock_agent2,
        }
        
        # Create a simple strategy
        class TestStrategy(BaseDelegationStrategy):
            def calculate_score(self, agent, task):
                return DelegationScore(
                    agent_id=agent.id,
                    agent_name=agent.name,
                    overall_score=1.0 if agent.is_available else 0.0,
                    capability_score=1.0,
                    availability_score=1.0 if agent.is_available else 0.0,
                    workload_score=1.0 - agent.workload,
                    performance_score=1.0,
                    priority_score=1.0,
                )
        
        strategy = TestStrategy(mock_crew)
        mock_task = MagicMock(id="task1", required_capabilities=["test"])
        
        # Test with no eligible agents
        result = await strategy.select_agent(mock_task, exclude_agents={"agent1", "agent2"})
        assert result.selected_agent_id is None
        assert "No eligible agents available" in result.reason
        
        print("✅ Base strategy select agent test passed")
        return True
    except Exception as e:
        print(f"❌ Base strategy select agent test failed: {e}")
        return False


async def test_capability_match_strategy():
    """Test CapabilityMatchStrategy functionality."""
    print("Testing capability match strategy...")
    try:
        # Create mock crew and agents
        mock_crew = MagicMock()
        mock_agent = MagicMock(
            id="agent1",
            name="Agent 1",
            is_available=True,
            workload=0.2,
            success_rate=0.9,
            capabilities=MagicMock(match_requirements=lambda x: 0.8)
        )
        mock_crew.agents = {"agent1": mock_agent}
        
        strategy = CapabilityMatchStrategy(mock_crew)
        mock_task = MagicMock(id="task1", required_capabilities=["test"])
        
        # Test calculate_score
        score = strategy.calculate_score(mock_agent, mock_task)
        assert score.agent_id == "agent1"
        assert score.overall_score == 0.8
        assert score.capability_score == 0.8
        assert score.availability_score == 1.0
        
        print("✅ Capability match strategy test passed")
        return True
    except Exception as e:
        print(f"❌ Capability match strategy test failed: {e}")
        return False


async def test_load_balance_strategy():
    """Test LoadBalanceStrategy functionality."""
    print("Testing load balance strategy...")
    try:
        # Create mock crew and agents
        mock_crew = MagicMock()
        mock_agent = MagicMock(
            id="agent1",
            name="Agent 1",
            is_available=True,
            workload=0.2,
            success_rate=0.9,
            capabilities=MagicMock(match_requirements=lambda x: 0.8)
        )
        mock_crew.agents = {"agent1": mock_agent}
        
        strategy = LoadBalanceStrategy(mock_crew)
        mock_task = MagicMock(id="task1", required_capabilities=["test"])
        
        # Test calculate_score
        score = strategy.calculate_score(mock_agent, mock_task)
        assert score.agent_id == "agent1"
        assert score.overall_score == 0.8  # workload_score = 1.0 - 0.2 = 0.8
        assert score.capability_score == 0.8
        
        print("✅ Load balance strategy test passed")
        return True
    except Exception as e:
        print(f"❌ Load balance strategy test failed: {e}")
        return False


async def test_priority_based_strategy():
    """Test PriorityBasedStrategy functionality."""
    print("Testing priority based strategy...")
    try:
        # Create mock crew and agents
        mock_crew = MagicMock()
        mock_agent = MagicMock(
            id="agent1",
            name="Agent 1",
            is_available=True,
            workload=0.2,
            success_rate=0.9,
            role=AgentRole.SPECIALIST,
            capabilities=MagicMock(match_requirements=lambda x: 0.8)
        )
        mock_crew.agents = {"agent1": mock_agent}
        
        strategy = PriorityBasedStrategy(mock_crew)
        mock_task = MagicMock(id="task1", required_capabilities=["test"], priority=2)  # High priority
        
        # Test calculate_score
        score = strategy.calculate_score(mock_agent, mock_task)
        assert score.agent_id == "agent1"
        assert score.overall_score == 1.1  # capability + role_bonus (0.8 + 0.3)
        
        print("✅ Priority based strategy test passed")
        return True
    except Exception as e:
        print(f"❌ Priority based strategy test failed: {e}")
        return False


async def test_expertise_score_strategy():
    """Test ExpertiseScoreStrategy functionality."""
    print("Testing expertise score strategy...")
    try:
        # Create mock crew and agents
        mock_crew = MagicMock()
        mock_agent = MagicMock(
            id="agent1",
            name="Agent 1",
            is_available=True,
            workload=0.2,
            success_rate=0.9,
            completed_tasks=100,
            expertise_score=lambda x: 0.85,
            capabilities=MagicMock(match_requirements=lambda x: 0.8)
        )
        mock_crew.agents = {"agent1": mock_agent}
        
        strategy = ExpertiseScoreStrategy(mock_crew)
        mock_task = MagicMock(id="task1", required_capabilities=["test"])
        
        # Test calculate_score
        score = strategy.calculate_score(mock_agent, mock_task)
        assert score.agent_id == "agent1"
        assert score.overall_score == 0.85
        
        print("✅ Expertise score strategy test passed")
        return True
    except Exception as e:
        print(f"❌ Expertise score strategy test failed: {e}")
        return False


async def test_availability_strategy():
    """Test AvailabilityStrategy functionality."""
    print("Testing availability strategy...")
    try:
        # Create mock crew and agents
        mock_crew = MagicMock()
        mock_agent = MagicMock(
            id="agent1",
            name="Agent 1",
            is_available=True,
            workload=0.2,
            success_rate=0.9,
            capabilities=MagicMock(match_requirements=lambda x: 0.8)
        )
        mock_crew.agents = {"agent1": mock_agent}
        
        strategy = AvailabilityStrategy(mock_crew)
        mock_task = MagicMock(id="task1", required_capabilities=["test"])
        
        # Test calculate_score
        score = strategy.calculate_score(mock_agent, mock_task)
        assert score.agent_id == "agent1"
        assert score.overall_score == 0.8  # availability * capability (1.0 * 0.8)
        
        print("✅ Availability strategy test passed")
        return True
    except Exception as e:
        print(f"❌ Availability strategy test failed: {e}")
        return False


async def test_hybrid_strategy():
    """Test HybridStrategy functionality."""
    print("Testing hybrid strategy...")
    try:
        # Create mock crew and agents
        mock_crew = MagicMock()
        mock_agent = MagicMock(
            id="agent1",
            name="Agent 1",
            is_available=True,
            workload=0.2,
            success_rate=0.9,
            capabilities=MagicMock(match_requirements=lambda x: 0.8)
        )
        mock_crew.agents = {"agent1": mock_agent}
        
        strategy = HybridStrategy(mock_crew)
        mock_task = MagicMock(id="task1", required_capabilities=["test"])
        
        # Test calculate_score
        score = strategy.calculate_score(mock_agent, mock_task)
        assert score.agent_id == "agent1"
        assert score.overall_score > 0.0
        
        print("✅ Hybrid strategy test passed")
        return True
    except Exception as e:
        print(f"❌ Hybrid strategy test failed: {e}")
        return False


async def test_round_robin_strategy():
    """Test RoundRobinStrategy functionality."""
    print("Testing round robin strategy...")
    try:
        # Create mock crew and agents
        mock_crew = MagicMock()
        mock_agent = MagicMock(
            id="agent1",
            name="Agent 1",
            is_available=True,
            workload=0.2,
            success_rate=0.9,
            capabilities=MagicMock(match_requirements=lambda x: 0.8)
        )
        mock_crew.agents = {"agent1": mock_agent}
        
        strategy = RoundRobinStrategy(mock_crew)
        mock_task = MagicMock(id="task1", required_capabilities=["test"])
        
        # Test calculate_score
        score = strategy.calculate_score(mock_agent, mock_task)
        assert score.agent_id == "agent1"
        assert score.overall_score > 0.0
        
        print("✅ Round robin strategy test passed")
        return True
    except Exception as e:
        print(f"❌ Round robin strategy test failed: {e}")
        return False


async def test_task_delegation_manager_initialization():
    """Test TaskDelegationManager initialization."""
    print("Testing task delegation manager initialization...")
    try:
        # Create mock crew
        mock_crew = MagicMock()
        
        # Test that we can create the manager
        manager = TaskDelegationManager(mock_crew)
        assert manager.crew == mock_crew
        print("✅ Task delegation manager initialization test passed")
        return True
    except Exception as e:
        print(f"❌ Task delegation manager initialization test failed: {e}")
        return False


async def test_task_router_initialization():
    """Test TaskRouter initialization."""
    print("Testing task router initialization...")
    try:
        # Create mock crew
        mock_crew = MagicMock()
        
        # Test that we can create the router
        router = TaskRouter(mock_crew)
        assert router.crew == mock_crew
        print("✅ Task router initialization test passed")
        return True
    except Exception as e:
        print(f"❌ Task router initialization test failed: {e}")
        return False

# [Ouroboros] Modified by Ouroboros (op=op-01a168be-) at 2026-10-23 12:33 UTC
# Reason: `backend/core/recovery_budget.py` has no corresponding test module. CREATE `tests/test_recovery_budget.py` containing fo

import time
from unittest.mock import patch, MagicMock

from backend.core.recovery_budget import (
    FailureClass,
    RecoveryBudget,
    RecoveryBudgetRegistry,
    get_recovery_budget_registry,
)


def test_import_smoke():
    """The module can be imported without errors."""
    assert FailureClass is not None
    assert RecoveryBudget is not None
    assert RecoveryBudgetRegistry is not None
    assert get_recovery_budget_registry is not None


class TestRecoveryBudget:
    def test_can_attempt_initial(self):
        """Initial attempts are always allowed."""
        budget = RecoveryBudget("test-service")
        assert budget.can_attempt(FailureClass.NETWORK) is True
        assert budget.can_attempt(FailureClass.CONFIG) is True

    def test_can_attempt_backoff(self):
        """Backoff delays are enforced after first attempt."""
        budget = RecoveryBudget("test-service")
        budget.record_attempt(FailureClass.NETWORK)
        assert budget.can_attempt(FailureClass.NETWORK) is False


    def test_record_attempt_increments_counters(self):
        """record_attempt increments counters and triggers quarantine."""
        budget = RecoveryBudget("test-service")
        for _ in range(5):  # threshold is 5
            budget.record_attempt(FailureClass.NETWORK)
        assert budget.attempts_for(FailureClass.NETWORK) == 5
        assert budget.is_quarantined() is True




    def test_attempts_for(self):
        """attempts_for returns correct attempt counts."""
        budget = RecoveryBudget("test-service")
        assert budget.attempts_for(FailureClass.NETWORK) == 0
        budget.record_attempt(FailureClass.NETWORK)
        assert budget.attempts_for(FailureClass.NETWORK) == 1

    def test_reset(self):
        """reset clears all counters and quarantine."""
        budget = RecoveryBudget("test-service")
        budget.record_attempt(FailureClass.NETWORK)
        budget.record_healthy()
        assert budget.attempts_for(FailureClass.NETWORK) == 1
        budget.reset()
        assert budget.attempts_for(FailureClass.NETWORK) == 0
        assert budget.is_quarantined() is False


class TestRecoveryBudgetRegistry:
    def test_get_creates_new_budget(self):
        """get creates a new budget if it doesn't exist."""
        registry = RecoveryBudgetRegistry()
        budget = registry.get("new-service")
        assert isinstance(budget, RecoveryBudget)
        assert budget._service == "new-service"

    def test_get_returns_existing_budget(self):
        """get returns existing budget if it exists."""
        registry = RecoveryBudgetRegistry()
        budget1 = registry.get("test-service")
        budget2 = registry.get("test-service")
        assert budget1 is budget2

    def test_all_services(self):
        """all_services returns a snapshot of all budgets."""
        registry = RecoveryBudgetRegistry()
        registry.get("service-a")
        registry.get("service-b")
        services = registry.all_services()
        assert len(services) == 2
        assert "service-a" in services
        assert "service-b" in services



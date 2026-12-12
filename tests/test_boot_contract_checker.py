# [Ouroboros] Modified by Ouroboros (op=op-01a16916-) at 2026-10-23 14:09 UTC
# Reason: `backend/core/boot_contract_checker.py` has no corresponding test module. CREATE `tests/test_boot_contract_checker.py` c

from unittest.mock import MagicMock, patch
from backend.core.boot_contract_checker import (
    BootContractChecker,
    BootContractResult,
    BootContractViolation,
    get_boot_contract_checker,
)


def test_import_smoke_test():
    """Ensure all public symbols can be imported."""
    assert BootContractChecker
    assert BootContractResult
    assert BootContractViolation
    assert get_boot_contract_checker


async def test_get_boot_contract_checker_singleton():
    """Test that get_boot_contract_checker returns the same instance."""
    checker1 = get_boot_contract_checker()
    checker2 = get_boot_contract_checker()
    assert checker1 is checker2


async def test_check_compatibility_matrix_empty_versions():
    """Test check_compatibility_matrix with empty versions dict."""
    checker = BootContractChecker()
    result = checker.check_compatibility_matrix({})
    assert result == []


async def test_check_compatibility_matrix_valid_versions():
    """Test check_compatibility_matrix with valid version pairs."""
    checker = BootContractChecker()
    # Mock a matrix that allows all versions
    with patch.object(checker, '_matrix') as mock_matrix:
        mock_matrix.check_all.return_value = []
        result = checker.check_compatibility_matrix({
            "jarvis": "2.3.0",
            "prime": "2.2.0",
        })
        assert result == []
        mock_matrix.check_all.assert_called_once_with({
            "jarvis": "2.3.0",
            "prime": "2.2.0",
        })


async def test_check_compatibility_matrix_invalid_versions():
    """Test check_compatibility_matrix with invalid version pairs."""
    checker = BootContractChecker()
    # Mock a matrix that rejects some versions
    with patch.object(checker, '_matrix') as mock_matrix:
        mock_matrix.check_all.return_value = ["jarvis 2.3.0 <-> prime 2.2.0 not covered by any compatibility rule"]
        result = checker.check_compatibility_matrix({
            "jarvis": "2.3.0",
            "prime": "2.2.0",
        })
        assert result == ["jarvis 2.3.0 <-> prime 2.2.0 not covered by any compatibility rule"]


async def test_check_env_contracts_no_startup_contracts():
    """Test check_env_contracts when startup_contracts is not available."""
    checker = BootContractChecker()
    with patch("backend.core.boot_contract_checker._HAS_STARTUP_CONTRACTS", False):
        result = checker.check_env_contracts()
        assert result == []


async def test_check_env_contracts_empty_env_contracts():
    """Test check_env_contracts when ENV_CONTRACTS is empty."""
    checker = BootContractChecker()
    with patch("backend.core.boot_contract_checker._HAS_STARTUP_CONTRACTS", True):
        with patch("backend.core.boot_contract_checker.ENV_CONTRACTS", []):
            result = checker.check_env_contracts()
            assert result == []


async def test_check_env_contracts_valid_contract():
    """Test check_env_contracts with a valid contract."""
    checker = BootContractChecker()
    mock_contract = MagicMock()
    mock_contract.evaluate.return_value = (True, "")
    with patch("backend.core.boot_contract_checker._HAS_STARTUP_CONTRACTS", True):
        with patch("backend.core.boot_contract_checker.ENV_CONTRACTS", [mock_contract]):
            result = checker.check_env_contracts()
            assert result == []
            mock_contract.evaluate.assert_called_once()


async def test_check_env_contracts_invalid_contract():
    """Test check_env_contracts with an invalid contract."""
    checker = BootContractChecker()
    mock_contract = MagicMock()
    mock_contract.evaluate.return_value = (False, "ENV var FOO is missing")
    with patch("backend.core.boot_contract_checker._HAS_STARTUP_CONTRACTS", True):
        with patch("backend.core.boot_contract_checker.ENV_CONTRACTS", [mock_contract]):
            result = checker.check_env_contracts()
            assert result == ["ENV var FOO is missing"]




async def test_check_env_contracts_missing_evaluate_method():
    """Test check_env_contracts when a contract has no evaluate method."""
    checker = BootContractChecker()
    mock_contract = MagicMock()
    delattr(mock_contract, 'evaluate')
    with patch("backend.core.boot_contract_checker._HAS_STARTUP_CONTRACTS", True):
        with patch("backend.core.boot_contract_checker.ENV_CONTRACTS", [mock_contract]):
            result = checker.check_env_contracts()
            assert result == []


async def test_run_all_no_versions():
    """Test run_all with no versions (should skip compatibility check)."""
    checker = BootContractChecker()
    result = checker.run_all(None)
    assert result.passed is True
    assert result.violations == ()
    assert result.blocking_violations == ()


async def test_run_all_empty_versions():
    """Test run_all with empty versions dict (should skip compatibility check)."""
    checker = BootContractChecker()
    result = checker.run_all({})
    assert result.passed is True
    assert result.violations == ()
    assert result.blocking_violations == ()


async def test_run_all_compatibility_violation():
    """Test run_all raises BootContractViolation on compatibility violation."""
    checker = BootContractChecker()
    with patch.object(checker, 'check_compatibility_matrix') as mock_check:
        mock_check.return_value = ["jarvis 2.3.0 <-> prime 2.2.0 not covered by any compatibility rule"]
        try:
            checker.run_all({"jarvis": "2.3.0", "prime": "2.2.0"})
            assert False, "Expected BootContractViolation to be raised"
        except BootContractViolation as e:
            assert "jarvis 2.3.0 <-> prime 2.2.0 not covered by any compatibility rule" in str(e)


async def test_run_all_env_violation_not_blocking():
    """Test run_all with non-blocking env violation."""
    checker = BootContractChecker()
    with patch.object(checker, 'check_compatibility_matrix') as mock_check:
        mock_check.return_value = []
        with patch.object(checker, 'check_env_contracts') as mock_env_check:
            mock_env_check.return_value = ["Optional warning: FOO is not set"]
            result = checker.run_all({"jarvis": "2.3.0", "prime": "2.2.0"})
            assert result.passed is True
            assert len(result.violations) == 1
            assert result.blocking_violations == ()


async def test_run_all_env_violation_blocking():
    """Test run_all with blocking env violation."""
    checker = BootContractChecker()
    with patch.object(checker, 'check_compatibility_matrix') as mock_check:
        mock_check.return_value = []
        with patch.object(checker, 'check_env_contracts') as mock_env_check:
            mock_env_check.return_value = ["BOOT_BLOCKER: FOO is required"]
            try:
                checker.run_all({"jarvis": "2.3.0", "prime": "2.2.0"})
                assert False, "Expected BootContractViolation to be raised"
            except BootContractViolation as e:
                assert "BOOT_BLOCKER: FOO is required" in str(e)


async def test_run_all_success():
    """Test run_all with all checks passing."""
    checker = BootContractChecker()
    with patch.object(checker, 'check_compatibility_matrix') as mock_check:
        mock_check.return_value = []
        with patch.object(checker, 'check_env_contracts') as mock_env_check:
            mock_env_check.return_value = []
            result = checker.run_all({"jarvis": "2.3.0", "prime": "2.2.0"})
            assert result.passed is True
            assert result.violations == ()
            assert result.blocking_violations == ()
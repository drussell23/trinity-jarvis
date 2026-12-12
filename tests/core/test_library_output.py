"""Third-party output goes through the kernel's handlers (2026-11-14 23:30 boot).

Python warnings were written raw to stderr, past the terminal's view and the
session log's format; transformers, tqdm and pygame printed by themselves.
``configure_context_logging`` now makes a warning a record and tells those
libraries, by their own switches, not to print -- unless the operator did."""
from __future__ import annotations

import logging
import warnings

import pytest

from backend.core import supervisor_ipc


def _unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each switch unset, and unset again after the test (setenv records the
    state to return to; delenv alone forgets a variable that was absent)."""
    for name in supervisor_ipc._LIBRARY_ENV_DEFAULTS:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr(warnings, "showwarning", warnings.showwarning)


@pytest.fixture
def routed(monkeypatch: pytest.MonkeyPatch):
    _unset(monkeypatch)
    supervisor_ipc._route_library_output()


def test_a_warning_is_a_record_at_the_level_the_operator_can_act_on(routed, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="py.warnings"), warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.showwarning = supervisor_ipc._warning_as_record  # catch_warnings restores it on exit
        warnings.warn("an API is going away", FutureWarning)
        warnings.warn("the model was not found", UserWarning)
    levels = {r.getMessage().split(":")[0]: r.levelno for r in caplog.records if r.name == "py.warnings"}
    assert levels == {"FutureWarning": logging.INFO, "UserWarning": logging.WARNING}


def test_libraries_are_told_not_to_print(routed) -> None:
    import os
    for name, value in supervisor_ipc._LIBRARY_ENV_DEFAULTS.items():
        assert os.environ[name] == value


def test_the_operator_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    _unset(monkeypatch)
    monkeypatch.setenv("TRANSFORMERS_VERBOSITY", "info")
    supervisor_ipc._route_library_output()
    assert os.environ["TRANSFORMERS_VERBOSITY"] == "info"

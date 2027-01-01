"""Two arguments that say one thing in two ways are refused at admission, and what was
given is logged by shape, never by value.

2026-12-27 13:29 ("open Chrome"): the planner gave `open_for_user` a url AND
path="Google Chrome". The open followed the url and dropped the path; the postcondition then
looked for the path in the result and called a page that had opened a failure. The arguments
were never logged, so this had to be deduced.
"""
from __future__ import annotations

import logging

import pytest

from backend.core import action_contract as ac


def _open(**more):
    return ac.ActionContract(
        name="open_for_user",
        optional={"target_app": "the app", "url": "the page", "path": "the file"},
        one_of=("target_app", "url", "path"),
        confirms={"target_app": "opened_app", "url": "opened_url", "path": "opened_path"},
        **more)


PRIVATE = "https://example.com/private/THIS-MUST-NEVER-BE-LOGGED"     # any value: only names and shapes may be logged


def test_a_url_and_a_path_together_are_refused_before_anything_runs():
    contract = _open(exclusive=(("url", "path"),))
    args = {"url": "https://www.google.com/search?q=dogs", "path": "Google Chrome"}
    assert contract.problems(args, supplied=args) == [
        "'url' and 'path' cannot both be given: they are two ways to say what to act on, "
        "and only one would be followed"]


@pytest.mark.parametrize("args", [
    {"url": "https://example.com"}, {"path": "~/Documents"}, {"target_app": "Safari", "url": "https://example.com"},
    {"url": "https://example.com", "path": "   "}, {"url": "https://example.com", "path": None},
])
def test_one_of_them_or_an_empty_second_is_not_a_conflict(args):
    assert _open(exclusive=(("url", "path"),)).problems(args, supplied=args) == []


def test_the_planner_is_told_which_arguments_exclude_each_other():
    assert _open(exclusive=(("url", "path"),)).describe()["only_one_of"] == [["url", "path"]]
    assert "only_one_of" not in _open().describe()


def test_a_contract_cannot_declare_an_exclusion_over_arguments_it_does_not_take():
    with pytest.raises(ValueError, match="exclusive"):
        @ac.agent_action("thing", optional={"a": "x"}, exclusive=(("a", "nope"),))
        async def handler(self, goal, step):
            return {}


def test_the_real_open_action_declares_it():
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator
    contracts = getattr(RuntimeTaskOrchestrator._dispatch_to_vision, ac.ATTR)
    found = next(c for c in contracts if c.name == "open_for_user")
    assert ("url", "path") in found.exclusive
    args = {"url": "https://www.google.com", "path": "Google Chrome"}
    assert any("cannot both be given" in p for p in found.problems(args, supplied=args))


# -- what was given, by shape ------------------------------------------------------------------------------------

def test_shapes_name_each_argument_its_type_and_size_and_never_its_value():
    said = ac.shapes({"url": PRIVATE, "path": "Google Chrome", "count": 3, "flags": ["a", "b"], "deep": {"k": 1},
                      "none": None, "on": True})
    assert said == f"count=int deep=dict[1] flags=list[2] none=None on=bool path=str[13] url=str[{len(PRIVATE)}]"
    assert "NEVER-BE-LOGGED" not in said and "Chrome" not in said


def test_a_refused_admission_logs_the_shapes(caplog):
    contract = _open(exclusive=(("url", "path"),))
    args = {"url": PRIVATE, "path": "Google Chrome"}
    with caplog.at_level(logging.INFO, logger=ac.logger.name):
        contract.problems(args, supplied=args)
    said = [r.getMessage() for r in caplog.records]
    assert len(said) == 1 and "open_for_user" in said[0] and "path=str[13]" in said[0] and "cannot both" in said[0]
    assert "NEVER-BE-LOGGED" not in said[0] and "Chrome" not in said[0]


def test_an_unmet_postcondition_logs_the_shapes_of_what_was_asked_and_what_came_back(caplog):
    contract = _open()
    with caplog.at_level(logging.INFO, logger=ac.logger.name):
        why = contract.unmet({"url": PRIVATE, "path": "Google Chrome"}, {"success": True, "opened_url": PRIVATE})
    assert "asked for path" in why
    said = [r.getMessage() for r in caplog.records]
    assert len(said) == 1 and "path=str[13]" in said[0] and f"opened_url=str[{len(PRIVATE)}]" in said[0]
    assert "NEVER-BE-LOGGED" not in said[0] and "Chrome" not in said[0]


def test_an_admission_that_passes_and_a_postcondition_that_is_met_log_nothing(caplog):
    contract = _open(exclusive=(("url", "path"),))
    with caplog.at_level(logging.INFO, logger=ac.logger.name):
        assert contract.problems({"url": PRIVATE}, supplied={"url": PRIVATE}) == []
        assert contract.unmet({"url": "https://example.com"}, {"opened_url": "https://example.com"}) == ""
    assert caplog.records == []

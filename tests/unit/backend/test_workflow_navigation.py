from datetime import datetime

import pytest

from backend.api.action_executors import NavigationExecutor
from backend.api.workflow_engine import ExecutionContext
from backend.api.workflow_parser import ActionType, WorkflowAction, WorkflowParser


def test_parser_extracts_navigation_action_for_repo_target():
    parser = WorkflowParser()
    workflow = parser.parse_command("open safari and go to jarvis repo")

    assert len(workflow.actions) == 2
    assert workflow.actions[0].action_type == ActionType.OPEN_APP
    assert workflow.actions[1].action_type == ActionType.NAVIGATE
    assert workflow.actions[1].target == "jarvis repo"


REMOTE = "https://github.com/drussell23/JARVIS-AI-Agent"


@pytest.fixture
def navigation(monkeypatch, tmp_path):
    """A navigation to "jarvis repo" whose repository and remote are the
    test's own, and whose opening is recorded at THE seam every open goes
    through (``desktop_open.open_url``) -- nothing is opened on this Mac."""
    from backend.core import desktop_open

    repo_path = tmp_path / "JARVIS-AI-Agent"
    repo_path.mkdir()
    monkeypatch.setattr(NavigationExecutor, "_discover_repositories", lambda self: {"jarvis": repo_path})
    monkeypatch.setattr(NavigationExecutor, "_get_git_remote_url", lambda self, _repo: REMOTE)
    opened = {"calls": [], "ok": True}

    async def open_url(url, *, browser=None):
        opened["calls"].append((url, browser))
        return desktop_open.OpenOutcome(opened["ok"], "url", url, url if opened["ok"] else "",
                                        "recorded", "" if opened["ok"] else "it did not open")
    monkeypatch.setattr(desktop_open, "open_url", open_url)
    context = ExecutionContext(workflow_id="wf-nav-test", start_time=datetime.now(), user_id="test-user")
    action = WorkflowAction(action_type=ActionType.NAVIGATE, target="jarvis repo",
                            parameters={"destination": "jarvis repo"})
    return opened, context, action


@pytest.mark.asyncio
async def test_navigation_executor_opens_repo_remote_url(navigation, monkeypatch):
    """The repository's remote opens through the one open seam, in the
    browser JARVIS prefers (``desktop_open.preferred_browser``), and is
    remembered as where the user was taken."""
    from backend.core import desktop_open

    monkeypatch.setenv("JARVIS_DEFAULT_BROWSER", "Example Browser")
    opened, context, action = navigation
    result = await NavigationExecutor().execute(action, context)

    assert result["status"] == "success" and result["destination"] == REMOTE
    assert context.get_variable("last_navigation_url") == REMOTE
    assert opened["calls"] == [(REMOTE, desktop_open.preferred_browser())] == [(REMOTE, "Example Browser")]


@pytest.mark.asyncio
async def test_the_workflows_own_browser_choice_wins(navigation):
    opened, context, action = navigation
    context.set_variable("preferred_browser", "Safari")
    await NavigationExecutor().execute(action, context)
    assert opened["calls"] == [(REMOTE, "Safari")]


@pytest.mark.asyncio
async def test_a_navigation_that_did_not_open_is_said_and_not_remembered(navigation):
    opened, context, action = navigation
    opened["ok"] = False
    result = await NavigationExecutor().execute(action, context)
    assert result["status"] == "failed" and "did not open" in result["message"]
    assert context.get_variable("last_navigation_url") is None

"""The app a step acted in is kept on the turn by its action's own declaration (cockpit spec 18.1:
the turn block's quote line is derived from structure, never from the user's words)."""
from types import SimpleNamespace

from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator as RTO


def contract(**names):
    return SimpleNamespace(names=names, continues=False)


def test_the_app_is_the_argument_the_contract_names_as_an_app(monkeypatch):
    monkeypatch.setattr(RTO, "_contract", staticmethod(lambda cap: contract(window="window", app_name="app")))
    step = {"args": {"window": "Bank statement", "app_name": " Calendar "}}
    assert RTO._app("open_app", step) == "Calendar"


def test_a_window_a_file_or_a_person_is_never_the_app(monkeypatch):
    monkeypatch.setattr(RTO, "_contract", staticmethod(lambda cap: contract(to="person", path="file", w="window")))
    assert RTO._app("send_email", {"args": {"to": "Someone", "path": "/x", "w": "Title"}}) == ""


def test_nothing_declared_or_nothing_given_names_no_app(monkeypatch):
    monkeypatch.setattr(RTO, "_contract", staticmethod(lambda cap: None))
    assert RTO._app("whatever", {"args": {"app_name": "Calendar"}}) == ""
    monkeypatch.setattr(RTO, "_contract", staticmethod(lambda cap: contract(app_name="app")))
    assert RTO._app("open_app", {"args": {"app_name": "  "}}) == ""
    assert RTO._app("open_app", {"args": "not a mapping"}) == ""
    assert RTO._app("open_app", {}) == ""


def test_continues_still_reads_the_contract(monkeypatch):
    monkeypatch.setattr(RTO, "_contract", staticmethod(lambda cap: SimpleNamespace(continues=True, names={})))
    assert RTO._continues("watch_and_alert") is True
    monkeypatch.setattr(RTO, "_contract", staticmethod(lambda cap: None))
    assert RTO._continues("watch_and_alert") is False


def test_a_real_contract_names_its_app_argument():
    """open_app's own contract declares which argument names the app (no fake here)."""
    found = RTO._contract("open_app")
    assert found is not None and "app" in dict(getattr(found, "names", {}) or {}).values()

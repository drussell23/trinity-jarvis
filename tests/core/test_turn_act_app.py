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


def _app_binding():
    """The binding that declares open_app, whatever host this is."""
    from backend.core.agent_bindings import get_agent_bindings
    return next(b for b in get_agent_bindings().values() if "open_app" in {c.lower() for c in b.capabilities})


def test_a_real_contract_names_its_app_argument(monkeypatch):
    """open_app's own contract declares which argument names the app (no fake here): read on a host
    of the platform its agent declares, so the declaration is checked on every machine."""
    monkeypatch.setattr("sys.platform", (_app_binding().platforms or [__import__("sys").platform])[0])
    found = RTO._contract("open_app")
    assert found is not None and "app" in dict(getattr(found, "names", {}) or {}).values()


def test_a_host_that_cannot_open_apps_reads_no_contract(monkeypatch):
    """Where no binding can serve open_app (its agent is declared for macOS), the turn has no app
    to read, rather than one from an agent that cannot run here."""
    declared = _app_binding().platforms
    elsewhere = next(name for name in ("linux", "win32", "darwin") if not any(name.startswith(p) for p in declared))
    monkeypatch.setattr("sys.platform", elsewhere)
    assert RTO._contract("open_app") is None

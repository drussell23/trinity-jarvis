"""Reading what the agents can do never loads a model library.

2026-11-26 (d6's root cause): the planning catalogue imports every agent
module to read its description and declared actions. Every neural-mesh agent
imports the shared knowledge graph through its base class, and the memory
agent imports semantic memory; both imported sentence-transformers (torch,
transformers, nltk, scipy, scikit-learn) and ChromaDB at module scope, and
the workspace agent and the Docs client imported Google's client libraries.
A cold first planning turn took about 14.5 s, holding the GIL (alone, the
two-brain stall test took 41-64 s). The libraries are now asked about
without importing (``optional_dependencies``) and imported when a store
starts or a client is built (``knowledge.libraries``, ``core.google_api``).

The structural guard runs the catalogue in a fresh interpreter and checks
that none of the libraries the dependency seam and these loaders declare was
loaded -- derived from the declarations, not a list kept here.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

from backend.core import google_api
from backend.core import optional_dependencies as od
from backend.neural_mesh.knowledge import libraries

ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------ the structural guard
_PROBE = r"""
import json, sys
from backend.core import agent_bindings as ab, google_api, optional_dependencies as od
from backend.neural_mesh.knowledge import libraries
heavy = {d.import_name.split(".")[0] for d in od.OptionalDependencyManager.KNOWN_DEPENDENCIES.values()
         if d.category.name.startswith("ML_")}
heavy |= {libraries.EMBEDDER, libraries.VECTOR_DB, libraries.GRAPH}
heavy |= {m for m in list(google_api.MODULES.values()) + list(google_api.SHEETS_MODULES.values())
          if not m.startswith("google.oauth2") and not m.startswith("google.auth")}
heavy |= {m.split(".")[0] for m in google_api.MODULES.values() if not m.startswith("google.")}
allowed = ab.plannable_actions()
ab.planning_catalogue(allowed)
ab.abilities_text(allowed)
modules = sorted({b.module for b in ab.get_agent_bindings().values()})
imported = []
for name in modules:
    try:
        __import__(name)
        imported.append(name)
    except Exception:
        pass
print(json.dumps({"loaded": sorted(h for h in heavy if h in sys.modules), "heavy": sorted(heavy),
                  "actions": len(allowed), "modules": imported}))
"""


def test_the_planning_catalogue_and_every_bound_agent_load_no_model_library(tmp_path):
    env = {**__import__("os").environ, "JARVIS_AGENT_BINDINGS_PATH": str(tmp_path / "none.json"),
           "PYTHONPATH": str(ROOT)}
    done = subprocess.run([sys.executable, "-c", _PROBE], cwd=str(ROOT), env=env, capture_output=True, text=True,
                          timeout=600)
    assert done.returncode == 0, done.stderr[-2000:]
    report = json.loads(done.stdout.strip().splitlines()[-1])
    assert {"torch", "transformers", "sentence_transformers", "chromadb", "googleapiclient"} <= set(report["heavy"])
    assert report["loaded"] == [], report["loaded"]
    assert report["actions"] > 0 and report["modules"]
    assert "backend.neural_mesh.agents.memory_agent" in report["modules"]
    assert "backend.neural_mesh.agents.google_workspace_agent" in report["modules"]


# ------------------------------------------------------------------ the knowledge stores' libraries
def test_installed_asks_the_import_system_and_imports_nothing(monkeypatch):
    asked = []
    monkeypatch.setattr(libraries, "is_available", lambda name: asked.append(name) or name == "x")
    assert libraries.installed("x") and not libraries.installed("y") and asked == ["x", "y"]


def test_the_embedder_is_loaded_with_its_options_or_refused(monkeypatch):
    made = []
    fake = types.SimpleNamespace(SentenceTransformer=lambda name, **kw: made.append((name, kw)) or "model")
    monkeypatch.setattr(libraries, "get_optional_module", lambda name: fake if name == libraries.EMBEDDER else None)
    assert libraries.load_embedder("mini", device="cpu") == "model" and made == [("mini", {"device": "cpu"})]
    monkeypatch.setattr(libraries, "get_optional_module", lambda name: None)
    with pytest.raises(ImportError, match="sentence_transformers"):
        libraries.load_embedder("mini")


def test_the_vector_db_comes_with_its_settings_or_not_at_all(monkeypatch):
    chroma = types.SimpleNamespace()
    config = types.SimpleNamespace(Settings="SettingsType")
    monkeypatch.setattr(libraries, "get_optional_module", lambda name: chroma if name == libraries.VECTOR_DB else None)
    monkeypatch.setattr(libraries.importlib, "import_module",
                        lambda name: config if name == f"{libraries.VECTOR_DB}.config" else None)
    assert libraries.vector_db() == (chroma, "SettingsType")
    monkeypatch.setattr(libraries, "get_optional_module", lambda name: None)
    assert libraries.vector_db() == (None, None) and libraries.graph() is None


def _graph(monkeypatch, *, installed=(), vector=(None, None), nx=None, embedder=None, tmp_path=None):
    from backend.neural_mesh.config import KnowledgeGraphConfig
    from backend.neural_mesh.knowledge import shared_knowledge_graph as skg
    threads = []
    monkeypatch.setattr(skg.libraries, "installed", lambda name: name in installed)

    def off_loop(fn, *a):
        threads.append(getattr(fn, "__name__", str(fn)))
        return fn(*a)
    monkeypatch.setattr(skg.asyncio, "to_thread", lambda fn, *a: asyncio.sleep(0, off_loop(fn, *a)))
    monkeypatch.setattr(skg.libraries, "vector_db", lambda: vector)
    monkeypatch.setattr(skg.libraries, "graph", lambda: nx)
    if embedder is not None:
        monkeypatch.setattr(skg.libraries, "load_embedder", embedder)
    config = KnowledgeGraphConfig()
    config.chroma_persist_directory, config.graph_persist_path = "", ""
    graph = skg.SharedKnowledgeGraph(config)

    async def go():
        await graph.initialize()
        await graph.close()
    asyncio.run(go())
    return graph, threads


def test_the_graph_starts_without_its_libraries_and_asks_for_none(monkeypatch):
    graph, threads = _graph(monkeypatch)
    assert graph._embedder is None and graph._vector_db is None and graph._graph is None and threads == []


def test_the_graph_imports_its_libraries_off_the_loop_when_it_starts(monkeypatch):
    class Client:
        def __init__(self, **kw):
            self.kw = kw

        def get_or_create_collection(self, **kw):
            return types.SimpleNamespace(count=lambda: 3)
    chroma = types.SimpleNamespace(EphemeralClient=Client, PersistentClient=Client)
    nx = types.SimpleNamespace(DiGraph=lambda: "digraph")
    loaded = []
    graph, threads = _graph(monkeypatch, installed={libraries.VECTOR_DB, libraries.GRAPH, libraries.EMBEDDER},
                            vector=(chroma, lambda **kw: ("settings", kw)), nx=nx,
                            embedder=lambda name: loaded.append(name) or "embedder")
    assert graph._graph == "digraph" and isinstance(graph._vector_db, Client)
    assert graph._vector_db.kw["settings"][0] == "settings" and graph._metrics.total_entries == 3
    assert sorted(threads) == ["<lambda>", "<lambda>"]                       # vector db and graph: in threads
    assert loaded == [graph.config.embedding_model] or graph._embedder is None  # the RAM guard may skip it


def test_semantic_memory_starts_without_chromadb_and_imports_it_off_the_loop_when_present(monkeypatch, tmp_path):
    from backend.neural_mesh.knowledge import semantic_memory as sm
    threads = []
    monkeypatch.setattr(sm.asyncio, "to_thread", lambda fn, *a: asyncio.sleep(0, threads.append(fn) or fn(*a)))

    class Client:
        def __init__(self, **kw):
            self.kw = kw

        def get_or_create_collection(self, **kw):
            return types.SimpleNamespace(count=lambda: 7)
    for present in (False, True):
        threads.clear()
        monkeypatch.setattr(sm.libraries, "installed", lambda name, p=present: p and name == libraries.VECTOR_DB)
        monkeypatch.setattr(sm.libraries, "vector_db",
                            lambda: (types.SimpleNamespace(PersistentClient=Client, __version__="1.3.0"),
                                     lambda **kw: kw))
        memory = sm.SemanticMemory(persist_directory=str(tmp_path / f"m{present}"),
                                   embedding_provider=sm.MockEmbeddingProvider())

        async def go():
            await memory.initialize()
            stats = memory._stats.chromadb_version, memory._client
            await memory.close()
            return stats
        version, client = asyncio.run(go())
        if present:
            assert isinstance(client, Client) and version == "1.3.0" and threads == [sm.libraries.vector_db]
        else:
            assert client is None and threads == []


def test_semantic_memory_chooses_its_embedder_by_whether_the_library_is_installed(monkeypatch):
    from backend.neural_mesh.knowledge import semantic_memory as sm
    monkeypatch.setattr(sm.libraries, "installed", lambda name: False)
    with pytest.raises(RuntimeError, match="not installed"):
        sm.SentenceTransformerProvider()
    monkeypatch.setattr(sm.libraries, "installed", lambda name: name == libraries.EMBEDDER)
    made = []
    monkeypatch.setattr(sm.libraries, "load_embedder", lambda name, **kw: made.append((name, kw)) or "m")
    provider = sm.SentenceTransformerProvider(model_name="mini", device="cpu")
    asyncio.run(provider._ensure_model())
    assert provider._model == "m" and made == [("mini", {"device": "cpu"})]


# ------------------------------------------------------------------ Google's client libraries
@pytest.fixture
def fresh_google(monkeypatch):
    """google_api re-read with *is_available* answering as the test says."""
    def reload(available):
        monkeypatch.setattr(od, "is_available", lambda name: available(name))
        module = importlib.reload(google_api)
        return module
    yield reload
    monkeypatch.undo()
    importlib.reload(google_api)


def test_google_is_available_only_when_every_package_is_installed_asked_by_top_level_name(fresh_google):
    asked = []
    module = fresh_google(lambda name: asked.append(name) or True)
    assert module.AVAILABLE and module.SHEETS_AVAILABLE
    assert set(module.PACKAGES) | set(module.SHEETS_PACKAGES) == set(asked)
    assert not any(name.count(".") > 1 for name in asked)                    # never a module inside a package
    module = fresh_google(lambda name: name != "googleapiclient")
    assert not module.AVAILABLE and module.SHEETS_AVAILABLE
    module = fresh_google(lambda name: name != "gspread")
    assert module.AVAILABLE and not module.SHEETS_AVAILABLE


def test_googles_modules_are_imported_once_on_first_use_or_refused_with_what_is_missing(monkeypatch):
    google_api.reset_for_tests()
    imported = []

    def get(name):
        imported.append(name)
        return types.SimpleNamespace(name=name)
    monkeypatch.setattr(google_api, "get_optional_module", get)
    first = google_api.libs()
    assert google_api.libs() is first and sorted(imported) == sorted(google_api.MODULES.values())
    assert first.discovery.name == "googleapiclient.discovery" and first.errors.name == "googleapiclient.errors"
    assert google_api.sheets().gspread.name == "gspread"
    google_api.reset_for_tests()
    monkeypatch.setattr(google_api, "get_optional_module", lambda name: None if "oauthlib" in name else get(name))
    with pytest.raises(ImportError, match="google_auth_oauthlib.flow"):
        google_api.libs()
    with pytest.raises(ImportError):                                         # nothing kept from a failure
        google_api.libs()
    google_api.reset_for_tests()


def test_googles_error_types_are_real_or_never_raised(monkeypatch):
    class Refresh(Exception):
        pass

    class Http(Exception):
        pass
    google_api.reset_for_tests()
    monkeypatch.setattr(google_api, "AVAILABLE", True)
    monkeypatch.setattr(google_api, "libs", lambda: types.SimpleNamespace(
        exceptions=types.SimpleNamespace(RefreshError=Refresh), errors=types.SimpleNamespace(HttpError=Http)))
    assert google_api.refresh_error() is Refresh and google_api.http_error() is Http
    monkeypatch.setattr(google_api, "libs", lambda: types.SimpleNamespace(
        exceptions=types.SimpleNamespace(RefreshError="not a type"), errors=types.SimpleNamespace()))
    assert google_api.refresh_error() is google_api._NeverRaised and google_api.http_error() is google_api._NeverRaised

    def refused():
        raise ImportError("no")
    monkeypatch.setattr(google_api, "libs", refused)
    assert google_api.refresh_error() is google_api._NeverRaised
    monkeypatch.setattr(google_api, "AVAILABLE", False)
    monkeypatch.setattr(google_api, "libs", lambda: pytest.fail("asked for Google's libraries where none are"))
    never = google_api.http_error()
    try:
        raise ValueError("other")
    except never:                                                            # catches nothing
        pytest.fail("a never-raised type caught an exception")
    except ValueError:
        pass


def test_the_workspace_agent_reads_googles_availability_and_refresh_error_through_the_seam(monkeypatch):
    from backend.neural_mesh.agents import google_workspace_agent as gwa
    assert gwa.GOOGLE_API_AVAILABLE == google_api.AVAILABLE
    assert gwa.GOOGLE_SHEETS_AVAILABLE == google_api.SHEETS_AVAILABLE

    class Refresh(Exception):
        pass
    monkeypatch.setattr(google_api, "refresh_error", lambda: Refresh)
    client = gwa.GoogleWorkspaceClient.__new__(gwa.GoogleWorkspaceClient)
    assert client._is_permanent_auth_failure(Refresh("invalid_grant: Token has been expired or revoked."))


def test_the_docs_client_imports_googles_libraries_off_the_loop_and_refuses_without_them(monkeypatch, tmp_path):
    from backend.context_intelligence.automation import google_docs_api as gda
    built = []
    lib = types.SimpleNamespace(
        credentials=types.SimpleNamespace(Credentials=types.SimpleNamespace(
            from_authorized_user_file=lambda path, scopes: types.SimpleNamespace(valid=True))),
        discovery=types.SimpleNamespace(build=lambda name, version, credentials: built.append(name) or name))
    threads = []
    monkeypatch.setattr(gda.asyncio, "to_thread", lambda fn, *a: asyncio.sleep(0, threads.append(fn) or fn(*a)))
    monkeypatch.setattr(gda.google_api, "libs", lambda: lib)
    monkeypatch.setattr(gda, "GOOGLE_API_AVAILABLE", True)
    token = tmp_path / "token.json"
    token.write_text("{}")
    client = gda.GoogleDocsClient(credentials_path=str(tmp_path / "c.json"), token_path=str(token))
    assert asyncio.run(client.authenticate()) is True
    assert built == ["docs", "drive"] and threads == [gda.google_api.libs]
    monkeypatch.setattr(gda, "GOOGLE_API_AVAILABLE", False)
    assert asyncio.run(gda.GoogleDocsClient(token_path=str(token)).authenticate()) is False


def test_every_google_call_site_goes_through_the_seam():
    """No module-scope import of Google's client libraries is left in the two
    callers: a new one would be paid by every reader of the catalogue."""
    import ast
    for path in ("backend/neural_mesh/agents/google_workspace_agent.py",
                 "backend/context_intelligence/automation/google_docs_api.py",
                 "backend/neural_mesh/knowledge/shared_knowledge_graph.py",
                 "backend/neural_mesh/knowledge/semantic_memory.py"):
        tree = ast.parse((ROOT / path).read_text())
        top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom, ast.Try))]
        names = []
        for node in top:
            for inner in ast.walk(node):
                if isinstance(inner, ast.Import):
                    names += [a.name for a in inner.names]
                elif isinstance(inner, ast.ImportFrom) and inner.module and not inner.level:
                    names.append(inner.module)
        heavy = [n for n in names if n.split(".")[0] in {"googleapiclient", "google_auth_oauthlib", "gspread",
                                                         libraries.EMBEDDER, libraries.VECTOR_DB, libraries.GRAPH}
                 or n.startswith(("google.oauth2", "google.auth"))]
        assert heavy == [], (path, heavy)


# ------------------------------------------------------------------ the call sites, against stand-in libraries
class Creds:
    def __init__(self, *, valid=True, expired=False, refresh_token="r", scopes=None):
        from backend.neural_mesh.agents.google_workspace_agent import GOOGLE_WORKSPACE_SCOPES
        self.valid, self.expired, self.refresh_token = valid, expired, refresh_token
        self.scopes = list(GOOGLE_WORKSPACE_SCOPES if scopes is None else scopes)
        self.granted_scopes, self.expiry, self.refreshed = self.scopes, None, []

    def refresh(self, request):
        self.refreshed.append(request)
        self.valid, self.expired = True, False

    def to_json(self):
        return "{}"


def fake_google(creds=None, flow_creds=None):
    seen = {"built": [], "loaded": [], "flows": []}
    lib = types.SimpleNamespace(
        credentials=types.SimpleNamespace(Credentials=types.SimpleNamespace(
            from_authorized_user_file=lambda path, scopes: seen["loaded"].append(path) or creds)),
        requests=types.SimpleNamespace(Request=lambda: "request"),
        flow=types.SimpleNamespace(InstalledAppFlow=types.SimpleNamespace(
            from_client_secrets_file=lambda path, scopes: seen["flows"].append(path) or types.SimpleNamespace(
                run_local_server=lambda port: flow_creds))),
        discovery=types.SimpleNamespace(build=lambda name, version, credentials: seen["built"].append(
            (name, version)) or f"{name}:{version}"),
        exceptions=types.SimpleNamespace(RefreshError=type("RefreshError", (Exception,), {})),
        errors=types.SimpleNamespace(HttpError=type("HttpError", (Exception,), {})))
    return lib, seen


def workspace_client(monkeypatch, tmp_path, lib):
    from backend.neural_mesh.agents import google_workspace_agent as gwa
    monkeypatch.setattr(gwa, "GOOGLE_API_AVAILABLE", True)
    monkeypatch.setattr(gwa.google_api, "libs", lambda: lib)
    config = gwa.GoogleWorkspaceConfig()
    config.token_path, config.credentials_path = str(tmp_path / "token.json"), str(tmp_path / "creds.json")
    return gwa, gwa.GoogleWorkspaceClient(config)


SERVICES = [("gmail", "v1"), ("calendar", "v3"), ("people", "v1")]


def test_the_workspace_client_loads_its_token_and_builds_its_services_through_the_seam(monkeypatch, tmp_path):
    creds = Creds()
    lib, seen = fake_google(creds)
    gwa, client = workspace_client(monkeypatch, tmp_path, lib)
    (tmp_path / "token.json").write_text("{}")
    assert client._authenticate_sync() is True
    assert seen["loaded"] == [str(tmp_path / "token.json")] and seen["built"] == SERVICES
    assert (client._gmail_service, client._calendar_service, client._people_service) == ("gmail:v1", "calendar:v3",
                                                                                          "people:v1")


def test_the_workspace_client_refreshes_an_expired_token_with_googles_request(monkeypatch, tmp_path):
    creds = Creds(valid=False, expired=True)
    lib, seen = fake_google(creds)
    gwa, client = workspace_client(monkeypatch, tmp_path, lib)
    (tmp_path / "token.json").write_text("{}")
    monkeypatch.setattr(client, "_persist_credentials_sync", lambda **kw: True)
    assert client._authenticate_sync() is True and creds.refreshed == ["request"] and seen["built"] == SERVICES


def test_the_workspace_client_runs_googles_oauth_flow_with_no_token(monkeypatch, tmp_path):
    lib, seen = fake_google(flow_creds=Creds())
    gwa, client = workspace_client(monkeypatch, tmp_path, lib)
    (tmp_path / "creds.json").write_text("{}")
    monkeypatch.setattr(client, "_persist_credentials_sync", lambda **kw: True)
    assert client._authenticate_sync(interactive=True) is True
    assert seen["flows"] == [str(tmp_path / "creds.json")] and seen["built"] == SERVICES


def test_the_workspace_client_rebuilds_its_services_off_the_loop(monkeypatch, tmp_path):
    lib, seen = fake_google()
    gwa, client = workspace_client(monkeypatch, tmp_path, lib)
    client._creds = Creds()
    asyncio.run(client._rebuild_services())
    assert seen["built"] == SERVICES and client._people_service == "people:v1"


def test_the_workspace_clients_refresh_in_flight_uses_googles_request(monkeypatch, tmp_path):
    creds = Creds(valid=False, expired=True)
    lib, _ = fake_google(creds)
    gwa, client = workspace_client(monkeypatch, tmp_path, lib)
    client._creds = creds
    monkeypatch.setattr(client, "_load_credentials_from_disk_sync", lambda **kw: False)
    monkeypatch.setattr(client, "_persist_credentials_sync", lambda **kw: True)
    monkeypatch.setattr(client, "_rebuild_services", lambda: asyncio.sleep(0))
    assert asyncio.run(client._refresh_token()) is True and creds.refreshed == ["request"]


def test_a_refresh_error_with_no_known_wording_is_still_permanent(monkeypatch):
    from backend.neural_mesh.agents import google_workspace_agent as gwa

    class Refresh(Exception):
        pass
    monkeypatch.setattr(google_api, "refresh_error", lambda: Refresh)
    client = gwa.GoogleWorkspaceClient.__new__(gwa.GoogleWorkspaceClient)
    assert client._is_permanent_auth_failure(Refresh("something new"))
    assert not client._is_permanent_auth_failure(RuntimeError("something new"))


@pytest.mark.parametrize("own_creds", [True, False])
@pytest.mark.parametrize("mode", ["read", "write"])
def test_sheets_are_read_and_written_through_the_seam(monkeypatch, own_creds, mode):
    from backend.neural_mesh.agents import google_workspace_agent as gwa
    authorized, service = [], []

    class Sheet:
        def get(self, cell_range):
            return [["a", "b"], ["1", "2"]]

        def get_all_values(self):
            return [["a", "b"], ["1", "2"]]

        def update(self, *a, **k):
            return {"updatedCells": 2}

        def append_rows(self, values):
            return {"updates": {"updatedCells": 2}}

        title = "Sheet1"
    book = types.SimpleNamespace(sheet1=Sheet(), worksheet=lambda name: Sheet(), title="Book")
    sheets = types.SimpleNamespace(
        gspread=types.SimpleNamespace(authorize=lambda creds: authorized.append(creds) or types.SimpleNamespace(
            open_by_key=lambda key: book)),
        service_account=types.SimpleNamespace(Credentials=types.SimpleNamespace(
            from_service_account_file=lambda path, scopes: service.append(scopes) or "service-creds")))
    monkeypatch.setattr(gwa.google_api, "sheets", lambda: sheets)
    agent = gwa.GoogleWorkspaceAgent.__new__(gwa.GoogleWorkspaceAgent)
    agent._client = types.SimpleNamespace(_creds="oauth-creds") if own_creds else None
    if mode == "read":
        agent._read_sheet_sync("id", None, "A1:B2", True)
    else:
        agent._write_sheet_sync("id", None, "A1", [["x"]], "append")
    assert authorized == (["oauth-creds"] if own_creds else ["service-creds"])
    assert (service == []) == own_creds


@pytest.mark.parametrize("mode", ["read", "write"])
def test_sheets_are_tried_only_where_gspread_is_installed(monkeypatch, mode):
    from backend.neural_mesh.agents import google_workspace_agent as gwa
    tried = []
    agent = gwa.GoogleWorkspaceAgent.__new__(gwa.GoogleWorkspaceAgent)
    agent._client = None
    monkeypatch.setattr(agent, "_read_sheet_sync", lambda *a: tried.append("gspread") or {"values": []}, raising=False)
    monkeypatch.setattr(agent, "_write_sheet_sync", lambda *a: tried.append("gspread") or {}, raising=False)
    payload = {"spreadsheet_id": "id", "values": [["x"]]}
    handler = agent._read_spreadsheet if mode == "read" else agent._write_spreadsheet
    for available in (False, True):
        tried.clear()
        monkeypatch.setattr(gwa, "GOOGLE_SHEETS_AVAILABLE", available)
        try:
            asyncio.run(handler(payload))
        except Exception:  # noqa: BLE001 -- later tiers are not stood in for; only the first is asked about
            pass
        assert ("gspread" in tried) == available


def _reload_with(monkeypatch, module_name, *, api, sheets=True):
    """*module_name* executed again with Google reported (un)available; what it
    said was missing is returned. Restored by the caller's reload."""
    said = []
    monkeypatch.setattr(google_api, "AVAILABLE", api)
    monkeypatch.setattr(google_api, "SHEETS_AVAILABLE", sheets)
    monkeypatch.setattr(od, "note_missing", lambda *a, **k: said.append((a, k)))
    return importlib.reload(importlib.import_module(module_name)), said


@pytest.mark.parametrize("module_name, feature", [
    ("backend.neural_mesh.agents.google_workspace_agent", "Gmail / Google Calendar / Workspace"),
    ("backend.context_intelligence.automation.google_docs_api", "Google Docs")])
def test_a_missing_google_library_is_said_once_with_what_to_install(monkeypatch, module_name, feature):
    try:
        module, said = _reload_with(monkeypatch, module_name, api=False, sheets=False)
        assert module.GOOGLE_API_AVAILABLE is False
        assert said == [(("google-api-python-client", feature), {"install": google_api.INSTALL})]
        if hasattr(module, "GOOGLE_SHEETS_AVAILABLE"):
            assert module.GOOGLE_SHEETS_AVAILABLE is False
        module, said = _reload_with(monkeypatch, module_name, api=True)
        assert module.GOOGLE_API_AVAILABLE is True and said == []
    finally:
        monkeypatch.undo()
        importlib.reload(importlib.import_module(module_name))


def test_the_docs_client_refreshes_or_runs_the_oauth_flow_and_builds_docs_v1_and_drive_v3(monkeypatch, tmp_path):
    from backend.context_intelligence.automation import google_docs_api as gda
    for token_creds, flow in ((Creds(valid=False, expired=True), None), (None, Creds())):
        lib, seen = fake_google(token_creds, flow_creds=flow)
        monkeypatch.setattr(gda.google_api, "libs", lambda lib=lib: lib)
        monkeypatch.setattr(gda, "GOOGLE_API_AVAILABLE", True)
        monkeypatch.setattr(gda.asyncio, "to_thread", lambda fn, *a: asyncio.sleep(0, fn(*a)))
        token = tmp_path / ("t.json" if token_creds is not None else "absent" / Path("t.json"))
        if token_creds is not None:
            token.write_text("{}")
        (tmp_path / "c.json").write_text("{}")
        client = gda.GoogleDocsClient(credentials_path=str(tmp_path / "c.json"), token_path=str(token))
        assert asyncio.run(client.authenticate()) is True
        assert seen["built"] == [("docs", "v1"), ("drive", "v3")]
        if token_creds is not None:
            assert token_creds.refreshed == ["request"] and seen["flows"] == []
        else:
            assert seen["flows"] == [str(tmp_path / "c.json")]


# ------------------------------------------------------------------ the names are the real ones
def test_every_name_the_seams_give_is_installed_here_with_what_callers_use():
    import importlib.util
    for name in (libraries.EMBEDDER, libraries.VECTOR_DB, libraries.GRAPH):
        assert importlib.util.find_spec(name) is not None, name
    def here(names):
        try:
            return all(importlib.util.find_spec(n) is not None for n in names)
        except ModuleNotFoundError:
            return False
    client_here, sheets_here = here(google_api.MODULES.values()), here(google_api.SHEETS_MODULES.values())
    assert google_api.AVAILABLE == client_here and google_api.SHEETS_AVAILABLE == sheets_here
    if not (client_here and sheets_here):
        pytest.skip("Google's libraries are not installed here")
    for package in google_api.PACKAGES + google_api.SHEETS_PACKAGES:
        assert any(m == package or m.startswith(package + ".")
                   for m in list(google_api.MODULES.values()) + list(google_api.SHEETS_MODULES.values())), package
    google_api.reset_for_tests()
    lib, sheets = google_api.libs(), google_api.sheets()
    assert callable(lib.credentials.Credentials.from_authorized_user_file) and callable(lib.requests.Request)
    assert callable(lib.flow.InstalledAppFlow.from_client_secrets_file) and callable(lib.discovery.build)
    assert issubclass(google_api.refresh_error(), Exception) and google_api.refresh_error() is not google_api._NeverRaised
    assert issubclass(google_api.http_error(), Exception) and google_api.http_error() is not google_api._NeverRaised
    assert callable(sheets.gspread.authorize) and callable(sheets.service_account.Credentials.from_service_account_file)
    graph = libraries.graph()
    assert graph is not None and callable(graph.DiGraph)


def test_semantic_memory_with_no_provider_given_chooses_by_what_is_installed(monkeypatch, tmp_path):
    from backend.neural_mesh.knowledge import semantic_memory as sm
    said = []
    monkeypatch.setattr(od, "note_missing", lambda *a, **k: said.append(a[0]))
    monkeypatch.setattr(sm.libraries, "vector_db", lambda: (types.SimpleNamespace(PersistentClient=lambda **kw: (
        types.SimpleNamespace(get_or_create_collection=lambda **k: types.SimpleNamespace(count=lambda: 0)))),
        lambda **kw: kw))
    monkeypatch.setattr(sm.asyncio, "to_thread", lambda fn, *a: asyncio.sleep(0, fn(*a)))
    for installed in (False, True):
        monkeypatch.setattr(sm.libraries, "installed", lambda name, i=installed: i)
        memory = sm.SemanticMemory(persist_directory=str(tmp_path / f"p{installed}"))

        async def go():
            await memory.initialize()
            kind, version = type(memory._embedding_provider), memory._stats.chromadb_version
            await memory.close()
            return kind, version
        kind, version = asyncio.run(go())
        if installed:
            assert kind is sm.SentenceTransformerProvider and version == "unknown"   # the module said no version
        else:
            assert kind is sm.MockEmbeddingProvider and "sentence-transformers" in said

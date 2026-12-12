"""Google Cloud credentials and project without starting ``gcloud``.

The second live capture (2026-12-06) saw eight ``gcloud`` processes in the
first 25 s of boot. None asked Google anything: each read the project from
gcloud's local config -- three from the kernel's ``gcloud config get-value
project``, five from ``google.auth.default()`` inside Google clients built
without credentials (a user login names no project, so google-auth asks gcloud,
on every call). ``backend/core/gcp_auth`` reads those files instead; every
client and project lookup goes through it.

Every test here runs against a temporary gcloud folder (``CLOUDSDK_CONFIG``),
never this machine's own, and refuses any process start.
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
from pathlib import Path

import pytest

from backend.core import gcp_auth

REPO = Path(__file__).resolve().parents[2]
_PROJECT_ENV = ("GOOGLE_CLOUD_PROJECT", "GCLOUD_PROJECT", "CLOUDSDK_CORE_PROJECT", "GCP_PROJECT",
                "GCP_PROJECT_ID", "CLOUDSDK_ACTIVE_CONFIG_NAME", "GOOGLE_APPLICATION_CREDENTIALS")
_USER_LOGIN = {"type": "authorized_user", "client_id": "id.apps.googleusercontent.com",
               "client_secret": "not-a-secret", "refresh_token": "not-a-token"}


@pytest.fixture
def gcloud(tmp_path, monkeypatch):
    """A gcloud folder of our own, and no process may start."""
    for name in _PROJECT_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(tmp_path))

    def refuse(*a, **k):
        raise AssertionError(f"a process was started: {a[:1]}")
    monkeypatch.setattr(subprocess, "Popen", refuse)
    return tmp_path


def _configure(folder: Path, name: str, project: str) -> None:
    (folder / "configurations").mkdir(exist_ok=True)
    (folder / "configurations" / f"config_{name}").write_text(f"[core]\naccount = a@b\nproject = {project}\n")


def test_the_project_comes_from_the_active_configuration_file(gcloud):
    _configure(gcloud, "default", "from-default")
    _configure(gcloud, "work", "from-work")
    assert gcp_auth.project_id() == "from-default"                       # no active_config: "default"
    (gcloud / "active_config").write_text("work\n")
    assert gcp_auth.project_id() == "from-work"                          # the active one, as gcloud reads it
    os.environ["CLOUDSDK_ACTIVE_CONFIG_NAME"] = "default"
    assert gcp_auth.project_id() == "from-default"                       # gcloud's own override


@pytest.mark.parametrize("name", ["GOOGLE_CLOUD_PROJECT", "GCLOUD_PROJECT", "CLOUDSDK_CORE_PROJECT",
                                  "GCP_PROJECT", "GCP_PROJECT_ID"])
def test_a_declared_project_wins_over_the_file(gcloud, monkeypatch, name):
    _configure(gcloud, "default", "from-file")
    monkeypatch.setenv(name, " declared ")
    assert gcp_auth.project_id() == "declared"


def test_google_names_win_over_this_repos(gcloud, monkeypatch):
    monkeypatch.setenv("GCP_PROJECT_ID", "ours")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "googles")
    assert gcp_auth.project_id() == "googles"


@pytest.mark.parametrize("content", [None, "", "[core]\naccount = a@b\n", "not an ini file", "[core\nproject=x"])
def test_no_project_anywhere_is_none(gcloud, content):
    if content is not None:
        (gcloud / "configurations").mkdir()
        (gcloud / "configurations" / "config_default").write_text(content)
    assert gcp_auth.project_id() is None


def test_the_config_folder_is_gclouds_on_each_platform(monkeypatch):
    assert gcp_auth.config_dir({"CLOUDSDK_CONFIG": "/x/g"}) == "/x/g"
    monkeypatch.setattr(gcp_auth.os, "name", "nt")
    found = [gcp_auth.config_dir({"APPDATA": "R"}), gcp_auth.config_dir({})]
    monkeypatch.undo()
    assert found[0] == os.path.join("R", "gcloud")
    assert found[1] == os.path.join("C:", "\\", "gcloud")
    assert gcp_auth.config_dir({}) == os.path.join(os.path.expanduser("~"), ".config", "gcloud")


def test_a_user_login_loads_from_its_file_and_takes_the_configured_project(gcloud):
    _configure(gcloud, "default", "from-file")
    (gcloud / "application_default_credentials.json").write_text(json.dumps(_USER_LOGIN))
    creds, project = gcp_auth.credentials()
    assert type(creds).__name__ == "Credentials" and project == "from-file"


def test_the_declared_credentials_file_wins(gcloud, monkeypatch, tmp_path):
    (gcloud / "application_default_credentials.json").write_text("{}")   # would not load
    declared = tmp_path / "declared.json"
    declared.write_text(json.dumps(_USER_LOGIN))
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(declared))
    monkeypatch.setenv("GCP_PROJECT_ID", "p")
    assert gcp_auth.credentials_file() == str(declared)
    assert gcp_auth.credentials()[1] == "p"


def test_a_client_gets_the_files_credentials_and_keeps_its_options(gcloud):
    (gcloud / "application_default_credentials.json").write_text(json.dumps(_USER_LOGIN))
    made = gcp_auth.client(lambda **kw: kw, transport="rest")
    assert type(made["credentials"]).__name__ == "Credentials" and made["transport"] == "rest"
    assert gcp_auth.client(lambda **kw: kw, credentials="mine") == {"credentials": "mine"}


def test_with_no_credentials_file_the_client_is_built_as_before(gcloud):
    assert gcp_auth.credentials_file() is None
    assert gcp_auth.client(lambda **kw: kw) == {}                         # google-auth finds GCE/none itself


def test_google_auth_with_no_file_never_asks_gcloud(gcloud, monkeypatch):
    import google.auth
    import google.auth._default as found
    monkeypatch.setattr(found, "_get_gce_credentials", lambda *a, **k: (None, None))
    with pytest.raises(google.auth.exceptions.DefaultCredentialsError):
        gcp_auth.credentials()                                           # Popen refuses: none was started


def test_the_kernels_project_lookup_reads_the_file(gcloud):
    import unified_supervisor
    _configure(gcloud, "default", "kernel-project")
    assert unified_supervisor._detect_gcp_project() == "kernel-project"


# -- the guard: every Google client and project lookup goes through gcp_auth ------------------------------

_SOURCES = ["unified_supervisor.py", *sorted(str(p.relative_to(REPO)) for p in (REPO / "backend").rglob("*.py"))]


def _google_modules(tree: ast.AST) -> set:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("google.cloud"):
            names.update(a.asname or a.name for a in node.names)
    return names


def _bare_clients(tree: ast.AST):
    modules = _google_modules(tree)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Attribute) and node.attr.endswith("Client")
                and isinstance(node.value, ast.Name) and node.value.id in modules):
            continue
        up = parents.get(node)
        if not isinstance(up, ast.Call):
            continue                                                       # a type alias, a key-file builder
        if up.func is node and not any(k.arg == "credentials" for k in up.keywords):
            yield node.lineno                                              # built bare
        elif node in up.args and not _through_seam(up):
            yield node.lineno                                              # handed to something that builds it bare


def _through_seam(call: ast.Call) -> bool:
    func = call.func
    named = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if named == "client":
        return True
    return named == "to_thread" and bool(call.args) and _through_seam_name(call.args[0])


def _through_seam_name(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "client"


def _gcloud_lookups(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "default" \
                and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "auth":
            yield node.lineno                                              # google.auth.default(...)
        if isinstance(node, ast.List) and [getattr(e, "value", None) for e in node.elts[:3]] == \
                ["gcloud", "config", "get-value"] and getattr(node.elts[3], "value", None) == "project":
            yield node.lineno


def test_every_google_client_and_project_lookup_goes_through_gcp_auth():
    found = []
    for rel in _SOURCES:
        if rel == "backend/core/gcp_auth.py":
            continue
        try:
            text = (REPO / rel).read_text(encoding="utf-8")
            if "google" not in text and "gcloud" not in text:
                continue                                                   # cannot build a client or ask gcloud
            tree = ast.parse(text)
        except (SyntaxError, UnicodeDecodeError):
            continue
        found += [f"{rel}:{line} client" for line in _bare_clients(tree)]
        found += [f"{rel}:{line} project from gcloud" for line in _gcloud_lookups(tree)]
    assert found == [], "build Google clients with gcp_auth.client and read the project with gcp_auth.project_id:\n" \
        + "\n".join(found)


@pytest.mark.parametrize("source, bad", [
    ("from google.cloud import compute_v1\nc = compute_v1.InstancesClient()\n", True),
    ("from google.cloud import compute_v1\nimport asyncio\nasyncio.to_thread(compute_v1.ZonesClient)\n", True),
    ("from google.cloud import storage\nc = storage.Client()\n", True),
    ("import google.auth\nc, p = google.auth.default()\n", True),
    ("import subprocess\nsubprocess.run(['gcloud', 'config', 'get-value', 'project'])\n", True),
    ("from google.cloud import compute_v1\nc = gcp_auth.client(compute_v1.InstancesClient)\n", False),
    ("from google.cloud import compute_v1\nimport asyncio\nasyncio.to_thread(_gcp_auth.client, compute_v1.ZonesClient)\n", False),
    ("from google.cloud import compute_v1\nc = compute_v1.InstancesClient(credentials=k)\n", False),
    ("from google.cloud import compute_v1\nc = compute_v1.InstancesClient.from_service_account_file('k')\n", False),
    ("from google.cloud import compute_v1\nAlias = compute_v1.InstancesClient\n", False),
    ("from google.cloud import compute_v1\nwrap(compute_v1.InstancesClient)\n", True),
])
def test_the_guard_sees_each_shape(source, bad):
    tree = ast.parse(source)
    assert bool(list(_bare_clients(tree)) + list(_gcloud_lookups(tree))) is bad

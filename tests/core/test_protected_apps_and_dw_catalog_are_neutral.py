"""What JARVIS never reads from an app, and what a DoubleWord model costs, are answered outside O+V.

Ferrari PR2-2c (reports/ferrari-pr2-audit-2026-11-25.md §4; operator's
decisions 2026-11-26). The desktop engine asked O+V for two things:

* whether an app is protected -- the vision sensor's denylist plus the
  user's ``forbidden_app`` memories, which reached the engine only through a
  provider O+V's preference store registers, and the assistant's own process
  never builds that store: the engine never saw the user's entries. Now
  ``protected_apps`` answers, from the fixed denylist, the store's FILES
  (``preference_files``, the store's own format) and any live provider;
* a model's price -- O+V's catalogue snapshot. Now ``dw_catalog_file``, the
  cached file's one reader, which O+V's snapshot type reads through.
"""
from __future__ import annotations

import ast
import json
import logging
import os
import time
from pathlib import Path

import pytest

from backend.core import dw_catalog_file, preference_files, protected_apps

REPO = Path(__file__).resolve().parents[2]
NEUTRAL = ("backend/core/protected_apps.py", "backend/core/preference_files.py", "backend/core/dw_catalog_file.py")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A developer workspace of the test's own, and nothing cached or registered."""
    monkeypatch.setenv("JARVIS_OV_STATE_DIR", str(tmp_path / "ws"))
    preference_files.reset_for_tests()
    protected_apps.register_provider(None)
    yield tmp_path / "ws"
    preference_files.reset_for_tests()
    protected_apps.register_provider(None)


def memory(folder: Path, name: str, kind: str, apps=(), *, body="x") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.md"
    listed = ", ".join(f'"{a}"' for a in apps)
    path.write_text(f"---\nid: {name}\ntype: {kind}\nname: {name}\ndescription: d\napps: [{listed}]\n---\n{body}\n")
    return path


# ------------------------------------------------------------------ neutral
@pytest.mark.parametrize("rel", NEUTRAL)
def test_the_neutral_modules_import_nothing_from_o_v(rel):
    found = []
    for node in ast.walk(ast.parse((REPO / rel).read_text(encoding="utf-8"))):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
            [node.module or ""] if isinstance(node, ast.ImportFrom) else []
        found += [n for n in names if n.startswith(("backend.core.ouroboros", "core.ouroboros")) or "ouroboros" in n]
    assert found == []


@pytest.mark.parametrize("rel", ["backend/core/desktop_truth.py", "backend/core/ambient_context.py",
                                 "backend/core/ghost_watch.py"])
def test_the_engine_asks_the_neutral_modules_not_o_v(rel):
    text = (REPO / rel).read_text(encoding="utf-8")
    assert "vision_sensor" not in "".join(
        ast.unparse(n) for n in ast.walk(ast.parse(text)) if isinstance(n, (ast.Import, ast.ImportFrom)))
    assert "dw_catalog_client" not in "".join(
        ast.unparse(n) for n in ast.walk(ast.parse(text)) if isinstance(n, (ast.Import, ast.ImportFrom)))


def test_the_neutral_modules_are_protected_where_they_live():
    from backend.core.ouroboros.governance import protected_zones as pz
    for rel in ("backend/core/protected_apps.py", "backend/core/preference_files.py"):
        found = pz.zone_of(rel, REPO)
        assert found is not None and found.zone == "privacy_and_runtime_safety", rel


# ------------------------------------------------------------------ one answer
def test_o_v_and_the_engine_share_one_denylist_and_one_answer():
    for rel in (
        "backend/core/ambient_context.py",
        "backend/core/desktop_truth.py",
        "backend/core/ouroboros/governance/user_preference_memory.py",
    ):
        imports = "".join(
            ast.unparse(n)
            for n in ast.walk(ast.parse((REPO / rel).read_text(encoding="utf-8")))
            if isinstance(n, (ast.Import, ast.ImportFrom))
        )
        assert "backend.core.protected_apps" in imports or "from backend.core import protected_apps" in imports, rel


@pytest.mark.parametrize("app, protected", [("com.apple.mail", True), ("  COM.1Password.MAC ", True),
                                            ("com.apple.Notes", False), ("", False), (None, False)])
def test_the_fixed_denylist_is_case_and_space_tolerant(workspace, app, protected):
    assert protected_apps.on_denylist(app) is protected and protected_apps.is_protected_app(app) is protected


def test_the_users_forbidden_apps_are_read_from_the_stores_files_where_no_store_runs(workspace):
    folder = preference_files.folder()
    assert folder == workspace / preference_files.FOLDER
    memory(folder, "no_banking", preference_files.FORBIDDEN_APP, ["Com.Bank.App", "com.other.app"])
    memory(folder, "a_feedback", "feedback", ["com.notes.app"])
    (folder / preference_files.INDEX).write_text("---\ntype: forbidden_app\napps: [com.index.app]\n---\n")
    assert protected_apps.is_protected_app("com.bank.app") and protected_apps.forbidden_by_user(" COM.OTHER.APP ")
    assert not protected_apps.is_protected_app("com.notes.app")      # another type
    assert not protected_apps.is_protected_app("com.index.app")      # the index is not a memory
    assert not protected_apps.forbidden_by_user("")


def test_an_edit_or_a_new_memory_is_seen_and_an_unchanged_folder_is_not_read_again(workspace, monkeypatch):
    folder = preference_files.folder()
    path = memory(folder, "m", preference_files.FORBIDDEN_APP, ["com.a.app"])
    assert preference_files.forbidden_apps() == {"com.a.app"}
    reads = []
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: reads.append(self.name) or real(self, *a, **k))
    assert preference_files.forbidden_apps() == {"com.a.app"} and reads == []
    memory(folder, "m", preference_files.FORBIDDEN_APP, ["com.a.app", "com.b.app"])
    os.utime(path, ns=(time.time_ns(), time.time_ns() + 10_000_000))
    assert preference_files.forbidden_apps() == {"com.a.app", "com.b.app"}
    memory(folder, "n", preference_files.FORBIDDEN_APP, ["com.c.app"])
    assert "com.c.app" in preference_files.forbidden_apps()
    path.unlink()
    assert preference_files.forbidden_apps() == {"com.c.app"}


def test_a_bad_memory_file_is_skipped_and_said_never_hiding_the_others(workspace, caplog):
    folder = preference_files.folder()
    memory(folder, "good", preference_files.FORBIDDEN_APP, ["com.good.app"])
    (folder / "broken.md").write_text("no frontmatter here")
    (folder / "notes.txt").write_text("---\ntype: forbidden_app\napps: [com.txt.app]\n---\n")
    caplog.set_level(logging.WARNING, logger=preference_files.logger.name)
    assert preference_files.forbidden_apps() == {"com.good.app"}
    assert any("broken.md" in r.getMessage() for r in caplog.records)


def test_no_folder_means_nothing_forbidden_by_the_user(workspace):
    assert preference_files.forbidden_apps() == frozenset() and preference_files.memory_files(workspace / "nope") == []


def test_a_live_provider_adds_and_a_broken_one_closes_nothing_the_others_close(workspace):
    protected_apps.register_provider(lambda: ["Com.Live.App"])
    assert protected_apps.is_protected_app("com.live.app")
    assert protected_apps.registered_provider() is not None

    def broken():
        raise RuntimeError("store down")
    protected_apps.register_provider(broken)
    assert not protected_apps.forbidden_by_user("com.live.app")
    assert protected_apps.is_protected_app("com.apple.mail")          # the denylist still holds
    memory(preference_files.folder(), "m", preference_files.FORBIDDEN_APP, ["com.file.app"])
    assert protected_apps.is_protected_app("com.file.app")            # and so do the files
    protected_apps.register_provider(None)
    assert protected_apps.registered_provider() is None


# ------------------------------------------------------------------ the store uses the same format and folder
def test_the_preference_store_writes_where_the_reader_reads_in_the_one_format(workspace, tmp_path):
    from backend.core.ouroboros.governance import user_preference_memory as upm
    store = upm.UserPreferenceStore(tmp_path / "repo", auto_register_protected_paths=False,
                                    auto_register_protected_apps=False)
    assert store._dir == preference_files.folder(tmp_path / "repo")
    store.add(upm.MemoryType.FORBIDDEN_APP, "Banking", "never read my bank", apps=["Com.Bank.App"])
    assert "com.bank.app" in preference_files.forbidden_apps(tmp_path / "repo")
    assert upm.MemoryType.FORBIDDEN_APP.value == preference_files.FORBIDDEN_APP
    assert upm._parse_list_value is preference_files.parse_list_value
    assert upm._parse_frontmatter_body is preference_files.parse_frontmatter_body
    assert upm._FRONTMATTER_RE is preference_files.FRONTMATTER and upm._INDEX_FILENAME == preference_files.INDEX


def test_the_default_folder_is_the_one_the_store_always_used(monkeypatch, tmp_path):
    monkeypatch.delenv("JARVIS_OV_STATE_DIR", raising=False)
    assert preference_files.folder(tmp_path) == tmp_path / ".jarvis" / "user_preferences"


def test_the_stores_hook_is_the_neutral_one(workspace):
    from backend.core.ouroboros.governance import user_preference_memory as upm

    def provider():
        return ["com.hook.app"]
    upm.register_protected_app_provider(provider)
    assert protected_apps.registered_provider() is provider and upm.get_protected_app_provider() is provider
    assert protected_apps.is_protected_app("com.hook.app")
    upm.register_protected_app_provider(None)
    assert upm.get_protected_app_provider() is None


@pytest.mark.parametrize("raw, parsed", [("[a, b]", ["a", "b"]), ('["a b", "c,d", e]', ["a b", "c,d", "e"]),
                                         ("a, b", ["a", "b"]), ("", []), ("[]", []), ("[ , a]", ["a"])])
def test_list_values_parse_as_the_store_always_did(raw, parsed):
    assert preference_files.parse_list_value(raw) == parsed


def test_frontmatter_values_parse_quoted_commented_and_bare():
    body = 'id: x\n# a comment\n\nname: "say \\"hi\\""\nnot a pair\nk:  v  '
    assert preference_files.parse_frontmatter_body(body) == {"id": "x", "name": 'say "hi"', "k": "v"}
    assert preference_files.header_of("no frontmatter") is None
    assert preference_files.header_of("---\ntype: user\n---\nbody") == {"type": "user"}


# ------------------------------------------------------------------ the DW catalogue file
@pytest.fixture
def catalog(tmp_path, monkeypatch):
    path = tmp_path / "dw.json"
    monkeypatch.setenv(dw_catalog_file.PATH_ENV, str(path))
    return path


def write_catalog(path, models, version=dw_catalog_file.SCHEMA_VERSION):
    path.write_text(json.dumps({"schema_version": version, "fetched_at_unix": 1.0, "models": models}))


def test_the_catalogue_is_where_its_variable_or_the_workspace_says(monkeypatch, tmp_path):
    monkeypatch.setenv(dw_catalog_file.PATH_ENV, str(tmp_path / "x.json"))
    assert dw_catalog_file.cache_path() == tmp_path / "x.json"
    monkeypatch.setenv(dw_catalog_file.PATH_ENV, "  ")
    monkeypatch.setenv("JARVIS_OV_STATE_DIR", str(tmp_path / "ws"))
    assert dw_catalog_file.cache_path() == tmp_path / "ws" / dw_catalog_file.FILENAME
    from backend.core.ouroboros.governance import dw_catalog_client as dcc
    assert dcc._cache_path() == dw_catalog_file.cache_path()


def test_a_models_prices_are_read_and_anything_else_is_none(catalog):
    write_catalog(catalog, [{"model_id": "m1", "pricing_in_per_m_usd": 0.3, "pricing_out_per_m_usd": "1.5"},
                            {"model_id": "m2", "pricing_in_per_m_usd": None, "pricing_out_per_m_usd": "x"},
                            "not a record"])
    assert dw_catalog_file.model_prices("m1") == (0.3, 1.5)
    assert dw_catalog_file.model_prices("m2") == (None, None)
    assert dw_catalog_file.model_prices("absent") == (None, None)


@pytest.mark.parametrize("text", ["not json", "[1, 2]", '{"schema_version": "dw_catalog.0", "models": []}', None])
def test_a_snapshot_that_is_not_this_schema_is_a_miss(text):
    assert dw_catalog_file.payload(text) is None


def test_no_catalogue_or_no_models_list_is_no_price(catalog):
    assert dw_catalog_file.read() is None and dw_catalog_file.model_prices("m1") == (None, None)
    catalog.write_text(json.dumps({"schema_version": dw_catalog_file.SCHEMA_VERSION, "models": {"m1": 1}}))
    assert dw_catalog_file.model_prices("m1") == (None, None)


def test_o_v_s_snapshot_reads_and_writes_the_one_format(catalog):
    from backend.core.ouroboros.governance import dw_catalog_client as dcc
    assert dcc.CATALOG_SCHEMA_VERSION == dw_catalog_file.SCHEMA_VERSION
    write_catalog(catalog, [{"model_id": "m1", "family": "f", "parameter_count_b": 35.0, "context_window": 8192,
                             "pricing_in_per_m_usd": 0.3, "pricing_out_per_m_usd": 1.5,
                             "supports_streaming": True, "raw_metadata_json": "{}"}])
    snapshot = dcc.load_cached_snapshot()
    assert snapshot is not None and snapshot.models[0].pricing_in_per_m_usd == 0.3
    assert dw_catalog_file.payload(snapshot.to_json()) is not None       # what it writes, the reader reads
    write_catalog(catalog, [], version="dw_catalog.0")
    assert dcc.load_cached_snapshot() is None


def test_what_a_look_cost_comes_from_the_catalogue_file(catalog):
    from types import SimpleNamespace
    from backend.core import ghost_watch
    write_catalog(catalog, [{"model_id": "m1", "pricing_in_per_m_usd": 2.0, "pricing_out_per_m_usd": 10.0}])
    answer = SimpleNamespace(model="m1", usage={"prompt_tokens": 1_000_000, "completion_tokens": 100_000})
    assert ghost_watch._price(answer) == pytest.approx(3.0)
    assert ghost_watch._price(SimpleNamespace(model="absent", usage={})) is None
    assert ghost_watch._price(SimpleNamespace(usage=None)) is None


# ------------------------------------------------------------------ edges (pinned by mutation testing)
#: Every app the fixed denylist has always protected: it may grow, never shrink.
NEVER_READ = ("com.1password.mac", "com.1password7.mac", "com.agilebits.onepassword", "com.agilebits.onepassword4",
              "com.agilebits.onepassword7", "com.bitwarden.desktop", "com.apple.keychainaccess", "com.apple.mobilesms",
              "com.apple.mail", "com.apple.mailcompose", "org.whispersystems.signal-desktop")


@pytest.mark.parametrize("app", NEVER_READ)
def test_every_app_the_denylist_has_always_protected_is_still_protected(workspace, app):
    assert protected_apps.on_denylist(app) and protected_apps.is_protected_app(app.upper())


def test_the_screen_gates_app_checks_answer_through_the_neutral_module(workspace):
    from backend.core import frame_gate
    assert protected_apps.on_denylist("com.apple.mail") is True
    assert protected_apps.on_denylist("com.apple.notes") is False
    assert protected_apps.forbidden_by_user("com.user.app") is False
    protected_apps.register_provider(lambda: ["com.user.app"])
    assert protected_apps.forbidden_by_user("com.user.app") is True
    assert frame_gate.evaluate_frame_egress(
        "vision_sensor",
        frame_gate.FrameFacts(bundle_id="com.user.app"),
    ).allowed is False


def test_a_broken_provider_answers_a_plain_no(workspace):
    def broken():
        raise RuntimeError("down")
    protected_apps.register_provider(broken)
    assert protected_apps.forbidden_by_user("com.x.app") is False


def test_a_comment_is_never_a_key_and_a_keys_spaces_are_not_part_of_it():
    body = "# note: not a key\n  type :  forbidden_app \n"
    assert preference_files.parse_frontmatter_body(body) == {"type": "forbidden_app"}


def test_a_catalogue_written_before_the_move_is_still_read_where_it_always_was(tmp_path, monkeypatch):
    """The file is a contract with what is already on disk and what hosts set:
    its schema, its variable and its name are the ones O+V always used."""
    old = tmp_path / "old.json"
    old.write_text(json.dumps({"schema_version": "dw_catalog.1", "models": [
        {"model_id": "m", "pricing_in_per_m_usd": 1.0, "pricing_out_per_m_usd": 2.0}]}))
    monkeypatch.setenv("JARVIS_DW_CATALOG_PATH", str(old))
    assert dw_catalog_file.model_prices("m") == (1.0, 2.0)
    monkeypatch.delenv("JARVIS_DW_CATALOG_PATH")
    monkeypatch.delenv("JARVIS_OV_STATE_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    assert dw_catalog_file.cache_path() == tmp_path / ".jarvis" / "dw_catalog.json"

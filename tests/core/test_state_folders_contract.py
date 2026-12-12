"""What a running JARVIS publishes for native clients, and the Swift reader of
it (JARVISKit/StateFolders.swift), agree: the same roles, variable names,
record name, schema and location. The Swift side has no rule of its own to
drift; this holds the few names it must share."""
from __future__ import annotations

import json
import re
import stat
from pathlib import Path

import pytest

from backend.core import host_platform as hp
from backend.core import state_dirs as sd

ROOT = Path(__file__).resolve().parents[2]
SWIFT = ROOT / "JARVIS-Apple" / "JARVISKit" / "Sources" / "JARVISKit" / "StateFolders.swift"


def swift() -> str:
    return SWIFT.read_text()


def test_the_swift_roles_are_the_resolvers_in_order() -> None:
    cases = re.search(r"case (config, data, cache, models, log, runtime)\b", swift())
    assert cases is not None
    assert tuple(c.strip() for c in cases.group(1).split(",")) == sd.ROLES
    # Swift names each role's variable JARVIS_<ROLE>_DIR; the resolver's table must agree.
    assert sd.ROLE_ENV == {r: f"JARVIS_{r.upper()}_DIR" for r in sd.ROLES}
    assert 'environmentKey: String { "JARVIS_\\(rawValue.uppercased())_DIR" }' in swift()


def test_the_swift_reader_looks_where_the_resolver_publishes() -> None:
    text = swift()
    assert f'publishedName = "{sd.PUBLISHED_NAME}"' in text
    assert f"publishedSchema = {sd.PUBLISHED_SCHEMA}" in text
    assert f'layoutFileKey = "{sd.LAYOUT_FILE_ENV}"' in text
    comps = re.search(r"osConfigComponents = \[([^\]]*)\]", text)
    assert comps is not None
    swift_parts = [p.strip().strip('"') for p in comps.group(1).split(",")]
    assert list(hp.os_dirs("darwin").config.relative_to(Path.home()).parts) == swift_parts


def test_publish_writes_every_folder_privately_beside_the_layout_record(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(sd.LAYOUT_FILE_ENV, str(tmp_path / "rec" / "layout.json"))
    dirs = sd.get()
    path = sd.publish(dirs)
    assert path == tmp_path / "rec" / sd.PUBLISHED_NAME == sd.published_path()
    body = json.loads(path.read_text())
    assert body["schema"] == sd.PUBLISHED_SCHEMA and body["layout"] == dirs.layout
    assert body["folders"] == {r: str(dirs.path(r)) for r in sd.ROLES}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir() if p.name.startswith(".")] == []    # no temporary left


def test_publish_replaces_the_record_whole(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(sd.LAYOUT_FILE_ENV, str(tmp_path / "layout.json"))
    (tmp_path / sd.PUBLISHED_NAME).write_text("stale and not json")
    path = sd.publish()
    assert path is not None and json.loads(path.read_text())["schema"] == sd.PUBLISHED_SCHEMA


def test_publish_that_cannot_write_returns_none_and_never_raises(tmp_path, monkeypatch) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    monkeypatch.setenv(sd.LAYOUT_FILE_ENV, str(blocker / "under" / "layout.json"))
    assert sd.publish() is None


def test_the_command_line_publishes(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv(sd.LAYOUT_FILE_ENV, str(tmp_path / "layout.json"))
    assert sd.main(["--publish"]) == 0
    assert Path(capsys.readouterr().out.strip()) == tmp_path / sd.PUBLISHED_NAME


@pytest.mark.parametrize("site", ["JARVIS-Apple/JARVISHUD/Services/SupervisorLink.swift",
                                  "JARVIS-Apple/JARVISKit/Sources/JARVISKit/Voice/AudioDaemonPresence.swift",
                                  "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/AudioDaemonConfig.swift"])
def test_native_sites_ask_state_folders_and_name_no_home_folder_of_their_own(site: str) -> None:
    text = (ROOT / site).read_text()
    assert "StateFolders.folder(" in text
    assert '".jarvis' not in text and "~/.jarvis" not in text

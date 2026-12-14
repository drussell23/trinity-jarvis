"""No host-specific path enters the code, and every one that leaves is booked.

docs/architecture/desktop_distribution.md §6.5. The counts in
``tests/host_paths_baseline.json`` only ever go down:

- **A count may not grow.** A file over its baseline, or a new file or kind,
  fails here. The fix is the code (``backend.core.state_dirs`` names every
  folder), never the baseline.
- **A count may not drop unrecorded.** A file below its baseline also fails,
  until the same change lowers the baseline (``python -m tests.host_paths
  --tighten``), so the ceiling follows every fix down and cannot be climbed
  back.

Mirrors the lower-the-ceiling discipline of
``tests/cli/test_glyph_migration_ratchet.py``, with one ceiling per file.
"""
from __future__ import annotations

from collections import Counter

import pytest

from tests import host_paths as hp


@pytest.fixture(scope="module")
def current():
    return hp.measure()


def test_no_host_path_grows_and_every_fix_lowers_the_baseline(current):
    grown, stale = hp.compare(current, hp.load_baseline())
    message = []
    if grown:
        message.append("Host-specific paths added (name the folder through backend.core.state_dirs; "
                       "the baseline is never raised):\n  " + "\n  ".join(grown))
    if stale:
        message.append("Host-specific paths removed but still booked -- lower the baseline in this change "
                       "(python -m tests.host_paths --tighten):\n  " + "\n  ".join(stale))
    assert not message, "\n\n".join(message)


def test_the_baseline_names_only_known_kinds_and_positive_counts():
    for rel, kinds in hp.load_baseline().items():
        assert set(kinds) <= set(hp.KINDS), rel
        assert all(isinstance(n, int) and n > 0 for n in kinds.values()), rel


def test_tightening_lowers_and_never_raises():
    baseline = {"a.py": {"home_jarvis": 3, "user_home": 1}, "b.sh": {"homebrew": 2}}
    current = {"a.py": {"home_jarvis": 1, "user_home": 4}, "c.py": {"team_id": 1}}
    assert hp.tightened(current, baseline) == {"a.py": {"home_jarvis": 1, "user_home": 1}}
    grown, stale = hp.compare(current, baseline)
    assert any("a.py: user_home 1 -> 4" in g for g in grown)
    assert any("c.py: team_id 0 -> 1" in g for g in grown)               # a new file is growth
    assert any("a.py: home_jarvis 3 -> 1" in s for s in stale)
    assert any("b.sh: homebrew 2 -> 0" in s for s in stale)


_SAMPLE = '''"""Prose: Path.home() / ".jarvis", ~/.jarvis and /Users/someone/ are explained here, never counted."""
import os
from pathlib import Path
A = Path.home() / ".jarvis" / "x"
B = os.path.join(os.path.expanduser("~"), ".jarvis")
C = Path("~/.jarvis/y").expanduser()
D = f"{Path.home()}/.jarvis/z"
E = Path.home().joinpath(".jarvis")
F = Path(".jarvis") / "posture.json"
G = "/Users/example/project"
H = "/opt/homebrew/bin/yabai"
I = "/usr/local/bin/thing"
def f(root):
    """/opt/homebrew in a docstring: not counted"""
    return root / ".jarvis"        # a comment naming /Users/name/ is not counted either
'''


def test_python_is_read_as_code():
    counts = hp._python_counts("backend/x.py", _SAMPLE)
    # /opt/homebrew is Homebrew's; /usr/local/bin is the OS's system prefix, its own kind.
    assert counts == Counter(home_jarvis=5, repo_jarvis=2, user_home=1, homebrew=1, system_prefix=1)


def test_o_v_keeps_its_checkout_state():
    assert hp._python_counts("backend/core/ouroboros/governance/x.py", _SAMPLE)["repo_jarvis"] == 0


def test_other_files_are_read_as_text():
    text = "DEVELOPMENT_TEAM: ABCDE12345\nDevelopmentTeam = ZYXWV98765;\npath: $HOME/.jarvis/x\nbin=/opt/homebrew/bin\n"
    assert hp._text_counts("JARVIS-Apple/project.yml", text) == Counter(team_id=2, home_jarvis=1, homebrew=1)


def test_tests_and_docs_are_out_of_scope():
    assert not hp.in_scope("tests/core/test_x.py")
    assert not hp.in_scope("docs/architecture/x.md")
    assert not hp.in_scope("backend/thing/tests/test_y.py")
    assert hp.in_scope("backend/core/x.py") and hp.in_scope("JARVIS-Apple/project.yml")


def test_only_the_resolver_may_name_the_legacy_root():
    assert set(hp.AUTHORITY) == {"backend/core/state_dirs.py"}
    assert not hp.in_scope("backend/core/state_dirs.py")


# -- the archived records: fenced by path, and kept dead --------------------------------------


def test_only_records_o_and_v_still_requires_are_fenced():
    from backend.core.ouroboros.governance import cleanup_invariants as ci
    assert set(hp.ARCHIVED_RECORDS) <= set(ci._EXPECTED_ARCHIVE_PATHS)
    for rel in hp.ARCHIVED_RECORDS:
        assert (hp.ROOT / rel).is_file(), rel
        assert not hp.in_scope(rel)
    # The fence is the two files, not the folder: anything else under archive/ is counted.
    assert hp.in_scope("archive/legacy/some_new_file.py")
    assert hp.in_scope("archive/notes.json")


def _imported_names(tree):
    import ast
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module
        elif (isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "import_module"
              and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            yield node.args[0].value


def test_nothing_outside_the_archive_imports_from_it():
    import ast
    bad = []
    for rel in hp.tracked_files():
        if not rel.endswith(".py") or rel.startswith("archive/"):
            continue
        try:
            tree = ast.parse((hp.ROOT / rel).read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, OSError, ValueError):
            continue
        bad += [f"{rel}: {name}" for name in _imported_names(tree) if name == "archive" or name.startswith("archive.")]
    assert bad == []


def test_packaging_leaves_the_archive_out():
    import tomllib
    from setuptools import find_packages
    find = tomllib.loads((hp.ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]["packages"]["find"]
    packages = find_packages(where=str(hp.ROOT / find.get("where", ["."])[0]), include=find.get("include", ["*"]),
                             exclude=find.get("exclude", ()))
    assert packages and not [p for p in packages if p == "archive" or p.startswith("archive.")]


# -- /usr/local: Homebrew's folders are never fenced; the rest only by site ---------------------


def test_homebrew_is_counted_wherever_it_is_and_cannot_be_fenced():
    """Apple silicon's prefix and Intel Homebrew's own folders under /usr/local
    are the homebrew kind -- which no SYSTEM_SITES entry subtracts from."""
    for text in ('x = "/opt/homebrew/bin/yabai"', 'x = "/usr/local/Cellar/kotlin/2/bin"',
                 'x = "/usr/local/opt/openjdk"', 'x = "/usr/local/Homebrew/bin/brew"', 'x = "/usr/local/Caskroom/a"'):
        counts = hp.count_file("backend/x.py", text)
        assert counts["homebrew"] == 1 and counts.get("system_prefix", 0) == 0, text
    assert not [s for s in hp.SYSTEM_SITES if hp._HOMEBREW.search(s.literal)]


def test_other_usr_local_paths_count_unless_their_exact_site_is_fenced():
    counts = hp.count_file("backend/x.py", 'a = "/usr/local/bin/tool"\nb = "/usr/local"\nc = "/usr/local/libexec/x"\n')
    assert counts["system_prefix"] == 3 and counts.get("homebrew", 0) == 0
    assert hp.count_file("backend/x.py", '"""Docs may say /usr/local/bin."""\n').get("system_prefix", 0) == 0
    site = hp.SYSTEM_SITES[0]
    text = (hp.ROOT / site.path).read_text(encoding="utf-8")
    assert hp.count_file(site.path, text).get("system_prefix", 0) == 0          # its site is fenced
    assert hp.count_file(site.path, text + f'\nEXTRA = "{site.literal}"\n').get("system_prefix", 0) == 1


def test_every_fenced_site_is_exactly_what_its_file_holds():
    """Self-tightening: an entry's literal occurs in its file exactly `count`
    times, read as the counts read it, so moving or deleting a fenced site
    fails until its entry changes in the same commit."""
    tracked = set(hp.tracked_files())
    seen = set()
    for site in hp.SYSTEM_SITES:
        assert site.path in tracked and hp.in_scope(site.path), site.path
        assert site.category in hp.SYSTEM_SITE_CATEGORIES, site
        assert site.why.strip() and site.count >= 1, site
        assert hp.system_prefix_tokens(site.literal) == [site.literal], site.literal
        assert (site.path, site.literal) not in seen, site
        seen.add((site.path, site.literal))
        text = (hp.ROOT / site.path).read_text(encoding="utf-8")
        assert hp.site_occurrences(site.path, text, site.literal) == site.count, site


def test_the_fenced_files_are_not_shipped_as_package_data():
    """Packaging ships Python modules only: no package data is declared and no
    MANIFEST.in adds files, so a fenced script, plist or unit never reaches a
    wheel -- and voice unlock stays out of consumer builds regardless (D8)."""
    import tomllib
    setuptools_cfg = tomllib.loads((hp.ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]
    assert not setuptools_cfg.get("package-data") and not setuptools_cfg.get("data-files")
    assert not (hp.ROOT / "MANIFEST.in").exists()
    assert {s.path for s in hp.SYSTEM_SITES if not s.path.endswith(".py")}


def test_every_workspace_recogniser_holds_exactly_its_fenced_count():
    """Self-tightening, as SYSTEM_SITES is: each recogniser's literal .jarvis
    occurs exactly its fenced number of times, so a new one or a fixed one
    fails until the entry changes, and nothing else may be fenced."""
    tracked = set(hp.tracked_files())
    for rel, (count, why) in hp.WORKSPACE_RECOGNISERS.items():
        assert rel in tracked and hp.in_scope(rel), rel
        assert why.strip() and count >= 1, rel
        text = (hp.ROOT / rel).read_text(encoding="utf-8")
        assert hp.count_file(rel, text, fenced=False)["repo_jarvis"] == count, rel
        assert hp.count_file(rel, text)["repo_jarvis"] == 0, rel
        assert hp.count_file(rel, text + '\nEXTRA = ".jarvis/x"\n')["repo_jarvis"] == 1, rel


# -- the desktop engine and O+V: fenced toward zero, and O+V never imports the hands ---------------


_ENGINE_SAMPLE = '''"""Prose naming backend.core.ouroboros.governance.paid_lanes is never counted."""
import backend.core.ouroboros.governance.paid_lanes
from backend.core.ouroboros.governance.paid_lanes import paid_lane_allowed
from core.ouroboros.governance import provider_topology
from .ouroboros.governance import dw_catalog_client
from ..core.ouroboros import governance
import importlib
MODULE = "backend.core.ouroboros.governance.vision_sensor"
LOG = "ouroboros is a word, not a module"
from backend.core import policy_file
'''


def test_the_engine_reaching_o_v_is_counted_in_every_form_but_prose():
    counts = hp.count_file("backend/core/ghost_x.py", _ENGINE_SAMPLE, fenced=False, engine=frozenset())
    assert counts["engine_ov_import"] == 6       # 2 absolute, core.*, 2 relative, 1 module named in code
    assert hp.count_file("backend/core/not_engine.py", _ENGINE_SAMPLE, engine=frozenset()).get("engine_ov_import", 0) == 0
    assert hp.count_file("backend/core/ghost_x.py", "import os\n", engine=frozenset()) == Counter()


_OV_SAMPLE = '''"""Prose: from backend.vision import black_box is never counted."""
from backend.vision import black_box
from backend.vision.ocr_adapter import read
import vision.screen_vision
from .....vision import cross_space_context
from backend.core import policy_file
from backend.core.adaptive_poll import until
from backend.core import ghost_sight, voice_memory
'''


def test_o_v_reading_the_engine_is_counted_and_shared_seams_are_not():
    engine = hp.engine_modules(["backend/vision/black_box.py", "backend/vision/ocr_adapter.py",
                                "backend/vision/screen_vision.py", "backend/vision/cross_space_context.py",
                                "backend/core/policy_file.py", "backend/core/adaptive_poll.py",
                                "backend/core/ghost_sight.py", "backend/core/voice_memory.py"])
    assert "backend.core.policy_file" not in engine and "backend.core.adaptive_poll" not in engine
    assert "backend.core.voice_memory" not in engine                         # not part of the engine at all
    rel = "backend/core/ouroboros/governance/comms/x.py"
    counts = hp.count_file(rel, _OV_SAMPLE, fenced=False, engine=engine)
    assert counts["ov_engine_import"] == 5       # black_box, ocr_adapter, screen_vision, cross_space_context, ghost_sight
    assert hp.count_file("backend/core/other.py", _OV_SAMPLE, engine=engine).get("ov_engine_import", 0) == 0


def test_from_a_package_import_a_module_is_that_module():
    tree = __import__("ast").parse("from backend.vision import black_box, ocr_adapter as o\nfrom x import *\n")
    names = hp.imported_modules("backend/core/ouroboros/a.py", tree)
    assert {"backend.vision", "backend.vision.black_box", "backend.vision.ocr_adapter", "backend.x"} <= set(names)
    assert not [n for n in names if n.endswith("*")]


@pytest.mark.parametrize("rel, engine, actor", [
    ("backend/core/ghost_watch.py", True, False), ("backend/core/ghost_task.py", True, True),
    ("backend/core/sub/ghost_x.py", False, False), ("backend/vision/a/b/c.py", True, False),
    ("backend/ghost_hands/cgevent_worker.py", True, True), ("backend/core/cursor_free.py", True, True),
    ("backend/core/policy_file.py", True, False), ("backend/core/voice_memory.py", False, False),
    ("backend/visionary.py", False, False), ("backend/core/ghost_placement.py", True, True)])
def test_which_files_are_the_engine_and_which_are_its_hands(rel, engine, actor):
    assert hp.is_engine(rel) is engine and hp.is_actor(rel) is actor


def test_every_engine_and_actor_pattern_names_real_files_and_the_hands_are_engine():
    tracked = [rel for rel in hp.tracked_files() if rel.endswith(".py")]
    for pattern in hp.ENGINE + hp.ACTORS:
        regex = hp._glob(pattern)
        assert any(regex.match(rel) for rel in tracked), pattern
    assert all(hp.is_engine(rel) for rel in tracked if hp.is_actor(rel))
    assert all(hp.is_engine(rel) and not hp.is_actor(rel) for rel in hp.SHARED_SEAMS)
    assert all(why.strip() for why in hp.SHARED_SEAMS.values())


@pytest.mark.parametrize("fence, kind, owner", [
    (hp.ENGINE_OV_IMPORTS, "engine_ov_import", hp.is_engine),
    (hp.OV_ENGINE_READS, "ov_engine_import", lambda rel: rel.startswith(hp._OV_PREFIX))])
def test_every_boundary_fence_holds_exactly_its_count(fence, kind, owner):
    """Self-tightening, as the other fences are: each fenced file reaches
    across the boundary exactly its fenced number of times, so a new edge or
    a removed one fails until its entry changes, and nothing else may be
    fenced."""
    tracked = set(hp.tracked_files())
    extra = {"engine_ov_import": "\nfrom backend.core.ouroboros.governance import paid_lanes\n",
             "ov_engine_import": "\nfrom backend.vision import lean_loop\n"}[kind]
    for rel, (count, why) in fence.items():
        assert rel in tracked and hp.in_scope(rel) and owner(rel), rel
        assert why.strip() and count >= 1, rel
        text = (hp.ROOT / rel).read_text(encoding="utf-8")
        assert hp.count_file(rel, text, fenced=False)[kind] == count, rel
        assert hp.count_file(rel, text).get(kind, 0) == 0, rel
        assert hp.count_file(rel, text + extra)[kind] == 1, rel


def test_o_v_never_imports_the_hands_fenced_or_not():
    import ast
    actors = frozenset(hp.module_of(rel) for rel in hp.tracked_files() if rel.endswith(".py") and hp.is_actor(rel))
    bad = []
    for rel in hp.tracked_files():
        if not (rel.endswith(".py") and rel.startswith(hp._OV_PREFIX) and hp.in_scope(rel)):
            continue
        source = (hp.ROOT / rel).read_text(encoding="utf-8", errors="replace")
        if "ghost" not in source and "cursor_free" not in source and "app_hands" not in source:
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        bad += [f"{rel}: {name}" for name in set(hp.imported_modules(rel, tree)) if name in actors]
    assert bad == []


def test_the_baseline_never_books_a_boundary_edge():
    """The boundary is fenced, never baselined: an edge is either an entry
    with its why, or a failure."""
    for kinds in hp.load_baseline().values():
        assert not {"engine_ov_import", "ov_engine_import"} & set(kinds)


@pytest.mark.parametrize("pattern, path, matches", [
    ("a/**", "a/b/c.py", True), ("a/**/c.py", "a/b/x/c.py", True), ("a/**/c.py", "a/b/x/d.py", False),
    ("a/*.py", "a/b.py", True), ("a/*.py", "a/b/c.py", False), ("a/b_*.py", "a/b_x.py", True),
    ("a/b.py", "a/bxpy", False), ("a/**x.py", "a/q/rx.py", True), ("a/**/c.py", "a/bc.py", False),
    ("a/*.py", "a/bpy", False), ("a/*_x.py", "a/b-x.py", False)])
def test_engine_patterns_read_one_star_as_one_folder_and_two_as_any(pattern, path, matches):
    assert bool(hp._glob(pattern).match(path)) is matches


def test_paths_are_module_names_and_core_is_backend_core():
    assert hp.module_of("backend/vision/__init__.py") == "backend.vision"
    assert hp.module_of("backend/vision/black_box.py") == "backend.vision.black_box"
    assert hp._absolute("backend") == "backend" and hp._absolute("core.x") == "backend.core.x"
    assert hp._absolute("backend.core.x") == "backend.core.x"


def test_relative_imports_resolve_from_a_package_and_from_a_module():
    import ast

    def statement(source: str) -> ast.ImportFrom:
        node = ast.parse(source).body[0]
        assert isinstance(node, ast.ImportFrom)
        return node
    node = statement("from . import black_box")
    assert hp.from_module("backend/vision/__init__.py", node) == "backend.vision"
    assert hp.from_module("backend/vision/lean_loop.py", node) == "backend.vision"
    up = statement("from ..core import desktop_truth")
    assert hp.from_module("backend/vision/lean_loop.py", up) == "backend.core"
    assert hp.from_module("backend/vision/__init__.py", up) == "backend.core"


def test_an_o_v_module_reached_with_no_folder_word_is_still_counted():
    """``from .. import desktop_truth`` in a module right under
    backend/core/ouroboros/ names no "vision", "ghost" or "core." -- only the
    engine module's own name."""
    engine = hp.engine_modules(["backend/core/desktop_truth.py"])
    rel = "backend/core/ouroboros/x.py"
    assert hp.count_file(rel, "from .. import desktop_truth\n", fenced=False, engine=engine)["ov_engine_import"] == 1
    assert hp.count_file(rel, "from .. import desktop_truthiness\n", engine=engine).get("ov_engine_import", 0) == 0


def test_an_o_v_module_written_under_core_is_o_v_however_it_is_spelled():
    counts = hp.count_file("backend/vision/x.py", 'NAME = "core.ouroboros.governance.paid_lanes"\n', engine=frozenset())
    assert counts["engine_ov_import"] == 1
    assert hp.count_file("backend/vision/x.py", 'NAME = "ouroboros"\n', engine=frozenset()).get("engine_ov_import", 0) == 0


def test_a_star_import_names_only_its_package_and_a_file_that_does_not_parse_is_not_an_edge():
    import ast
    assert hp.imported_modules("backend/core/ouroboros/a.py", ast.parse("from backend.vision import *")) == [
        "backend.vision"]
    engine = hp.engine_modules(["backend/vision/__init__.py"])
    assert hp.count_file("backend/core/ouroboros/a.py", "from backend.vision import *\n", fenced=False,
                         engine=engine)["ov_engine_import"] == 1
    assert hp.count_file("backend/vision/x.py", "import backend.core.ouroboros as (\n", engine=frozenset()) == Counter()
    assert hp.count_file("backend/vision/run.sh", "python -m backend.core.ouroboros\n", engine=frozenset()) == Counter()


def test_plain_imports_are_imported_modules_too():
    import ast
    names = hp.imported_modules("backend/core/ouroboros/a.py",
                                ast.parse("import backend.ghost_hands.cgevent_worker, vision.black_box as b\n"))
    assert names == ["backend.ghost_hands.cgevent_worker", "backend.vision.black_box"]


def test_the_tokens_any_engine_import_must_spell_are_its_package_or_its_own_name_in_core():
    engine = frozenset({"backend.core.desktop_truth", "backend.vision.lean_loop", "backend.vision",
                        "backend.ghost_hands.cgevent_worker", "backend.core.sub.thing", "backend"})
    assert hp._leaves(engine) == {"desktop_truth", "vision", "ghost_hands", "core", "backend"}
    assert hp._leaves(engine) is hp._leaves(engine)                        # derived once per engine
    assert hp._leaves(frozenset({"backend.vision"})) == {"vision"}           # a package: its own name


# -- tombstones: what was deleted stays deleted ---------------------------------------------------

FRAME = "backend.vision.frame_server"


def _hows(rel, text):
    return [how for _what, how, _line in hp.tombstone_hits(rel, text)]


def test_no_deleted_module_script_or_name_has_come_back():
    found = hp.tombstone_report()
    assert found == {}, "A tombstone came back (a deleted module, script or name is referenced again):\n  " + \
        "\n  ".join(f"{rel}:{line}: {how}   [{what}]" for rel, hits in found.items() for what, how, line in hits)


def test_each_deleted_file_is_gone():
    for stone in hp.TOMBSTONES:
        for path in stone.paths:
            assert not (hp.ROOT / path).exists(), path


@pytest.mark.parametrize("source, how", [
    (f"import {FRAME}\n", f"import {FRAME}"),
    (f"import {FRAME} as fs\n", f"import {FRAME}"),
    ("from backend.vision import frame_server\n", "from backend.vision import frame_server"),
    (f"from {FRAME} import main\n", f"from {FRAME} import main"),
    (f"import {FRAME}.worker\n", f"import {FRAME}.worker"),                       # a submodule
    (f"from {FRAME}.worker import run\n", f"from {FRAME}.worker import run"),
    ("from . import frame_server\n", "from backend.vision import frame_server"),     # relative, in backend/vision
    (f"importlib.import_module({FRAME!r})\n", f"string {FRAME!r}"),
    (f"__import__({FRAME!r})\n", f"string {FRAME!r}"),
    ("LAZY = {'frames': 'backend.vision.frame_server:FrameServer'}\n",
     "string 'backend.vision.frame_server:FrameServer'"),
    ("PRODUCTION_AGENTS = ['frame_server']\n", "string 'frame_server'"),                 # a registry key
    ("os.path.join(here, 'frame_server.py')\n", "string 'frame_server.py'"),             # a spawn by file name
    ("subprocess.Popen(['python', 'backend/vision/frame_server.py'])\n",
     "string 'backend/vision/frame_server.py'"),
    ("_UNSAFE_AT_IMPORT = {'backend/vision/frame_server'}\n", "string 'backend/vision/frame_server'"),
    ("loop._ensure_frame_server()\n", "attribute ._ensure_frame_server"),
    ("self._frame_server_proc = None\n", "attribute ._frame_server_proc"),
    ("_try_frame_server_capture()\n", "name _try_frame_server_capture"),
    ("async def _ensure_frame_server(self):\n    pass\n", "def _ensure_frame_server"),
    ("getattr(loop, '_ensure_frame_server')()\n", "string '_ensure_frame_server'"),
    ("subprocess.run(['bash', 'scripts/ferrari.sh', 'start'])\n", "string 'scripts/ferrari.sh'"),
])
def test_every_way_python_can_name_a_tombstone_is_caught(source, how):
    assert how in _hows("backend/vision/x.py", source)


@pytest.mark.parametrize("rel, text", [
    ("scripts/launch.sh", "nohup python backend/vision/frame_server.py &\n"),
    ("scripts/launch.sh", "exec ./ferrari.sh start\n"),
    ("backend/config.yaml", "module: backend.vision.frame_server\n"),
    ("launchd/agent.plist", "<string>scripts/ferrari.sh</string>\n"),
    ("pyproject.toml", 'ferrari = "backend/vision/frame_server.py"\n'),
])
def test_a_text_file_naming_a_tombstone_is_caught(rel, text):
    assert hp.tombstone_hits(rel, text)


def test_each_hit_names_its_line_and_a_text_line_counts_once_per_tombstone():
    source = "x = 1\n\nimport backend.vision.frame_server\n"
    assert [line for *_r, line in hp.tombstone_hits("backend/a.py", source)] == [3]
    text = "echo start\nbash scripts/ferrari.sh   # ferrari.sh restarts it\n"
    assert hp.tombstone_hits("scripts/run.sh", text) == [(hp.TOMBSTONES[1].what, "text 'scripts/ferrari.sh'", 2)]


def test_a_module_named_like_a_tombstone_is_not_it():
    assert hp.tombstone_hits("backend/a.py", "import backend.vision.frame_serverless\n") == []
    for neighbour in ("'backend.vision.frame_server_utils'", "'backend/vision/frame_server_v2.py'",
                      "'scripts/ferrari.sh2'", "'frame_server.pyc'"):
        assert hp.tombstone_hits("backend/a.py", f"x = {neighbour}\n") == [], neighbour
    assert hp.tombstone_hits("scripts/a.sh", "run backend.vision.frame_server_utils\n") == []
    for named in ("'backend.vision.frame_server'", "'backend.vision.frame_server.worker'",
                  "'backend.vision.frame_server:Main'", "'run backend/vision/frame_server.py now'"):
        assert hp.tombstone_hits("backend/a.py", f"x = {named}\n"), named


def test_prose_and_neighbours_never_count():
    source = ('"""The frame server (backend/vision/frame_server.py) is gone; scripts/ferrari.sh too."""\n'
              "# frame_server.py and _ensure_frame_server were deleted\n"
              "def f():\n    '''_frame_server_proc is gone'''\n    return 'frame_servers'\n"
              "import backend.vision.frame_pipeline\n"
              "x = 'ferrari'; y = 'Ferrari engine'; z = '_ensure_frame'\n")
    assert hp.tombstone_hits("backend/vision/x.py", source) == []


def test_a_launcher_tombstone_without_a_module_never_matches_an_empty_string():
    assert hp.tombstone_hits("backend/x.py", "a = ''\nb = \"\"\n") == []


def test_tests_are_in_scope_docs_only_in_an_audit_and_guards_never():
    assert hp.tombstone_scope("tests/test_anything.py") and hp.tombstone_scope("scripts/x.sh")
    assert not hp.tombstone_scope("docs/architecture/X.md") and hp.tombstone_scope("docs/a.md", audit=True)
    assert not hp.tombstone_scope("docs/architecture/x.py")
    for prose in ("notes/a.md", "_preview.html", "notes/a.txt"):
        assert not hp.tombstone_scope(prose) and hp.tombstone_scope(prose, audit=True)
    assert not hp.tombstone_scope("assets/logo.png", audit=True)
    for guard in hp.TOMBSTONE_GUARDS:
        assert not hp.tombstone_scope(guard) and not hp.tombstone_scope(guard, audit=True)


def test_every_guard_exists_and_really_names_a_tombstone():
    """A guard is let off only because it forbids a tombstone: one that no
    longer names any is stale, and comes off the list."""
    for guard, why in hp.TOMBSTONE_GUARDS.items():
        text = (hp.ROOT / guard).read_text(encoding="utf-8")
        assert why and hp.tombstone_hits(guard, text), f"{guard} names no tombstone: take it off TOMBSTONE_GUARDS"


def test_the_audit_reads_the_tree_and_reports_what_names_a_tombstone(tmp_path, capsys):
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "a.py").write_text("import backend.vision.frame_server\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "n.md").write_text("see scripts/ferrari.sh\n")
    files = ["backend/a.py", "docs/n.md"]
    assert list(hp.tombstone_report(tmp_path, files)) == ["backend/a.py"]
    assert list(hp.tombstone_report(tmp_path, files, audit=True)) == ["backend/a.py", "docs/n.md"]
    (tmp_path / "backend" / "bad.py").write_bytes(b"\xff\xfe import backend.vision.frame_server\n")
    assert list(hp.tombstone_report(tmp_path, ["backend/bad.py"])) == ["backend/bad.py"]   # undecodable: still read
    assert hp.main(["--audit"]) == 0
    out = capsys.readouterr().out
    expected = hp.tombstone_report(audit=True)
    assert f"{sum(len(h) for h in expected.values())} references in {len(expected)} files" in out
    rel, hits = next(iter(expected.items()))
    assert f"{rel}:{hits[0][2]}: {hits[0][1]}" in out and any(r.startswith("docs/") for r in expected)

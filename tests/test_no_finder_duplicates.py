"""No macOS Finder duplicate lives in a source tree.

Finder names a copy "<name> 2", "<name> 3.swift", "<folder> 2/". Such copies sat
in the source trees unseen -- JARVIS-Apple/.gitignore ignores "* 2.*", so git
never showed them -- until a tool that globs folders took them in: XcodeGen put
five stale "* 2.swift" files into the HUD's project (2026-11-20), and a full
stale copy of the kernel sat at the root as "unified_supervisor 2.py".

So this walks the working tree itself (ignored files included, which is the
point), skipping only what is not source: version-control and environment
folders, build output that is regenerated, runtime state, and logs/ (which
holds earlier duplicate archives on purpose).
"""
from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: How a copy is named by the tools that make them -- any number, any extension:
#: Finder ("<name> 2", "<name> 12.swift", older "<name> copy", "<name> copy 2"),
#: Windows Explorer ("Copy of <name>", "<name> - Copy", "<name> - Copy (2)"),
#: and browsers' downloads ("<name> (1).ext").
DUPLICATE = re.compile(r"^(?:.+ \d+(?:\.[^.\s]+)*"
                       r"|.+ copy(?: \d+)?(?:\.[^.\s]+)*"
                       r"|Copy of .+"
                       r"|.+ - Copy(?: \(\d+\))?(?:\.[^.\s]+)*"
                       r"|.+ \(\d+\)(?:\.[^.\s]+)*)$")

#: Not source: skipped wherever they occur.
SKIP_NAMES = {".git", "node_modules", "venv", ".venv", "DerivedData", "__pycache__", ".build", "build",
              ".gradle", "target", "dist", ".deps", ".pytest_cache", ".mypy_cache", ".ruff_cache",
              ".jarvis", ".ouroboros", ".claude", ".superpowers"}
#: Not source, at the top of the repo only.
SKIP_TOP = {"logs"}


def finder_duplicates(root: Path = ROOT) -> list:
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        keep = []
        for d in dirnames:
            if d in SKIP_NAMES or d.startswith("pytest-of-") or (rel_dir == Path(".") and d in SKIP_TOP):
                continue
            if DUPLICATE.match(d):
                found.append(str(rel_dir / d) + "/")
                continue
            keep.append(d)
        dirnames[:] = keep
        found += [str(rel_dir / f) for f in filenames if DUPLICATE.match(f)]
    return sorted(found)


def test_no_source_tree_holds_a_finder_duplicate() -> None:
    found = finder_duplicates()
    assert not found, ("macOS Finder duplicates in the source trees -- archive them outside the repo "
                       "(build tools that glob folders take them in):\n  " + "\n  ".join(found))


def test_the_pattern_is_finders_and_only_finders() -> None:
    for name in ("unified_supervisor 2.py", "AppState 2.swift", "drussell23 2", "settings.local 2.json",
                 "journal.jsonl 2.lock", "summary 12.json", "main 3.py", "pkg 4",
                 "main copy.py", "main copy 2.py", "src copy", "Copy of main.py", "main - Copy.py",
                 "main - Copy (2).py", "main (1).py", "report (12).pdf"):
        assert DUPLICATE.match(name), name
    for name in ("unified_supervisor.py", "v2.py", "phase2", "report-2.md", "test_2.py", "x2.json", "a 2b.py",
                 "copy.py", "copyright.txt", "photocopy_test.py", "deep_copy.py", "f(1).py", "main(x).py"):
        assert not DUPLICATE.match(name), name


def test_a_symlink_is_judged_by_its_name_and_never_followed(tmp_path) -> None:
    """A symlinked folder named like a copy is reported, and the walk does not
    go through it -- a link to a large or cyclic tree cannot stall the guard."""
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "inner 2.py").write_text("")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "link 2").symlink_to(tmp_path / "real", target_is_directory=True)
    (tmp_path / "src" / "loop").symlink_to(tmp_path / "src", target_is_directory=True)
    assert finder_duplicates(tmp_path) == ["real/inner 2.py", "src/link 2/"]


def test_the_walk_finds_a_duplicate_folder_and_file_but_not_skipped_ones(tmp_path) -> None:
    (tmp_path / "src" / "pkg 2").mkdir(parents=True)
    (tmp_path / "src" / "mod 2.py").write_text("")
    (tmp_path / "src" / "__pycache__").mkdir()
    (tmp_path / "src" / "__pycache__" / "mod 2.pyc").write_text("")
    (tmp_path / "logs" / "archive").mkdir(parents=True)
    (tmp_path / "logs" / "archive" / "old 2.py").write_text("")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "logs").mkdir()
    (tmp_path / "docs" / "logs" / "note 2.md").write_text("")       # logs/ is skipped only at the top
    assert finder_duplicates(tmp_path) == ["docs/logs/note 2.md", "src/mod 2.py", "src/pkg 2/"]

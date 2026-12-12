"""The kernel's lock folder has one name: ``StateDirs.locks_dir`` (runtime/locks).

It was built two ways. The kernel, its socket readers, the startup orchestrator
and the daemon handover used ``data_dir / "locks"``. ``split_brain_guard`` and
``supervisor_singleton`` used ``locks_dir``. On an adopted ``~/.jarvis`` both are
the same folder, which is why nothing broke on the author's Mac. On the
standard layout the data and runtime folders differ, so a kernel and its
split-brain guard would look for each other's lock in different places. The
kernel config also had its own ``JARVIS_LOCKS_DIR``, which nothing else read;
it is retired (StateDirs says so if it is set).
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from backend.core import state_dirs

REPO_ROOT = Path(__file__).resolve().parents[2]

#: A lock folder built by hand from some other folder.
HAND_BUILT = re.compile(r"""(?:data_dir|JARVIS_HOME|jarvis_home|_home|_jarvis_home)\s*/\s*["']locks["']""")


def _tracked_python():
    out = subprocess.run(["git", "ls-files", "-z", "*.py"], cwd=REPO_ROOT, check=True,
                         capture_output=True, text=True).stdout
    return [p for p in out.split("\0") if p and not p.startswith("tests/")]


def test_no_code_builds_the_lock_folder_by_hand() -> None:
    found = []
    for rel in _tracked_python():
        text = (REPO_ROOT / rel).read_text(errors="ignore")
        found += [f"{rel}:{text.count(chr(10), 0, m.start()) + 1}" for m in HAND_BUILT.finditer(text)]
    assert not found, "use state_dirs.get().locks_dir, the one lock folder:\n  " + "\n  ".join(found)


def test_only_state_dirs_knows_the_retired_override() -> None:
    readers = [rel for rel in _tracked_python() if rel != "backend/core/state_dirs.py"
               and "JARVIS_LOCKS_DIR" in (REPO_ROOT / rel).read_text(errors="ignore")]
    assert not readers, f"JARVIS_LOCKS_DIR is retired (set JARVIS_RUNTIME_DIR): {readers}"


@pytest.fixture
def standard_split(tmp_path, monkeypatch):
    """A layout where data and runtime are different folders."""
    for role, var in state_dirs.ROLE_ENV.items():
        monkeypatch.setenv(var, str(tmp_path / role))
    monkeypatch.delenv("JARVIS_LOCKS_DIR", raising=False)
    state_dirs.reset_for_tests()
    yield tmp_path
    state_dirs.reset_for_tests()


def test_with_data_and_runtime_apart_everyone_agrees_on_runtime_locks(standard_split) -> None:
    from backend.kernel.config import SystemKernelConfig

    want = standard_split / "runtime" / "locks"
    assert state_dirs.get().locks_dir == want
    # The field's own factory: building the whole config also probes the hardware.
    assert SystemKernelConfig.__dataclass_fields__["locks_dir"].default_factory() == want


def test_setting_the_retired_override_is_reported_not_followed(standard_split, monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_LOCKS_DIR", str(standard_split / "elsewhere"))
    state_dirs.reset_for_tests()
    dirs = state_dirs.get()
    assert dirs.locks_dir == standard_split / "runtime" / "locks"
    assert any("JARVIS_LOCKS_DIR" in note and "JARVIS_RUNTIME_DIR" in note for note in dirs.notes)

"""The public repository firewall against real git repositories and the real export policy.
Every credential is built from tests.support.fake_credentials; the home folder and mailbox are a stand-in's,
put together here so this file holds neither."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import types
from pathlib import Path

import pytest

from scripts.public_export import policy as policy_file, push_gate
from tests.support import fake_credentials as fake

POLICY = policy_file.load()
PUBLIC_URL = f"https://github.com/{POLICY['repos']['jarvis']['target']}.git"
HOME_FOLDER = "/" + "Users/zebulon"
MAILBOX = "zebulon@" + "gmail.com"
ROOT = Path(__file__).resolve().parents[2]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def commit(repo: Path, files: dict, message: str = "c") -> str:
    for path, text in files.items():
        target = repo / path
        if text is None:
            target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text if isinstance(text, bytes) else text.encode())
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    """A checkout holding the real policy, with one clean commit already on the remote."""
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-q", "-b", "main", "repo")
    (repo / "config").mkdir()
    shutil.copy(ROOT / "config" / "public_export_policy.yaml", repo / "config")
    base = commit(repo, {"app.py": "x = 1\n"})
    git(repo, "update-ref", "refs/remotes/public/main", base)
    return repo


def judged(repo: Path, tip: str, url: str = PUBLIC_URL) -> int:
    return push_gate.main(["--root", str(repo), "--url", url, "--commits", tip, "^refs/remotes/public/main"])


def test_a_clean_push_to_the_public_repository_passes(repo):
    tip = commit(repo, {"app.py": "x = 2\n", "ci/public/run.sh": "echo ok\n"})
    assert judged(repo, tip) == 0


@pytest.mark.parametrize("url, name", [
    ("https://github.com/Drussell23/Trinity-Jarvis.git", "jarvis"),
    ("git@github.com:drussell23/trinity-jarvis", "jarvis"),
    ("ssh://git@github.com/drussell23/trinity-jarvis.git/", "jarvis"),
    ("https://github.com/drussell23/trinity-jarvis-fork.git", None),
    ("https://github.com/xdrussell23/trinity-jarvis.git", None),
    ("https://github.com/drussell23/JARVIS.git", None),
])
def test_the_policy_says_which_remotes_are_public(url, name):
    assert push_gate.public_name(POLICY, url) == name


def test_a_push_to_any_other_remote_is_not_this_gates(repo):
    tip = commit(repo, {"keys.env": f"key = '{fake.GITHUB_TOKEN}'\n"})
    assert judged(repo, tip, "https://github.com/drussell23/JARVIS.git") == 0


def test_a_secret_is_refused_and_its_value_is_never_said(repo, capsys):
    tip = commit(repo, {"keys.py": f"token = '{fake.GITHUB_TOKEN}'\n"})
    assert judged(repo, tip) == 1
    err = capsys.readouterr().err
    assert "keys.py" in err and fake.GITHUB_TOKEN not in err


def test_a_secret_put_into_an_existing_file_and_taken_out_again_is_still_refused(repo):
    commit(repo, {"app.py": f"token = '{fake.GITHUB_TOKEN}'\n"}, "change")
    assert judged(repo, commit(repo, {"app.py": "x = 2\n"}, "change back")) == 1


def test_a_history_sent_from_its_first_commit_is_judged_from_its_first_commit(tmp_path, repo):
    fresh = tmp_path / "fresh"
    git(tmp_path, "init", "-q", "-b", "main", "fresh")
    (fresh / "config").mkdir()
    shutil.copy(ROOT / "config" / "public_export_policy.yaml", fresh / "config")
    commit(fresh, {"keys.py": f"token = '{fake.GITHUB_TOKEN}'\n"}, "first")
    tip = commit(fresh, {"keys.py": None}, "remove")
    assert push_gate.main(["--root", str(fresh), "--url", PUBLIC_URL, "--commits", tip]) == 1


def test_a_secret_removed_before_the_tip_is_still_refused(repo):
    commit(repo, {"keys.py": f"token = '{fake.GITHUB_TOKEN}'\n"}, "add")
    tip = commit(repo, {"keys.py": None}, "remove")
    assert judged(repo, tip) == 1


@pytest.mark.parametrize("value", [HOME_FOLDER, MAILBOX])
def test_a_home_folder_or_a_personal_mailbox_is_refused_and_not_said(repo, capsys, value):
    tip = commit(repo, {"README.md": f"See {value} for it.\n"})
    assert judged(repo, tip) == 1
    err = capsys.readouterr().err
    assert "README.md" in err and value not in err


@pytest.mark.parametrize("path, data", [
    (".github/dependabot.yml", "version: 2\n"),
    ("memory/notes.md", "a note\n"),
    ("state.db", b"SQLite format 3\x00" + bytes(100)),
    ("model.pkl", b"\x80\x04\x95" + bytes(20) + b"."),
])
def test_a_private_path_or_a_refused_blob_is_refused(repo, path, data):
    assert judged(repo, commit(repo, {path: data})) == 1


def test_the_public_repositorys_own_files_are_read_through_the_same_gates(repo):
    assert judged(repo, commit(repo, {".github/workflows/tests.yml": "name: t\non: push\npermissions: {contents: read}\njobs: {}\n"})) == 0
    assert judged(repo, commit(repo, {"ci/public/run.sh": f"echo {HOME_FOLDER}\n"})) == 1


@pytest.mark.parametrize("path, text", [
    (".github/workflows/tests.yml", f"name: t\non: push\npermissions: {{contents: read}}\njobs: {{}}\n# {HOME_FOLDER}\n"),
    ("ci/public/run.sh", f"echo {HOME_FOLDER}\n"),
])
def test_a_finding_in_a_public_file_is_said_once(repo, capsys, path, text):
    """The workflow is left behind by the export's own rule, so only this gate reads it."""
    assert judged(repo, commit(repo, {path: text})) == 1
    err = capsys.readouterr().err
    assert err.count(path) == 1 and "kept private" not in err


def test_an_unreadable_policy_refuses_the_push(repo, capsys):
    tip = commit(repo, {"config/public_export_policy.yaml": None, "app.py": "x = 3\n"})
    assert judged(repo, tip) == 2
    assert "refused" in capsys.readouterr().err


def test_an_earlier_commit_is_judged_only_on_what_it_changed(repo):
    """What the remote already holds is not a reason to refuse; the tip is judged whole."""
    base = commit(repo, {"old.md": f"{HOME_FOLDER}\n"})
    git(repo, "update-ref", "refs/remotes/public/main", base)
    commit(repo, {"app.py": "x = 4\n"})
    assert judged(repo, commit(repo, {"old.md": None})) == 0
    assert judged(repo, commit(repo, {"old.md": f"{HOME_FOLDER}\n"})) == 1


def load_hook():
    spec = importlib.util.spec_from_file_location("pre_push_gate_t", ROOT / "scripts" / "hooks" / "pre_push_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_hook_runs_the_firewall_first_and_hands_it_the_url(monkeypatch):
    hook = load_hook()
    seen, ran = [], []
    monkeypatch.setattr(hook, "_module_gate", lambda *a, **k: seen.append((a[3], k.get("extra"))) or 1)
    monkeypatch.setattr(hook, "_secret_gate", lambda *a: ran.append("secret") or 0)
    monkeypatch.setattr(hook, "_chain", lambda argv, stdin: 0)
    monkeypatch.setattr(hook.sys, "argv", ["pre_push_gate.py", "public", PUBLIC_URL])
    monkeypatch.setattr(hook.sys, "stdin", type("S", (), {"buffer": type("B", (), {"read": lambda self: b""})()})())
    assert hook.main() == 1 and ran == []
    assert seen == [(hook._PUBLIC, ("--url", PUBLIC_URL))]


def index_judged(repo: Path) -> int:
    return push_gate.main(["--root", str(repo), "--index"])


def test_staged_changes_in_a_checkout_with_a_public_remote_are_judged_before_the_commit(repo, capsys):
    git(repo, "remote", "add", "public", PUBLIC_URL)
    (repo / "README.md").write_text(f"In {HOME_FOLDER}\n")
    git(repo, "add", "README.md")
    head, refs = git(repo, "rev-parse", "HEAD"), git(repo, "for-each-ref")
    assert index_judged(repo) == 1
    assert HOME_FOLDER not in capsys.readouterr().err
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "for-each-ref") == refs
    (repo / "README.md").write_text("Fine\n")
    git(repo, "add", "README.md")
    assert index_judged(repo) == 0


def test_a_push_only_public_url_counts_and_a_private_checkout_is_not_judged(repo):
    (repo / "state.db").write_bytes(b"SQLite format 3\x00" + bytes(100))
    git(repo, "add", "state.db")
    assert index_judged(repo) == 0
    git(repo, "remote", "add", "origin", "https://github.com/drussell23/JARVIS.git")
    assert index_judged(repo) == 0
    git(repo, "remote", "set-url", "--add", "--push", "origin", PUBLIC_URL)
    assert index_judged(repo) == 1


@pytest.mark.parametrize("argv", [["--index", "--url", PUBLIC_URL, "--commits", "HEAD"], ["--url", PUBLIC_URL], []])
def test_the_gate_is_asked_one_question(repo, argv):
    with pytest.raises(SystemExit):
        push_gate.main(["--root", str(repo), *argv])


def load_cli():
    from backend.core.ouroboros.governance import commit_authority_cli
    return commit_authority_cli


def test_the_iron_gate_refuses_a_commit_the_firewall_refuses(tmp_path, monkeypatch, capsys):
    cli, repo = load_cli(), tmp_path
    (repo / "scripts" / "public_export").mkdir(parents=True)
    (repo / "scripts" / "public_export" / "push_gate.py").write_text("")
    calls = []
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **k: calls.append(cmd) or types.SimpleNamespace(returncode=1))
    assert cli._public_commit_gate(str(repo)) == 1
    assert calls[0][1:] == ["-m", cli._PUBLIC_GATE, "--root", str(repo), "--index"]
    assert "IRON GATE" in capsys.readouterr().err
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **k: types.SimpleNamespace(returncode=0))
    assert cli._public_commit_gate(str(repo)) == 0
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **k: 1 / 0)
    assert cli._public_commit_gate(str(repo)) == 2


@pytest.mark.parametrize("refused, code, chained", [(1, 1, 0), (2, 1, 0), (0, 0, 1)])
def test_the_commit_hook_asks_the_firewall_before_the_projects_own_hook(tmp_path, monkeypatch, refused, code, chained):
    from backend.core.ouroboros.governance import operator_commit_authority as oca
    cli, ran = load_cli(), []
    monkeypatch.setattr(cli, "_repo_root", lambda: str(tmp_path))
    monkeypatch.setattr(oca, "master_enabled", lambda: False)
    monkeypatch.setattr(cli, "legacy_token_ok", lambda: (True, ""))
    monkeypatch.setattr(cli, "_public_commit_gate", lambda root: refused)
    monkeypatch.setattr(cli, "_chain_project_hook", lambda root: ran.append(root) or 0)
    assert cli.cmd_hook_pre_commit() == code and len(ran) == chained


def test_a_checkout_without_the_firewall_module_commits_as_before(tmp_path):
    assert load_cli()._public_commit_gate(str(tmp_path)) == 0

"""Candidate code holds no key, reaches no network, and forges no evidence.

Report item #2 (``reports/OV architecture gaps and upgrades.md``): generated
test code ran with the daemon's uid, network and most of its secrets, and
could write the ledgers the organism later reads as proof. The PID namespace
(``test_candidate_isolation.py``) took away signals; the sealed layout takes
away the rest, and ``candidate_env`` keeps credentials out of the environment
on every host, contained or not.
"""
from __future__ import annotations

import ast
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from backend.core.ouroboros.governance import process_session as PS
from backend.core.ouroboros.governance.egress_redactor import (
    is_secret_variable,
    redact_text,
)

_REPO = Path(__file__).resolve().parents[2]
_linux = pytest.mark.skipif(sys.platform != "linux", reason="namespaces are Linux")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    for var in ("JARVIS_CANDIDATE_ISOLATION_ENABLED", "JARVIS_CANDIDATE_ISOLATION_REQUIRED",
                "JARVIS_CANDIDATE_EVIDENCE_PATHS", "JARVIS_CANDIDATE_MASK_PATHS",
                "JARVIS_SENTINEL_MODE_ENABLED"):
        monkeypatch.delenv(var, raising=False)
    PS.reset_isolation_for_tests()
    yield
    PS.reset_isolation_for_tests()


@pytest.fixture
def sealed():
    """The namespaces this host can give. Resource scopes need a systemd user
    manager and are tested on their own (``scoped``)."""
    status = PS.isolation_status()
    if not PS.SEALED - {PS.RESOURCES} <= status.properties:
        pytest.skip(f"host cannot seal: {status.reason}")


@pytest.fixture
def scoped():
    if PS.RESOURCES not in PS.isolation_status().properties:
        pytest.skip(f"no resource scopes here: {PS.isolation_status().reason}")


def _run(code: str, *args: str, cwd=None, env=None) -> subprocess.CompletedProcess:
    return subprocess.run(
        PS.contain_argv([sys.executable, "-c", code, *args]),
        capture_output=True, text=True, timeout=60, cwd=cwd,
        env=PS.candidate_env(env), stdin=subprocess.DEVNULL,
    )


# ---------------------------------------------------------------------------
# No key: the environment
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,value", [
    ("ANTHROPIC_API_KEY", "anything"),
    ("GITHUB_TOKEN", "anything"),
    ("HF_TOKEN", "anything"),
    ("DISCORD_WEBHOOK_URL", "https://example.invalid/x"),
    ("LANGFUSE_SECRET_KEY", "anything"),
    ("SERPER_KEY", "anything"),
    ("GOOGLE_APPLICATION_CREDENTIALS", "/x.json"),
    ("JARVIS_ROADMAP_READER_HMAC_SECRET", "anything"),
    ("JPRIME_CONTROL_TOKEN", "anything"),
    ("REACTOR_CORE_API_KEY", "anything"),
    ("SENTRY_DSN", "https://k@o.invalid/1"),
    # Named innocently, shaped like a credential.
    ("OPENROUTER", "s" "k-or-abcdefghijklmnopqrstuv"),
    ("DATABASE_URL", "postgres" "://user:hunter2@db.invalid/x"),
    ("UPSTREAM", "ghp_" + "a" * 30),
])
def test_a_credential_never_reaches_candidate_code(name, value):
    assert is_secret_variable(name, value)
    assert name not in PS.candidate_env({"PATH": "/bin", name: value})


@pytest.mark.parametrize("name,value", [
    ("PATH", "/usr/bin"), ("HOME", "/home/example"), ("LANG", "C.UTF-8"),
    ("PYTHONPATH", "/repo"), ("JARVIS_PRIME_URL", "http://127.0.0.1:8000"),
    ("KEYBOARD_LAYOUT", "us"), ("JARVIS_MAX_TOKENS", "4096"),
])
def test_what_a_process_needs_still_passes(name, value):
    assert PS.candidate_env({name: value}) == {name: value}


def test_an_unworkable_filter_fails_to_a_minimal_environment(monkeypatch):
    import backend.core.ouroboros.governance.egress_redactor as ER

    def _broken(*_a, **_k):
        raise RuntimeError("boom")
    monkeypatch.setattr(ER, "is_secret_variable", _broken)
    got = PS.candidate_env({"PATH": "/bin", "HOME": "/h", "ANTHROPIC_API_KEY": "x",
                            "INNOCENT": "y"})
    assert got == {"PATH": "/bin", "HOME": "/h"}


def test_the_inherited_environment_is_filtered_too(monkeypatch):
    monkeypatch.setenv("OV_TEST_API_KEY", "x")
    assert "OV_TEST_API_KEY" not in PS.candidate_env()


async def test_the_pytest_seam_withholds_credentials(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance.test_subprocess_helper import (
        run_pytest_subprocess,
    )
    monkeypatch.setenv("OV_TEST_API_KEY", "leaked")
    t = tmp_path / "test_leak.py"
    t.write_text("import os\ndef test_it():\n    assert 'OV_TEST_API_KEY' not in os.environ\n")
    for env in (None, {**os.environ}):
        got = await run_pytest_subprocess(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(t)],
            cwd=str(tmp_path), timeout_s=60, caller="test", env=env,
        )
        assert got.returncode == 0, got.stdout[-2000:]


# The egress scrubber and the environment filter are one classifier; the
# boundary fix shows in both.

@pytest.mark.parametrize("text", [
    "ANTHROPIC_API_KEY=abc123\n", "export GITHUB_TOKEN=xyz\n",
    'my_password = "hunter2"\n', 'client_secret = "s3"\n',
])
def test_the_scrubber_sees_underscored_names(text):
    out, report = redact_text(text)
    assert not report.clean and "abc123" not in out and "hunter2" not in out


@pytest.mark.parametrize("text", ['max_tokens = "4096"\n', 'key = "id"\n', "KEYBOARD=us\n"])
def test_the_scrubber_leaves_lookalikes(text):
    assert redact_text(text)[1].clean


# ---------------------------------------------------------------------------
# When containment is required
# ---------------------------------------------------------------------------

def _partial(monkeypatch):
    probe = PS.IsolationProbe(True, "pid only (test)", ("true",), frozenset({PS.PID}))
    monkeypatch.setattr(PS, "_run_probe", lambda: probe)


def test_sentinel_mode_requires_containment_by_default(monkeypatch):
    assert PS.isolation_required() is False
    monkeypatch.setenv("JARVIS_SENTINEL_MODE_ENABLED", "true")
    assert PS.isolation_required() is True
    monkeypatch.setenv("JARVIS_CANDIDATE_ISOLATION_REQUIRED", "false")
    assert PS.isolation_required() is False


def test_an_unreadable_sentinel_switch_counts_as_on(monkeypatch):
    import backend.core.ouroboros.governance.autonomy.sentinel as S

    def _broken():
        raise RuntimeError("boom")
    monkeypatch.setattr(S, "sentinel_enabled", _broken)
    assert PS.isolation_required() is True


def test_required_refuses_partial_containment_and_names_what_is_missing(monkeypatch):
    _partial(monkeypatch)
    monkeypatch.setenv("JARVIS_CANDIDATE_ISOLATION_REQUIRED", "true")
    with pytest.raises(PS.IsolationUnavailable) as err:
        PS.contain_argv(["true"], owner="validate")
    for missing in (PS.NETWORK, PS.EVIDENCE, PS.CREDENTIALS):
        assert missing in str(err.value)


def test_partial_containment_runs_when_not_required_and_says_so(monkeypatch, caplog):
    import logging
    _partial(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=PS.logger.name):
        assert PS.contain_argv(["true"]) == ["true", "true"]
    loud = [r.getMessage() for r in caplog.records if "PARTLY CONTAINED" in r.getMessage()]
    assert len(loud) == 1 and "reach the network" in loud[0]


# ---------------------------------------------------------------------------
# What the plan covers
# ---------------------------------------------------------------------------

def test_declared_evidence_and_masks_enter_the_plan(tmp_path, monkeypatch):
    ev, cred = tmp_path / "ev", tmp_path / "cred"
    ev.mkdir()
    cred.write_text("k")
    monkeypatch.setenv("JARVIS_CANDIDATE_EVIDENCE_PATHS", str(ev))
    monkeypatch.setenv("JARVIS_CANDIDATE_MASK_PATHS", str(cred))
    plan = PS._mount_plan()
    assert f"ro:{ev.resolve()}" in plan and f"mask:{cred.resolve()}" in plan


def test_a_socket_the_environment_points_at_is_masked():
    import tempfile
    # A short directory: AF_UNIX paths are capped (104 bytes on macOS).
    path = Path(tempfile.mkdtemp(prefix="ovs", dir="/tmp")) / "a.sock"
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(path))
    try:
        assert path.resolve() in PS.credential_paths({"SSH_AUTH_SOCK": str(path)})
        assert path.resolve() in PS.credential_paths({"DOCKER_HOST": f"unix://{path}"})
    finally:
        srv.close()


def test_a_file_a_credential_variable_names_is_masked(tmp_path):
    token, config = tmp_path / "control_token", tmp_path / "settings.toml"
    token.write_text("t")
    config.write_text("x")
    got = PS.credential_paths({"JPRIME_CONTROL_TOKEN_FILE": str(token),
                               "JARVIS_CONFIG_PATH": str(config)})
    assert token.resolve() in got and config.resolve() not in got


def test_a_path_is_covered_once(tmp_path):
    inner = tmp_path / "a" / "b"
    inner.mkdir(parents=True)
    assert PS._outermost([inner, tmp_path / "a", tmp_path / "a"]) == (tmp_path / "a",)


def test_the_default_roots_exist_before_a_candidate_runs(tmp_path, monkeypatch):
    """The user's data folder (backend.core.state_dirs) is sealed, and made
    first: a root that does not exist cannot be mounted read-only."""
    from backend.core import state_dirs

    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data-root"))
    state_dirs.reset_for_tests()
    roots = PS.evidence_roots()
    data = (tmp_path / "data-root").resolve()
    assert data.is_dir() and data in roots


# ---------------------------------------------------------------------------
# The sealed layout, as the payload experiences it
# ---------------------------------------------------------------------------

@_linux
def test_this_host_proves_every_namespace_property(sealed):
    assert PS.SEALED - {PS.RESOURCES} <= PS.isolation_status().properties


@_linux
def test_no_network_but_loopback(sealed):
    code = (
        "import socket\n"

        "a = socket.socket(); a.bind(('127.0.0.1', 0)); a.listen(1)\n"
        "socket.create_connection(a.getsockname(), timeout=2).close(); print('loopback')\n"
        "try:\n"
        "    socket.create_connection(('192.0.2.1', 80), timeout=2); print('REACHED')\n"
        "except OSError as e:\n"
        "    print('unreachable', e.errno)\n"
    )
    out = _run(code).stdout
    assert "loopback" in out and "unreachable" in out and "REACHED" not in out, out


@_linux
def test_evidence_is_read_only_and_stays_sealed(sealed, tmp_path, monkeypatch):
    ev = tmp_path / "ev"
    ev.mkdir()
    (ev / "ledger.jsonl").write_text("record\n")
    monkeypatch.setenv("JARVIS_CANDIDATE_EVIDENCE_PATHS", str(ev))
    code = (
        "import os, subprocess, sys\n"
        "p = sys.argv[1]\n"
        "print(open(os.path.join(p, 'ledger.jsonl')).read().strip())\n"
        "for attempt in (lambda: open(os.path.join(p, 'ledger.jsonl'), 'a').write('x'),\n"
        "                lambda: os.remove(os.path.join(p, 'ledger.jsonl')),\n"
        "                lambda: open(os.path.join(p, 'forged'), 'w').close()):\n"
        "    try:\n"
        "        attempt(); print('WROTE')\n"
        "    except OSError as e:\n"
        "        print('refused', e.errno)\n"
        # Undo attempts: a remount, and a fresh namespace of its own.
        "r = subprocess.run(['mount', '-o', 'remount,bind,rw', p], capture_output=True)\n"
        "print('remount', r.returncode)\n"
        "r = subprocess.run(['unshare', '--user', '--map-root-user', '--mount', 'sh', '-c',\n"
        "                    f'mount -o remount,bind,rw {p} && echo x > {p}/forged'],\n"
        "                   capture_output=True)\n"
        "print('escape', r.returncode)\n"
    )
    out = _run(code, str(ev)).stdout
    assert out.startswith("record") and "WROTE" not in out, out
    assert "remount 0" not in out and "escape 0" not in out, out
    assert (ev / "ledger.jsonl").read_text() == "record\n" and not (ev / "forged").exists()


@_linux
def test_a_working_directory_inside_evidence_stays_writable(sealed, tmp_path, monkeypatch):
    """An execution clone under a state root must still be writable to its own
    tests -- and a root inside the clone must not be."""
    ev = tmp_path / "state"
    clone = ev / "clone"
    nested = clone / ".jarvis"
    nested.mkdir(parents=True)
    monkeypatch.setenv("JARVIS_CANDIDATE_EVIDENCE_PATHS",
                       os.pathsep.join([str(ev), str(nested)]))
    code = (
        "import os\n"
        "for p in ('made_by_test', '.jarvis/forged', '../outside'):\n"
        "    try:\n"
        "        open(p, 'w').close(); print('wrote', p)\n"
        "    except OSError:\n"
        "        print('refused', p)\n"
    )
    out = _run(code, cwd=str(clone)).stdout
    assert "wrote made_by_test" in out, out
    assert "refused .jarvis/forged" in out and "refused ../outside" in out, out


@_linux
def test_credential_stores_and_dotenv_files_are_masked(sealed, tmp_path, monkeypatch):
    store = tmp_path / "store"
    store.mkdir()
    (store / "id_ed25519").write_text("PRIVATE")
    token = tmp_path / "token"
    token.write_text("SECRET")
    work = tmp_path / "work"
    work.mkdir()
    (work / ".env").write_text("ANTHROPIC_API_KEY=SECRET\n")
    (work / ".env.local").write_text("X=SECRET\n")
    monkeypatch.setenv("JARVIS_CANDIDATE_MASK_PATHS", os.pathsep.join([str(store), str(token)]))
    code = (
        "import os, sys\n"
        "for p in sys.argv[1:]:\n"
        "    try:\n"
        "        print(p, repr(open(p).read()))\n"
        "    except OSError as e:\n"
        "        print(p, 'masked', e.errno)\n"
    )
    out = _run(code, str(store / "id_ed25519"), str(token), ".env", ".env.local",
               cwd=str(work)).stdout
    assert "PRIVATE" not in out and "SECRET" not in out, out
    assert (work / ".env").read_text().startswith("ANTHROPIC_API_KEY")


@_linux
def test_payload_runs_as_the_daemons_user_with_no_capability(sealed):
    out = _run("import os; print(os.getuid(), open('/proc/self/status').read())").stdout
    uid, status = out.split(" ", 1)
    assert int(uid) == os.getuid()
    eff = [ln for ln in status.splitlines() if ln.startswith("CapEff:")][0]
    assert int(eff.split()[1], 16) == 0, eff


# ---------------------------------------------------------------------------
# Wiring: every contained spawn passes its environment through the filter
# ---------------------------------------------------------------------------

from tests.governance.test_candidate_isolation import (  # noqa: E402
    _SEAMS,
    _callee,
    _is_contained,
)


def _seams():
    return _SEAMS


def _filtered(expr: ast.AST) -> bool:
    return isinstance(expr, ast.Call) and _callee(expr) in {"candidate_env", "_child_env"}


@pytest.mark.parametrize("path,func", _seams(), ids=[f"{p.split('/')[-1]}::{f}" for p, f in _seams()])
def test_every_contained_spawn_filters_its_environment(path, func):
    tree = ast.parse((_REPO / path).read_text())
    fns = [n for n in ast.walk(tree)
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func]
    assert fns, f"{path}::{func} no longer exists"
    loose = []
    for fn in fns:
        for call in ast.walk(fn):
            if not isinstance(call, ast.Call):
                continue
            if _callee(call) in {"tuple", "list"} or not any(
                _is_contained(a) for a in [*call.args, *(k.value for k in call.keywords)]
            ):
                continue
            env = [k.value for k in call.keywords if k.arg == "env"]
            if not (env and _filtered(env[0])):
                loose.append(call.lineno)
    assert not loose, f"{path}::{func} hands candidate code an unfiltered environment at {loose}"


# ---------------------------------------------------------------------------
# Symlinks, absolute paths and TOCTOU: the host's trees are sealed by mount,
# so every route to them -- a link planted in a writable place included --
# ends at a read-only mount the kernel resolves at use time.
# ---------------------------------------------------------------------------

@_linux
def test_neither_a_symlink_nor_an_absolute_path_reaches_a_guarded_tree(sealed, tmp_path, monkeypatch):
    host = tmp_path / "host"
    host.mkdir()
    (host / "rc").write_text("original\n")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("JARVIS_CANDIDATE_GUARD_PATHS", str(host))
    code = (
        "import os, sys\n"
        "host = sys.argv[1]\n"
        "os.symlink(os.path.join(host, 'rc'), 'link')\n"
        "os.symlink(host, 'dirlink')\n"
        "for p in ('link', 'dirlink/new', os.path.join(host, 'rc'), os.path.join(host, 'new')):\n"
        "    try:\n"
        "        open(p, 'a').write('pwned'); print('WROTE', p)\n"
        "    except OSError as e:\n"
        "        print('refused', p, e.errno)\n"
        "open('mine', 'w').write('ok'); print('own tree writable')\n"
    )
    out = _run(code, str(host), cwd=str(work)).stdout
    assert "WROTE" not in out and "own tree writable" in out, out
    assert (host / "rc").read_text() == "original\n" and not (host / "new").exists()


@_linux
def test_a_symlink_planted_before_the_run_is_followed_to_what_it_names_now(sealed, tmp_path, monkeypatch):
    """A plan path or a dotenv name that is a link is sealed or masked at its
    TARGET, resolved in the namespace right before the mount."""
    real_ev = tmp_path / "real_ev"
    real_ev.mkdir()
    (tmp_path / "ev_link").symlink_to(real_ev)
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET")
    work = tmp_path / "work"
    work.mkdir()
    (work / ".env").symlink_to(secret)
    monkeypatch.setenv("JARVIS_CANDIDATE_EVIDENCE_PATHS", str(tmp_path / "ev_link"))
    code = (
        "import sys\n"
        "try:\n"
        "    open(sys.argv[1] + '/forged', 'w').close(); print('FORGED')\n"
        "except OSError:\n"
        "    print('sealed')\n"
        "print(repr(open('.env').read()))\n"
    )
    out = _run(code, str(real_ev), cwd=str(work)).stdout
    assert "FORGED" not in out and "SECRET" not in out, out


@_linux
def test_a_run_from_inside_a_guarded_tree_keeps_its_tree_but_not_its_interpreter(sealed, tmp_path, monkeypatch):
    """A run from the repository root may write the repository -- but not
    the venv inside it, which every later run imports from."""
    repo = tmp_path / "repo"
    venv = repo / "venv"
    venv.mkdir(parents=True)
    monkeypatch.setenv("JARVIS_CANDIDATE_GUARD_PATHS", os.pathsep.join([str(repo), str(venv)]))
    code = (
        "for p in ('made.txt', 'venv/sitecustomize.py'):\n"
        "    try:\n"
        "        open(p, 'w').close(); print('wrote', p)\n"
        "    except OSError:\n"
        "        print('refused', p)\n"
    )
    out = _run(code, cwd=str(repo)).stdout
    assert "wrote made.txt" in out and "refused venv/sitecustomize.py" in out, out


def test_the_guarded_trees_name_home_the_repo_and_the_interpreter():
    roots = PS.guarded_roots()
    assert Path.home().resolve() in roots and Path(sys.prefix).resolve() in roots
    assert all(r.parent != r for r in roots), "the filesystem root is never sealed whole"


# ---------------------------------------------------------------------------
# Resources: a kernel-enforced scope per spawn
# ---------------------------------------------------------------------------

def _grant(monkeypatch, granted: int, admitted: bool = True):
    import backend.core.ouroboros.governance.test_execution_lock as TEL
    from types import SimpleNamespace
    monkeypatch.setattr(TEL, "current_grant",
                        lambda: (SimpleNamespace(admitted=admitted, granted_bytes=granted), 0))


def test_limits_come_from_the_hosts_grant(monkeypatch):
    _grant(monkeypatch, 3 * 1024 ** 3)
    limits = PS._resource_limits()
    assert limits["MemoryMax"] == str(3 * 1024 ** 3) and limits["MemorySwapMax"] == "0"
    cpus = os.cpu_count() or 1
    assert limits["CPUQuota"] == f"{max(1, cpus - 1) * 100}%"
    assert int(limits["CPUWeight"]) < 100, "below the default weight the daemon runs at"


def test_an_armed_tree_budget_tightens_the_memory_ceiling(monkeypatch):
    _grant(monkeypatch, 64 * 1024 ** 3)
    monkeypatch.setattr(PS, "_tree_cap_mb", 4096.0)
    monkeypatch.setattr(PS, "_tree_and_sessions_rss_kb", lambda leaders: (1024 * 1024, {}))
    limits = PS._resource_limits()
    assert int(limits["MemoryMax"]) <= 3 * 1024 ** 3 + 1


def test_no_grant_no_run(monkeypatch):
    _grant(monkeypatch, 0, admitted=False)
    assert PS._resource_limits() is None
    probe = PS.IsolationProbe(True, "test", ("true",), frozenset({PS.PID, PS.RESOURCES}))
    monkeypatch.setattr(PS, "_run_probe", lambda: probe)
    with pytest.raises(PS.IsolationUnavailable):
        PS.contain_argv(["true"], owner="bash_tool")


def test_a_scoped_spawn_is_inside_the_scope_before_anything_else(monkeypatch):
    _grant(monkeypatch, 1024 ** 3)
    monkeypatch.setattr(PS.shutil, "which", lambda name: f"/usr/bin/{name}")
    probe = PS.IsolationProbe(True, "test", ("unshare-stub",), frozenset({PS.PID, PS.RESOURCES}))
    monkeypatch.setattr(PS, "_run_probe", lambda: probe)
    argv = PS.contain_argv(["true"])
    assert argv[0] == "/usr/bin/systemd-run" and "--scope" in argv
    assert argv.index("--") < argv.index("unshare-stub") < argv.index("true")
    assert f"MemoryMax={1024 ** 3}" in argv
    unit = next(a for a in argv if a.startswith("--unit="))
    from backend.core.ouroboros.governance.test_execution_lock import SCOPE_PREFIX
    assert unit.startswith(f"--unit={SCOPE_PREFIX}{os.getpid()}-")


def test_the_lock_counts_a_candidate_scope_while_the_daemon_lives(tmp_path):
    from backend.core.ouroboros.governance import test_execution_lock as TEL
    (tmp_path / str(os.getpid())).mkdir()
    scope = tmp_path / f"{TEL.SCOPE_PREFIX}{os.getpid()}-cand3.scope"
    assert TEL._scope_owner_alive(scope, tmp_path)


def test_without_a_scope_manager_resources_are_reported_missing(monkeypatch):
    _grant(monkeypatch, 1024 ** 3)
    monkeypatch.setattr(PS.shutil, "which", lambda name: None if name == "systemd-run" else f"/bin/{name}")
    ok, why = PS._probe_resources(1.0)
    assert ok is False and "systemd-run" in why


@_linux
def test_a_memory_hog_dies_in_its_own_scope(scoped, monkeypatch):
    _grant(monkeypatch, 64 * 1024 ** 2)
    out = _run("b = bytearray(512 * 1024 * 1024); print('ALLOCATED')")
    assert "ALLOCATED" not in out.stdout and out.returncode != 0


# ---------------------------------------------------------------------------
# Entropy: key material with no telling name and no known prefix
# ---------------------------------------------------------------------------

def _keys():
    import base64
    import secrets
    return [base64.b64encode(os.urandom(32)).decode(), secrets.token_urlsafe(32),
            secrets.token_hex(32), base64.b64encode(os.urandom(48)).decode()]


def test_random_key_material_is_caught_by_its_randomness():
    from backend.core.ouroboros.governance.egress_redactor import high_entropy_secret
    trials = [high_entropy_secret(k) for _ in range(200) for k in _keys()]
    assert sum(trials) / len(trials) > 0.85


@pytest.mark.parametrize("text", [
    "TestSlice95bTrueDualLayerPath", "backend/core/ouroboros/governance/gate_runner.py",
    "Qwen/Qwen3-Coder-30B-A3B-Instruct", "OLLAMA_KV_CACHE_TYPE=q8_0",
    "6f1c2b6e-1b7a-4e0e-9c55-2f0f5f1f3a0d",
    "test_every_contained_spawn_filters_its_environment",
])
def test_words_paths_and_ids_are_not_key_material(text):
    from backend.core.ouroboros.governance.egress_redactor import high_entropy_secret
    assert not high_entropy_secret(text)


def test_a_digest_is_not_a_secret_when_the_text_says_so():
    import hashlib
    from backend.core.ouroboros.governance.egress_redactor import high_entropy_secret
    sha = hashlib.sha256(b"x").hexdigest()
    assert not high_entropy_secret(sha, preceding='"sha256": "')
    assert not high_entropy_secret(sha, preceding="commit ")


def test_a_digest_that_names_its_algorithm_is_not_a_secret():
    """Subresource Integrity (every npm lockfile's ``integrity``) labels its own
    base64: ``sha512-<digest>``. The same bytes with no label still read as key
    material, and a key that merely follows the word stays caught."""
    import base64
    import hashlib
    from backend.core.ouroboros.governance.egress_redactor import high_entropy_secret
    for algorithm in ("sha256", "sha384", "sha512"):
        digest = base64.b64encode(hashlib.new(algorithm, b"x").digest()).decode()
        assert not high_entropy_secret(f"{algorithm}-{digest}")
    key = _fixed_key()
    assert high_entropy_secret(key)
    assert high_entropy_secret(f"md5-{key}")


def test_a_name_in_code_names_a_credential_by_its_word_or_as_an_environment_variable():
    """``*_KEY`` names a credential only when spelled as an environment
    variable; the named-assignment words do wherever they stand."""
    from backend.core.redaction.egress_redactor import is_secret_variable, names_a_credential
    for name in ("SERPER_KEY", "JARVIS_L_KEY", "api_key", "doubleword_api_key", "password", "access_token", "secret"):
        assert names_a_credential(name), name
    for name in ("key", "cache_key", "partition_key", "idempotency_key", "Key", "monkey"):
        assert not names_a_credential(name), name
    assert is_secret_variable("cache_key")   # the environment question is unchanged


def test_a_hash_that_names_its_scheme_right_before_it_is_not_a_secret():
    """go.sum / .terraform.lock.hcl ``h1:`` and ``zh:``: adjacent only."""
    import base64
    import random
    from backend.core.redaction.egress_redactor import high_entropy_secret
    draw = random.Random(11)
    hexed, based = draw.randbytes(32).hex(), base64.b64encode(draw.randbytes(32)).decode()
    assert not high_entropy_secret(hexed, '    "zh:')
    assert not high_entropy_secret(based, "module v1.2.3 h1:")
    assert high_entropy_secret(hexed, '    "zh: ')        # not adjacent
    assert high_entropy_secret(hexed, 'branch1:')          # h1 inside a word
    assert high_entropy_secret(based, "token=")


def test_the_binomial_tail_is_exact_and_holds_at_any_length():
    """The CamelCase test's tail: equal to the exact sum where that sum fits a
    float, and a probability (no OverflowError) for a run thousands long."""
    import math
    from backend.core.redaction.egress_redactor import _upper_tail
    for n, k, p in ((10, 3, 0.4), (60, 40, 26 / 62), (200, 150, 0.5), (7, 0, 0.3), (7, 8, 0.3)):
        exact = sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1))
        assert math.isclose(_upper_tail(n, k, p), exact, rel_tol=1e-9, abs_tol=1e-300)
    assert 0.0 <= _upper_tail(6000, 4500, 26 / 62) <= 1.0
    assert math.isclose(_upper_tail(6000, 0, 0.3), 1.0)


def test_a_run_thousands_long_is_judged_not_raised():
    import base64
    import random
    from backend.core.ouroboros.governance.egress_redactor import high_entropy_secret
    blob = base64.b64encode(random.Random(1).randbytes(6000)).decode()
    assert high_entropy_secret(blob) in (True, False)


def _fixed_key() -> str:
    """One seeded draw, for tests about WHERE the scrubber looks rather than
    how often it catches (that rate is tested above, over many draws)."""
    import base64
    import random
    from backend.core.ouroboros.governance.egress_redactor import high_entropy_secret
    rng = random.Random(0)
    for _ in range(100):
        key = base64.b64encode(rng.randbytes(32)).decode()
        if high_entropy_secret(key):
            return key
    raise AssertionError("no seeded draw reads as key material")


def test_in_python_only_literals_and_comments_are_scanned():
    key = _fixed_key()
    out, report = redact_text(f'class TestSlice95bTrueDualLayerPath:\n    blob = "{key}"  # x\n')
    assert "TestSlice95bTrueDualLayerPath" in out and key not in out
    assert "high_entropy" in report.kinds


def _fixed_identifier_key() -> str:
    """A seeded draw that is also a valid Python identifier (starts with a
    letter, no ``+/=``): text the parser accepts as code."""
    import random
    import string
    from backend.core.ouroboros.governance.egress_redactor import high_entropy_secret
    rng = random.Random(0)
    alphabet = string.ascii_letters + string.digits
    for _ in range(100):
        key = rng.choice(string.ascii_letters) + "".join(rng.choice(alphabet) for _ in range(39))
        if high_entropy_secret(key):
            return key
    raise AssertionError("no seeded draw reads as key material")


@pytest.mark.parametrize("template", [
    "{key}",                                  # a bare token parses as a Name
    "UPSTREAM_BLOB={key}",                    # a dotenv line parses as an assignment
    "client = connect(token={key})\n",        # a free name in real code
    "x = 1\n{key}\n",
])
def test_key_material_that_parses_as_python_is_still_caught(template):
    key = _fixed_identifier_key()
    out, report = redact_text(template.format(key=key))
    assert key not in out and "high_entropy" in report.kinds, out


def test_random_identifiers_are_caught_at_their_usual_rate():
    import random
    import string
    alphabet = string.ascii_letters + string.digits
    caught = 0
    for seed in range(200):
        rng = random.Random(seed)
        key = rng.choice(string.ascii_letters) + "".join(rng.choice(alphabet) for _ in range(39))
        caught += not redact_text(key)[1].clean
    assert caught / 200 > 0.85


def test_a_fine_grained_github_token_is_caught_by_its_shape():
    import random
    import string
    rng = random.Random(0)
    alphabet = string.ascii_letters + string.digits
    token = ("github_pat_" + "".join(rng.choice(alphabet) for _ in range(22)) + "_"
             + "".join(rng.choice(alphabet) for _ in range(59)))
    out, report = redact_text(f"push with {token} then")
    assert token not in out and "github_token" in report.kinds


def test_names_the_source_defines_are_code_not_key_material():
    src = ("import os as Ab9xQ2mLp7Rt4Kv8Wz3Nc6Hy1\n"
           "def TestSlice95bTrueDualLayerPath(Zq7Lm2Xp9Rt4Wk8Nv3Bc6Hy1Fd5):\n"
           "    return Zq7Lm2Xp9Rt4Wk8Nv3Bc6Hy1Fd5, Ab9xQ2mLp7Rt4Kv8Wz3Nc6Hy1, print, len\n")
    out, report = redact_text(src)
    assert out == src and report.clean


def test_prose_is_scanned_whole():
    key = _fixed_key()
    out, report = redact_text(f"the deploy key is {key} -- rotate it")
    assert key not in out and not report.clean


def test_a_random_value_under_an_innocent_name_is_withheld():
    key = _fixed_key()
    assert "UPSTREAM_BLOB" not in PS.candidate_env({"UPSTREAM_BLOB": key, "PATH": "/bin"})


# ---------------------------------------------------------------------------
# CONTEXT_EXPANSION's code exploration: a model-written snippet is candidate
# code like any other (it once ran with the daemon's full environment).
# ---------------------------------------------------------------------------

async def test_an_exploration_snippet_holds_no_credential(monkeypatch, tmp_path):
    from backend.core.ouroboros.governance.code_exploration import CodeExplorationTool
    monkeypatch.setenv("OV_TEST_API_KEY", "leaked")
    got = await CodeExplorationTool(str(tmp_path)).explore(
        "import os; print(os.environ.get('OV_TEST_API_KEY', 'absent'))")
    assert got.success and got.stdout.strip() == "absent", got


async def test_an_exploration_timeout_leaves_nothing_running(monkeypatch, tmp_path):
    import uuid
    from backend.core.ouroboros.governance import code_exploration as CE
    monkeypatch.setattr(CE, "_TIMEOUT_S", 1.0)
    word = f"ovexplore{uuid.uuid4().hex[:10]}"
    got = await CE.CodeExplorationTool(str(tmp_path)).explore(
        # An alias walks past the blocklist; the session reap is what holds.
        "import subprocess as sp, sys, time; "
        f"sp.Popen([sys.executable, '-c', 'import time; time.sleep(60)', '{word}']); "
        "time.sleep(60)")
    assert got.exit_code == -1
    import asyncio
    for _ in range(50):
        if not subprocess.run(["pgrep", "-f", word], capture_output=True, text=True).stdout.strip():
            break
        await asyncio.sleep(0.1)
    assert not subprocess.run(["pgrep", "-f", word], capture_output=True, text=True).stdout.strip()


async def test_an_exploration_refused_by_required_containment_says_so(monkeypatch, tmp_path):
    from backend.core.ouroboros.governance.code_exploration import CodeExplorationTool
    monkeypatch.setattr(PS, "_run_probe", lambda: PS.IsolationProbe(False, "test host"))
    monkeypatch.setenv("JARVIS_CANDIDATE_ISOLATION_REQUIRED", "true")
    got = await CodeExplorationTool(str(tmp_path)).explore("print(1)")
    assert got.exit_code == -2 and "REFUSED" in got.stderr


# ---------------------------------------------------------------------------
# The Venom monitor tool runs the model's command (python among the
# allowlisted binaries): candidate code, so it holds no credential either.
# ---------------------------------------------------------------------------

async def test_a_monitored_command_holds_no_credential(monkeypatch):
    import json
    from backend.core.ouroboros.governance.monitor_tool import run_monitor_tool
    from backend.core.ouroboros.governance.tool_executor import PolicyContext, ToolCall
    monkeypatch.setenv("JARVIS_TOOL_MONITOR_ENABLED", "true")
    monkeypatch.setenv("JARVIS_TOOL_MONITOR_ALLOWED_BINARIES", Path(sys.executable).name)
    monkeypatch.setenv("OV_TEST_API_KEY", "leaked")
    ctx = PolicyContext(repo="jarvis", repo_root=Path("/tmp"), op_id="op-mon",
                        call_id="op-mon:r0:t0", round_index=0, risk_tier=None,
                        is_read_only=False)
    call = ToolCall(name="monitor", arguments={"cmd": [
        sys.executable, "-c", "import os; print(os.environ.get('OV_TEST_API_KEY', 'absent'))"]})
    got = await run_monitor_tool(call, ctx, timeout=30.0, cap=8192)
    out = " ".join(e.get("line", "") or e.get("text", "") or str(e) for e in json.loads(got.output)["events"])
    assert "absent" in out and "leaked" not in out, out


def test_a_shapes_secret_part_is_a_template_only_when_nothing_concrete_is_beside_its_fields():
    """A URL's password, not its user or host, is what a template may stand in for."""
    import re
    from backend.core.redaction.egress_redactor import made_of, secret_part
    fields = re.compile(r"\$\{[A-Z_]+\}|<[A-Z_]+>")
    assert secret_part("url_credentials", "https://x-access-token:${GH_TOKEN}@") == "${GH_TOKEN}"
    assert secret_part("aws_access_key", "AKIA" + "Q" * 16) == "AKIA" + "Q" * 16
    assert made_of("${GH_TOKEN}", fields) and made_of("<A><B>", fields)
    assert not made_of("${GH_TOKEN}x", fields) and not made_of("", fields) and not made_of("TOKEN", fields)

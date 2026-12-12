"""Phase 0 — centralized .env + frontend lifecycle + zombie prevention.

Mandate 4 verbatim (2026-07-19): a mock frontend subprocess running at
teardown → terminate() called AND its closure awaited before the loop
exits.
"""
from __future__ import annotations

import os

import pytest

from backend.core import env_bootstrap as eb


@pytest.fixture(autouse=True)
def _reset_loaded(monkeypatch):
    monkeypatch.setattr(eb, "_LOADED", False)
    yield


class TestConfigPrecedence:
    def test_env_file_loaded_once(self, tmp_path, monkeypatch):
        f = tmp_path / ".env"
        f.write_text("JARVIS_TEST_ONLY_KEY=from_file\n")
        monkeypatch.delenv("JARVIS_TEST_ONLY_KEY", raising=False)
        assert eb.load_env_once(f) is True
        assert os.environ.get("JARVIS_TEST_ONLY_KEY") == "from_file"
        # Second call is a no-op (idempotent):
        f.write_text("JARVIS_TEST_ONLY_KEY=changed\n")
        assert eb.load_env_once(f) is True
        assert os.environ.get("JARVIS_TEST_ONLY_KEY") == "from_file"  # unchanged

    def test_real_env_wins_over_file(self, tmp_path, monkeypatch):
        """MANDATE 2: override=False — explicit env / launchd ALWAYS
        beats the .env file."""
        f = tmp_path / ".env"
        f.write_text("JARVIS_PRECEDENCE_KEY=from_file\n")
        monkeypatch.setenv("JARVIS_PRECEDENCE_KEY", "from_launchd")
        eb.load_env_once(f)
        assert os.environ.get("JARVIS_PRECEDENCE_KEY") == "from_launchd"

    def test_the_applied_file_is_recorded(self, tmp_path, monkeypatch):
        """What the kernel's code identity reports as its configuration."""
        f = tmp_path / ".env"
        f.write_text("JARVIS_TEST_RECORDED=1\n")
        monkeypatch.delenv("JARVIS_TEST_RECORDED", raising=False)
        monkeypatch.setattr(eb, "_APPLIED", ())
        assert eb.load_env_once(f) is True
        assert eb.loaded_config_files() == [str(f.resolve())]

    def test_missing_file_degrades_no_crash(self, tmp_path):
        assert eb.load_env_once(tmp_path / "nope.env") is False

    def test_env_file_override_path(self, monkeypatch, tmp_path):
        f = tmp_path / "custom.env"
        f.write_text("x=1\n")
        monkeypatch.setenv("JARVIS_ENV_FILE", str(f))
        assert eb.env_file_path() == f


class TestFrontendAutolaunchGate:
    def test_a_service_boot_starts_no_frontend(self, monkeypatch):
        """A resident daemon must not pop a browser."""
        monkeypatch.delenv("JARVIS_FRONTEND_AUTOLAUNCH", raising=False)
        monkeypatch.setenv("JARVIS_SERVICE_MODE", "1")
        assert eb.presents_ui() is False and eb.frontend_autolaunch_enabled() is False

    def test_an_interactive_boot_starts_the_app_its_loading_page_leads_to(self, monkeypatch):
        """2026-11-11: the loading page opened, reached 100 % and had no app
        to hand over to -- the page followed JARVIS_SERVICE_MODE, the frontend
        a second flag that defaulted off."""
        monkeypatch.delenv("JARVIS_FRONTEND_AUTOLAUNCH", raising=False)
        monkeypatch.delenv("JARVIS_SERVICE_MODE", raising=False)
        assert eb.presents_ui(argv=["unified_supervisor.py"]) is True
        monkeypatch.setattr("sys.argv", ["unified_supervisor.py"])
        assert eb.frontend_autolaunch_enabled() is True

    def test_headless_is_a_service_boot(self, monkeypatch):
        monkeypatch.delenv("JARVIS_SERVICE_MODE", raising=False)
        assert eb.presents_ui(argv=["unified_supervisor.py", "--headless"]) is False

    @pytest.mark.parametrize("value, expected", [("true", True), ("1", True), ("on", True),
                                                 ("false", False), ("0", False), ("off", False)])
    def test_the_operators_word_wins_either_way(self, monkeypatch, value, expected):
        monkeypatch.setenv("JARVIS_FRONTEND_AUTOLAUNCH", value)
        for mode in ("1", "0"):                      # a service that wants the app; a desk that does not
            monkeypatch.setenv("JARVIS_SERVICE_MODE", mode)
            assert eb.frontend_autolaunch_enabled() is expected

    def test_the_loading_page_and_the_frontend_ask_the_same_question(self):
        import ast
        from pathlib import Path

        tree = ast.parse((Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text())
        phase0 = next(n for n in ast.walk(tree)
                      if isinstance(n, ast.AsyncFunctionDef) and "SERVICE MODE — skipping visible loading" in ast.unparse(n))
        assert "presents_ui" in ast.unparse(phase0)

    def test_supervisor_gates_start_task_pin(self):
        from pathlib import Path
        src = (Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text()
        body = src[src.index("async def _ensure_frontend_start_task"):][:900]
        assert "frontend_autolaunch_enabled" in body
        assert "_frontend_autolaunch_disabled_noop" in body


class _MockProc:
    """A mock frontend subprocess with the asyncio.Process contract."""
    def __init__(self, *, exit_after_terminate=True):
        self.returncode = None
        self.pid = 424242
        self._terminated = False
        self._killed = False
        self._waited = False
        self._exit_after_terminate = exit_after_terminate

    def terminate(self):
        self._terminated = True
        if self._exit_after_terminate:
            self.returncode = 0

    def kill(self):
        self._killed = True
        self.returncode = -9

    async def wait(self):
        self._waited = True
        return self.returncode


class TestZombieProcessPrevention:
    async def test_teardown_terminates_and_awaits_closure(self, monkeypatch):
        """MANDATE 4 VERBATIM: mock frontend running at teardown →
        terminate() called + wait() awaited before returning."""
        # Force the no-killpg path (test PID isn't a real group):
        import signal as _sig
        monkeypatch.setattr(
            "os.killpg",
            lambda *a: (_ for _ in ()).throw(ProcessLookupError()),
        )
        proc = _MockProc(exit_after_terminate=True)
        outcome = await eb.terminate_frontend_subprocess(
            proc, graceful_timeout_s=2.0,
        )
        assert proc._terminated is True          # terminate() called
        assert proc._waited is True              # closure AWAITED
        assert outcome == "terminated"
        assert proc.returncode == 0              # process released

    async def test_hung_process_escalates_to_kill(self, monkeypatch):
        monkeypatch.setattr(
            "os.killpg",
            lambda *a: (_ for _ in ()).throw(ProcessLookupError()),
        )
        proc = _MockProc(exit_after_terminate=False)  # ignores SIGTERM

        # First wait times out (still running), kill() then exits it.
        real_wait = proc.wait
        async def _wait_then_exit():
            if not proc._killed:
                import asyncio
                await asyncio.sleep(5)            # forces the graceful timeout
            return proc.returncode
        proc.wait = _wait_then_exit
        outcome = await eb.terminate_frontend_subprocess(
            proc, graceful_timeout_s=0.1, kill_timeout_s=2.0,
        )
        assert proc._killed is True              # escalated
        assert outcome == "killed"

    async def test_already_exited_and_none_safe(self):
        exited = _MockProc()
        exited.returncode = 0
        assert await eb.terminate_frontend_subprocess(exited) == "already_exited"
        assert await eb.terminate_frontend_subprocess(None) == "none"

    def test_stop_frontend_in_teardown_sequence_pin(self):
        from pathlib import Path
        src = (Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text()
        # _stop_frontend is invoked in the cleanup path (deterministic
        # teardown), and it awaits the process wait().
        assert "await self._stop_frontend()" in src
        body = src[src.index("async def _stop_frontend"):][:1500]
        assert "terminate()" in body and "wait()" in body


class TestFrontendOptional:
    """The loading page's frontend_optional comes from the launch authority."""

    def test_optional_when_the_frontend_is_not_launched(self, monkeypatch):
        monkeypatch.setenv("JARVIS_FRONTEND_AUTOLAUNCH", "false")
        monkeypatch.delenv("FRONTEND_OPTIONAL", raising=False)
        assert eb.frontend_optional() is True
        monkeypatch.delenv("JARVIS_FRONTEND_AUTOLAUNCH", raising=False)
        monkeypatch.setenv("JARVIS_SERVICE_MODE", "1")              # a service launches none
        assert eb.frontend_optional() is True

    def test_required_when_launched_and_not_declared_optional(self, monkeypatch):
        monkeypatch.setenv("JARVIS_FRONTEND_AUTOLAUNCH", "true")
        monkeypatch.delenv("FRONTEND_OPTIONAL", raising=False)
        assert eb.frontend_optional() is False

    @pytest.mark.parametrize("value", ["true", "1", "yes", "on", " TRUE "])
    def test_explicitly_optional_even_when_launched(self, monkeypatch, value):
        monkeypatch.setenv("JARVIS_FRONTEND_AUTOLAUNCH", "true")
        monkeypatch.setenv("FRONTEND_OPTIONAL", value)
        assert eb.frontend_optional() is True

    def test_a_false_declaration_cannot_require_a_frontend_that_never_starts(self, monkeypatch):
        monkeypatch.setenv("JARVIS_FRONTEND_AUTOLAUNCH", "false")       # this kernel starts none
        monkeypatch.setenv("FRONTEND_OPTIONAL", "false")
        assert eb.frontend_optional() is True

    def test_supervisor_builds_the_loading_url_from_the_authority(self):
        from pathlib import Path
        src = (Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text(encoding="utf-8")
        assert "from backend.core.env_bootstrap import frontend_optional as _fe_optional" in src
        assert "?frontend_optional={str(frontend_optional).lower()}" in src


# --------------------------------------------------------------------------
# ONE layering for every process (2026-12-02): the root .env is
# authoritative, overlays only fill, the environment beats every file, and a
# losing file value is named (never shown).
# --------------------------------------------------------------------------
class TestOneLayering:
    @pytest.fixture
    def repo(self, tmp_path, monkeypatch):
        monkeypatch.setattr(eb, "_repo_root", lambda: tmp_path)
        monkeypatch.delenv("JARVIS_ENV_FILE", raising=False)
        monkeypatch.setattr(eb, "_SOURCES", {})
        monkeypatch.setattr(eb, "_SHADOWED", {})
        monkeypatch.setattr(eb, "_APPLIED", ())
        monkeypatch.setattr(eb, "_EXPLICIT", None)
        (tmp_path / "backend").mkdir()
        for name in ("JARVIS_L_KEY", "JARVIS_L_ONLY_BACKEND", "JARVIS_L_ONLY_GCP",
                     "JARVIS_L_SHELL", "JARVIS_L_BOTH_OVERLAYS"):
            monkeypatch.delenv(name, raising=False)
        yield tmp_path
        for name in ("JARVIS_L_KEY", "JARVIS_L_ONLY_BACKEND", "JARVIS_L_ONLY_GCP",
                     "JARVIS_L_SHELL", "JARVIS_L_BOTH_OVERLAYS"):
            os.environ.pop(name, None)

    def test_the_root_wins_over_an_overlay_that_disagrees(self, repo):
        """The live 401: a key retired from the root but left in backend/.env."""
        (repo / ".env").write_text("JARVIS_L_KEY=funded-root\n")
        (repo / "backend" / ".env").write_text("JARVIS_L_KEY=stale-backend\nJARVIS_L_ONLY_BACKEND=b\n")
        assert eb.load_env_once() is True
        assert os.environ["JARVIS_L_KEY"] == "funded-root"
        assert os.environ["JARVIS_L_ONLY_BACKEND"] == "b"          # overlays still fill
        assert eb.source_of("JARVIS_L_KEY") == str((repo / ".env").resolve())
        assert eb.source_of("JARVIS_L_ONLY_BACKEND") == str((repo / "backend" / ".env").resolve())
        assert eb.shadowed() == {"JARVIS_L_KEY": (str((repo / "backend" / ".env").resolve()),)}

    def test_an_earlier_overlay_fills_before_a_later_one(self, repo):
        (repo / ".env").write_text("X_UNRELATED=1\n")
        (repo / "backend" / ".env").write_text("JARVIS_L_BOTH_OVERLAYS=backend\n")
        (repo / ".env.gcp").write_text("JARVIS_L_BOTH_OVERLAYS=gcp\nJARVIS_L_ONLY_GCP=g\n")
        eb.load_env_once()
        assert os.environ["JARVIS_L_BOTH_OVERLAYS"] == "backend"
        assert os.environ["JARVIS_L_ONLY_GCP"] == "g"
        assert eb.shadowed()["JARVIS_L_BOTH_OVERLAYS"] == (str((repo / ".env.gcp").resolve()),)
        os.environ.pop("X_UNRELATED", None)

    def test_the_environment_beats_every_file_and_is_named_as_the_source(self, repo, monkeypatch):
        (repo / ".env").write_text("JARVIS_L_SHELL=root\n")
        (repo / "backend" / ".env").write_text("JARVIS_L_SHELL=backend\n")
        monkeypatch.setenv("JARVIS_L_SHELL", "shell")
        eb.load_env_once()
        assert os.environ["JARVIS_L_SHELL"] == "shell"
        assert eb.source_of("JARVIS_L_SHELL") == eb.ENVIRONMENT
        assert set(eb.shadowed()["JARVIS_L_SHELL"]) == {
            str((repo / ".env").resolve()), str((repo / "backend" / ".env").resolve())}

    def test_an_agreeing_value_is_not_reported_as_shadowed(self, repo):
        (repo / ".env").write_text("JARVIS_L_KEY=same\n")
        (repo / "backend" / ".env").write_text("JARVIS_L_KEY=same\n")
        eb.load_env_once()
        assert eb.shadowed() == {}

    def test_a_named_file_is_used_alone(self, repo, monkeypatch):
        named = repo / "named.env"
        named.write_text("JARVIS_L_KEY=named\n")
        (repo / "backend" / ".env").write_text("JARVIS_L_ONLY_BACKEND=b\n")
        monkeypatch.setenv("JARVIS_ENV_FILE", str(named))
        eb.load_env_once()
        assert os.environ["JARVIS_L_KEY"] == "named"
        assert "JARVIS_L_ONLY_BACKEND" not in os.environ
        assert eb.loaded_config_files() == [str(named.resolve())]

    def test_every_applied_file_is_part_of_the_identity_in_order(self, repo):
        (repo / ".env").write_text("JARVIS_L_KEY=r\n")
        (repo / ".env.gcp").write_text("JARVIS_L_ONLY_GCP=g\n")
        eb.load_env_once()
        assert eb.loaded_config_files() == [str((repo / ".env").resolve()),
                                            str((repo / ".env.gcp").resolve())]

    def test_only_overlays_still_configure(self, repo):
        (repo / "backend" / ".env").write_text("JARVIS_L_ONLY_BACKEND=b\n")
        assert eb.load_env_once() is True
        assert os.environ["JARVIS_L_ONLY_BACKEND"] == "b"

    def test_the_warning_names_names_and_files_never_values(self, repo, caplog):
        (repo / ".env").write_text("JARVIS_L_KEY=sk-funded-0001\n")
        (repo / "backend" / ".env").write_text("JARVIS_L_KEY=sk-stale-9999\n")
        with caplog.at_level("WARNING", logger="Jarvis.EnvBootstrap"):
            eb.load_env_once()
        text = caplog.text
        assert "JARVIS_L_KEY" in text and "backend" in text
        assert "sk-stale-9999" not in text and "sk-funded-0001" not in text

    def test_refresh_applies_an_edited_file_and_never_touches_the_environment(self, repo, monkeypatch):
        (repo / ".env").write_text("JARVIS_L_KEY=old\nJARVIS_L_SHELL=root\n")
        monkeypatch.setenv("JARVIS_L_SHELL", "shell")
        eb.load_env_once()
        assert eb.refresh() == ()                                   # nothing changed
        (repo / ".env").write_text("JARVIS_L_KEY=rotated\nJARVIS_L_SHELL=root2\n")
        assert eb.refresh() == ("JARVIS_L_KEY",)
        assert os.environ["JARVIS_L_KEY"] == "rotated"
        assert os.environ["JARVIS_L_SHELL"] == "shell"

    def test_refresh_lets_the_root_take_back_a_name_from_an_overlay(self, repo):
        (repo / "backend" / ".env").write_text("JARVIS_L_KEY=stale\n")
        eb.load_env_once()
        assert os.environ["JARVIS_L_KEY"] == "stale"
        (repo / ".env").write_text("JARVIS_L_KEY=funded\n")
        assert eb.refresh() == ("JARVIS_L_KEY",)
        assert os.environ["JARVIS_L_KEY"] == "funded"
        assert eb.source_of("JARVIS_L_KEY") == str((repo / ".env").resolve())
        assert "JARVIS_L_KEY" in eb.shadowed()

    def test_a_malformed_overlay_never_blocks_boot(self, repo):
        (repo / ".env").write_text("JARVIS_L_KEY=r\n")
        (repo / "backend" / ".env").write_bytes(b"\xff\xfe\x00garbage=\n=\n")
        eb.load_env_once()
        assert os.environ.get("JARVIS_L_KEY") in ("r", None)       # degraded, never raised
        eb.refresh()

    def test_source_of_an_unset_name_is_empty(self, repo):
        eb.load_env_once()
        assert eb.source_of("JARVIS_L_NEVER_SET_ANYWHERE") == ""

    def test_refresh_says_which_names_changed_and_is_silent_when_none_did(self, repo, caplog):
        (repo / ".env").write_text("JARVIS_L_KEY=a\nJARVIS_L_ONLY_GCP=a\n")
        eb.load_env_once()
        with caplog.at_level("INFO", logger="Jarvis.EnvBootstrap"):
            assert eb.refresh() == ()
        assert "re-read" not in caplog.text
        (repo / ".env").write_text("JARVIS_L_ONLY_GCP=b\nJARVIS_L_KEY=b\n")
        with caplog.at_level("INFO", logger="Jarvis.EnvBootstrap"):
            changed = eb.refresh()
        assert changed == ("JARVIS_L_KEY", "JARVIS_L_ONLY_GCP")       # sorted, whatever the file order
        assert "JARVIS_L_KEY" in caplog.text and "JARVIS_L_ONLY_GCP" in caplog.text

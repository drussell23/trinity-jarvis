"""Policy refusals at the one spawn seam, and the GCP account state remembered across boots.

A project with billing disabled refuses every billed call; ~45 places start
``gcloud`` directly, each a Cloud SDK interpreter started to be told so again,
and every boot learned the state anew. Now:

* ``spawn_seam``: hooks named by the policy are consulted, in memory, before
  any child is created; a refusal is ``SpawnRefusedByPolicyError`` (an
  ``OSError``), said once per hook and caller; a broken hook refuses nothing;
* ``gcp_spawn_policy``: billed gcloud groups (and gsutil, bq) are refused while
  ``gcp_account_state`` refuses them; auth/config/billing/info/--version never;
* ``gcp_account_state``: an account-level state is remembered (0600) with the
  project and a credentials digest, believed by the next process only while
  both match and its period lasts; ``recheck`` forgets it.

Every child these tests start is their own and harmless (``python -c pass``).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time

import pytest

from backend.core import gcp_account_state as acct
from backend.core import gcp_spawn_policy as gsp
from backend.core import spawn_seam

HARMLESS = [sys.executable, "-c", "pass"]
BILLING = type("E", (Exception,), {})("403 This API method requires billing to be enabled.")
SQL_GONE = type("E", (Exception,), {})("The Cloud SQL instance does not exist.")
POLICY = {"billed_subcommands": {"compute": None, "sql": "cloudsql", "run": None, "storage": None},
          "billed_programs": ["gsutil", "bq"],
          "always_allowed": ["auth", "config", "billing", "info", "version"],
          "release_tracks": ["alpha", "beta"]}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    acct.restart_for_tests()
    gsp.reset_for_tests()
    monkeypatch.setattr(spawn_seam, "_HOOKS", {})
    monkeypatch.setattr(spawn_seam, "_hooks_loaded", True)          # only what a test registers
    monkeypatch.setattr(spawn_seam, "_refusals_said", set())
    monkeypatch.setattr(acct, "_identity", lambda: ("proj-a", "digest-a"))
    yield
    acct.reset()
    gsp.reset_for_tests()


def _policy(monkeypatch, *, persist=True, spawn_policy=POLICY, ttl=60):
    from backend.core import policy_file
    sections = {"gcp_account": {"billing_block_ttl_s": ttl, "persist_account_block": persist,
                                "spawn_policy": spawn_policy}}
    monkeypatch.setattr(policy_file, "section", lambda name: sections.get(name, {}))
    monkeypatch.delenv("JARVIS_GCP_ACCOUNT_BLOCK_TTL_S", raising=False)


# -- the seam ------------------------------------------------------------------------------------------------

def _refuse_marked(argv):
    return "not this one" if "--refuse-me" in argv else None


def test_a_refused_child_is_never_created_and_the_error_says_why(monkeypatch):
    created = []
    monkeypatch.setattr(spawn_seam, "_spawner", lambda: created.append(1))
    spawn_seam.register_policy_hook("t", _refuse_marked)
    with pytest.raises(spawn_seam.SpawnRefusedByPolicyError) as raised:
        spawn_seam.spawn([*HARMLESS, "--refuse-me"])
    assert created == [] and isinstance(raised.value, PermissionError)
    assert (raised.value.hook, raised.value.reason) == ("t", "not this one")


def test_an_allowed_child_is_made_as_before():
    spawn_seam.register_policy_hook("t", _refuse_marked)
    proc = spawn_seam.spawn(HARMLESS)
    assert proc.wait(30) == 0


def test_a_hook_that_raises_refuses_nothing_and_is_said_once(caplog):
    def broken(argv):
        raise RuntimeError("hook bug")
    spawn_seam.register_policy_hook("broken", broken)
    assert spawn_seam.policy_refusal(HARMLESS) is None
    assert spawn_seam.spawn(HARMLESS).wait(30) == 0


def test_a_shell_line_is_read_as_its_words_and_an_unreadable_one_is_not_refused():
    spawn_seam.register_policy_hook("t", lambda argv: "no" if argv[:2] == ("gcloud", "compute") else None)
    assert spawn_seam.policy_refusal("gcloud compute instances list", shell=True) == ("t", "no")
    assert spawn_seam.policy_refusal("gcloud compute 'unbalanced", shell=True) is None
    assert spawn_seam.policy_refusal("gcloud compute", shell=False) is None          # one program name
    assert spawn_seam.policy_refusal([b"gcloud", b"compute"]) == ("t", "no")
    assert spawn_seam.policy_refusal(42) is None


def test_a_refusal_is_a_warning_once_per_hook_and_caller(monkeypatch, caplog):
    spawn_seam.register_policy_hook("t", _refuse_marked)
    caplog.set_level(logging.DEBUG, logger=spawn_seam.logger.name)
    for _ in range(3):
        with pytest.raises(spawn_seam.SpawnRefusedByPolicyError):
            spawn_seam.spawn([*HARMLESS, "--refuse-me"])
    warned = [r for r in caplog.records if r.levelno == logging.WARNING and "not started" in r.getMessage()]
    assert len(warned) == 1


def test_the_asyncio_path_refuses_too():
    spawn_seam.register_policy_hook("t", _refuse_marked)
    loop = spawn_seam.KernelEventLoop()
    try:
        with pytest.raises(spawn_seam.SpawnRefusedByPolicyError):
            loop.run_until_complete(asyncio.create_subprocess_exec(*HARMLESS, "--refuse-me"))
        proc = loop.run_until_complete(asyncio.create_subprocess_exec(*HARMLESS))
        assert loop.run_until_complete(proc.wait()) == 0
    finally:
        loop.close()


def test_the_bounded_runner_takes_a_refusal_as_unavailable_not_a_hang(monkeypatch):
    from backend.core import bounded_subprocess
    spawn_seam.register_policy_hook("t", _refuse_marked)
    assert bounded_subprocess.run_bounded([*HARMLESS, "--refuse-me"], timeout=10, key="t:refused") is None


def test_the_policy_names_the_hooks_and_they_are_loaded_once_with_their_prime(monkeypatch):
    from backend.core import policy_file
    import types
    primed = []
    mod = types.ModuleType("fake_hook_mod")
    mod.prime = lambda: primed.append(1)
    mod.refuses = _refuse_marked
    monkeypatch.setitem(sys.modules, "fake_hook_mod", mod)
    monkeypatch.setattr(policy_file, "section", lambda name: {"policy_hooks": ["fake_hook_mod:refuses",
                                                                              "no_such_mod:x"]})
    monkeypatch.setattr(spawn_seam, "_hooks_loaded", False)
    spawn_seam._load_policy_hooks()
    spawn_seam._load_policy_hooks()
    assert list(spawn_seam._HOOKS) == ["fake_hook_mod:refuses"] and primed == [1]


def test_install_loads_the_hooks_on_every_os(monkeypatch):
    loaded = []
    monkeypatch.setattr(spawn_seam, "_load_policy_hooks", lambda: loaded.append(1))
    monkeypatch.setattr(spawn_seam.sys, "platform", "win32")
    assert spawn_seam.install() is False and loaded == [1]


def test_the_shipped_policy_names_the_gcp_hook():
    from backend.core import policy_file
    assert "backend.core.gcp_spawn_policy:refuses" in policy_file.section("spawn")["policy_hooks"]
    assert gsp.parse(policy_file.section("gcp_account")["spawn_policy"]) is not None


# -- the GCP hook --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("argv, refused", [
    (["gcloud", "compute", "instances", "list"], True),
    (["/usr/local/bin/gcloud", "--project=p", "beta", "compute", "ssh", "vm"], True),
    (["C:\\SDK\\bin\\gcloud.cmd", "run", "deploy"], True),
    (["gcloud", "storage", "cp", "a", "gs://b"], True),
    (["gsutil", "ls"], True), (["bq", "query", "x"], True),
    (["gcloud", "auth", "login"], False), (["gcloud", "config", "get-value", "project"], False),
    (["gcloud", "billing", "accounts", "list"], False), (["gcloud", "info"], False),
    (["gcloud", "--version"], False), (["gcloud"], False), (["gcloud", "projects", "list"], False),
    (["git", "compute"], False), (["python3", "gcloud", "compute"], False),
])
def test_billed_calls_are_refused_while_billing_is_disabled_and_recovery_never(monkeypatch, argv, refused):
    _policy(monkeypatch)
    acct.note(BILLING, source="test")
    assert bool(gsp.refuses(argv)) is refused


def test_nothing_is_refused_while_the_account_answers(monkeypatch):
    _policy(monkeypatch)
    assert gsp.refuses(["gcloud", "compute", "instances", "list"]) is None


def test_a_service_state_refuses_only_that_service(monkeypatch):
    _policy(monkeypatch)
    acct.note(SQL_GONE, source="test")
    assert gsp.refuses(["gcloud", "sql", "instances", "describe", "x"])
    assert gsp.refuses(["gcloud", "compute", "instances", "list"]) is None


def test_always_allowed_wins_over_a_billed_entry(monkeypatch):
    _policy(monkeypatch, spawn_policy={**POLICY, "billed_subcommands": {**POLICY["billed_subcommands"], "auth": None}})
    acct.note(BILLING, source="test")
    assert gsp.refuses(["gcloud", "auth", "login"]) is None


@pytest.mark.parametrize("bad", [None, [], {"billed_subcommands": []}, {**POLICY, "always_allowed": "auth"},
                                 {**POLICY, "billed_subcommands": {"compute": 3}}, {**POLICY, "release_tracks": [""]},
                                 {k: v for k, v in POLICY.items() if k != "billed_programs"}])
def test_a_malformed_policy_refuses_nothing(monkeypatch, bad):
    _policy(monkeypatch, spawn_policy=bad)
    acct.note(BILLING, source="test")
    assert gsp.parse(bad) is None and gsp.refuses(["gcloud", "compute", "list"]) is None


def test_after_prime_the_hook_reads_no_file(monkeypatch):
    _policy(monkeypatch)
    acct.note(BILLING, source="test")
    acct.restart_for_tests()                                                 # a new process: remembered only
    gsp.prime()
    from backend.core import policy_file
    reads = []
    for owner, name in ((policy_file, "section"), (acct, "_identity"), (acct, "_store_path")):
        real = getattr(owner, name)
        monkeypatch.setattr(owner, name, lambda *a, _n=name, _r=real, **k: reads.append(_n) or _r(*a, **k))
    started = time.perf_counter()
    for _ in range(1000):
        assert gsp.refuses(["gcloud", "compute", "instances", "list"])
        assert gsp.refuses(["git", "status"]) is None
    assert (time.perf_counter() - started) / 2000 < 0.0005                   # well under a millisecond each
    assert reads == []


# -- remembered across boots ---------------------------------------------------------------------------------

def _store():
    return acct._store_path()


def test_billing_disabled_is_remembered_privately_with_what_it_was_true_of(monkeypatch):
    _policy(monkeypatch)
    acct.note(BILLING, source="firewall check")
    kept = json.loads(_store().read_text())["billing_disabled"]
    assert (kept["project_id"], kept["account_digest"], kept["source"]) == ("proj-a", "digest-a", "firewall check")
    assert kept["expires_at"] - kept["observed_at"] == pytest.approx(60)
    assert oct(_store().stat().st_mode & 0o777) == "0o600"


def test_the_next_boot_believes_it_without_asking(monkeypatch):
    _policy(monkeypatch)
    acct.note(BILLING, source="t")
    acct.restart_for_tests()                                                 # a new process
    assert acct.blocked() == "billing_disabled"
    assert gsp.refuses(["gcloud", "compute", "instances", "list"])


@pytest.mark.parametrize("now_true_of", [("proj-b", "digest-a"), ("proj-a", "digest-b")])
def test_another_project_or_other_credentials_do_not_believe_it(monkeypatch, now_true_of):
    _policy(monkeypatch)
    acct.note(BILLING, source="t")
    acct.restart_for_tests()
    monkeypatch.setattr(acct, "_identity", lambda: now_true_of)
    assert acct.blocked() is None
    assert "billing_disabled" not in json.loads(_store().read_text())           # and it is dropped


def test_a_lapsed_record_is_not_believed(monkeypatch):
    _policy(monkeypatch)
    acct.note(BILLING, source="t")
    kept = json.loads(_store().read_text())
    kept["billing_disabled"]["expires_at"] = time.time() - 1
    _store().write_text(json.dumps(kept))
    acct.restart_for_tests()
    assert acct.blocked() is None
    assert "billing_disabled" not in json.loads(_store().read_text())           # and it is dropped


def test_a_record_from_the_future_or_malformed_is_not_believed(monkeypatch):
    _policy(monkeypatch)
    _store().parent.mkdir(parents=True, exist_ok=True)
    _store().write_text(json.dumps({"billing_disabled": {"project_id": "proj-a", "account_digest": "digest-a",
                                                         "observed_at": time.time() + 3600,
                                                         "expires_at": time.time() + 7200},
                                    "cloud_sql_instance_missing": "junk"}))
    assert acct.blocked() is None and acct.blocked("cloudsql") is None
    _store().write_text("{not json")
    acct.restart_for_tests()
    assert acct.blocked() is None


def test_recheck_forgets_it_here_and_remembered(monkeypatch):
    _policy(monkeypatch)
    acct.note(BILLING, source="t")
    acct.recheck()
    assert acct.blocked() is None and json.loads(_store().read_text()) == {}
    acct.restart_for_tests()
    assert acct.blocked() is None


def test_the_recheck_command(monkeypatch, capsys):
    _policy(monkeypatch)
    acct.note(BILLING, source="t")
    assert acct.main(["recheck"]) == 0 and acct.blocked() is None
    assert acct.main(["nonsense"]) == 2


def test_an_answer_from_google_clears_the_remembered_state(monkeypatch):
    _policy(monkeypatch)
    acct.note(BILLING, source="t")
    acct.clear()
    assert json.loads(_store().read_text()) == {}


def test_a_service_state_is_not_remembered(monkeypatch):
    _policy(monkeypatch)
    acct.note(SQL_GONE, source="t")
    assert not _store().exists()


def test_with_persistence_off_nothing_is_written_or_read(monkeypatch):
    _policy(monkeypatch, persist=False)
    acct.note(BILLING, source="t")
    assert not _store().exists()


def test_the_period_is_the_operators_then_the_policys(monkeypatch):
    _policy(monkeypatch, ttl=120)
    assert acct.block_ttl_s() == 120
    monkeypatch.setenv("JARVIS_GCP_ACCOUNT_BLOCK_TTL_S", "30")
    assert acct.block_ttl_s() == 30
    monkeypatch.setenv("JARVIS_GCP_ACCOUNT_BLOCK_TTL_S", "-1")
    assert acct.block_ttl_s() == 120
    _policy(monkeypatch, ttl="x")
    assert acct.block_ttl_s() == acct._FALLBACK_TTL_S


def test_the_identity_is_the_project_and_a_digest_of_the_credentials(monkeypatch, tmp_path):
    monkeypatch.undo()                                                        # the real _identity
    from backend.core import gcp_auth
    creds = tmp_path / "creds.json"
    creds.write_text("{}")
    monkeypatch.setattr(gcp_auth, "credentials_file", lambda env=None: str(creds))
    monkeypatch.setattr(gcp_auth, "project_id", lambda env=None: "p1")
    first = acct._identity()
    creds.write_text('{"changed": 1}')
    assert first[0] == "p1" and len(first[1]) == 16 and acct._identity()[1] != first[1]
    monkeypatch.setattr(gcp_auth, "credentials_file", lambda env=None: None)
    assert acct._identity() == ("p1", "")


def test_reset_forgets_everything_and_does_not_read_the_file_again(monkeypatch):
    _policy(monkeypatch)
    acct.note(BILLING, source="t")
    acct.reset()
    assert acct.blocked() is None


def test_a_remembered_service_state_is_not_believed(monkeypatch):
    _policy(monkeypatch)
    _store().parent.mkdir(parents=True, exist_ok=True)
    _store().write_text(json.dumps({"cloud_sql_instance_missing": {
        "project_id": "proj-a", "account_digest": "digest-a", "observed_at": time.time() - 1,
        "expires_at": time.time() + 600}}))
    assert acct.blocked("cloudsql") is None


def test_every_hook_is_asked_until_one_refuses():
    spawn_seam.register_policy_hook("first", lambda argv: None)
    spawn_seam.register_policy_hook("second", _refuse_marked)
    assert spawn_seam.policy_refusal([*HARMLESS, "--refuse-me"]) == ("second", "not this one")

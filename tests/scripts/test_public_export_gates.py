"""The content gates and the target gate, each against the real policy.
Every credential here is built from tests.support.fake_credentials or drawn at
random in the test; none is real."""
from __future__ import annotations

import base64
import random

import pytest

from scripts.public_export import pii, policy as policy_file, secret_scan, target, workflows
from tests.support import fake_credentials as fake

POLICY = policy_file.load()


@pytest.fixture(scope="module")
def secrets() -> secret_scan.Gate:
    return secret_scan.Gate(POLICY)


def rules(found) -> list:
    return [(f.rule, f.line) for f in found]


def test_a_known_key_shape_is_found_on_its_line_and_its_value_is_not_kept(secrets):
    found = secrets.scan("a.py", f"x = 1\nkey = '{fake.AWS_ACCESS_KEY}'\n")
    assert ("aws_access_key", 2) in rules(found)
    assert all(fake.AWS_ACCESS_KEY not in f.render() and fake.AWS_ACCESS_KEY not in f.note for f in found)


def test_a_random_run_is_found_and_a_lockfile_integrity_digest_is_not(secrets):
    drawn = base64.b64encode(random.Random(5).randbytes(32)).decode()
    assert "random_token" in [f.rule for f in secrets.scan("a.txt", f"blob {drawn}\n")]
    lock = '"integrity": "sha512-' + base64.b64encode(random.Random(6).randbytes(64)).decode() + '"\n'
    assert secrets.scan("package-lock.json", lock) == []


def test_a_password_beside_a_secrets_name_is_found_and_a_placeholder_is_not(secrets):
    assert [f.rule for f in secrets.scan("c.env", "DB_PASSWORD=Xq7pLm2!vR9z\n")] == ["named_secret"]
    assert secrets.scan("c.env", "DB_PASSWORD=${DB_PASSWORD}\napi_key = os.environ['K']\n") == []


def test_one_place_is_one_finding_and_an_unreadable_file_is_a_finding(secrets, monkeypatch):
    found = secrets.scan("a.py", f"token = '{fake.GITHUB_TOKEN}'\n")
    assert len([f for f in found if f.line == 1]) == 1
    monkeypatch.setattr(secrets, "_shapes", lambda *a: 1 / 0)
    assert [f.rule for f in secrets.scan("a.py", "x")] == ["scanner_fault"]


def test_a_long_embedded_blob_is_judged_not_faulted(secrets):
    blob = base64.b64encode(random.Random(7).randbytes(8000)).decode()
    assert "scanner_fault" not in [f.rule for f in secrets.scan("n.ipynb", f'"image/png": "{blob}"\n')]


@pytest.mark.parametrize("text, rule", [
    ("open('/Users/alice/notes')", "home_folder"),
    ("url = 'file:///Users/alice/taxes.pdf'", "home_folder"),
    ("cd /home/bob/work", "home_folder"),
    (r"C:\Users\carol\Desktop", "windows_home_folder"),
    ("write to someone@gmail.com", "personal_mail"),
])
def test_a_persons_folder_or_mailbox_is_found(text, rule):
    assert rule in [f.rule for f in pii.Gate(POLICY).scan("d.md", text)]


@pytest.mark.parametrize("text", ["/Users/runner/work", "/home/user/app", "/Users/Shared/x", "ops@example.com",
                                  r"C:\Users\Public\x", "fetch(`${API}/automation/home/devices`)",
                                  "see /Users/.../repo", "under /Users/.jarvis"])
def test_a_placeholder_folder_or_a_work_address_is_not(text):
    assert pii.Gate(POLICY).scan("d.md", text) == []


def test_a_name_in_the_path_itself_is_found():
    assert [f.note for f in pii.Gate(POLICY).scan("docs/Users/dave/x.md", "")] == ["in the path"]
    assert [f.note for f in pii.Gate(POLICY).scan("Users/dave/x.md", "")] == ["in the path"]


GOOD = """on: [push]
permissions: {contents: read}
jobs:
  t:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@0123456789abcdef0123456789abcdef01234567
      - uses: ./ci/local
"""


def test_a_workflow_held_to_the_policy_passes():
    assert workflows.Gate(POLICY).lint(".github/workflows/tests.yml", GOOD) == []


@pytest.mark.parametrize("change, rule", [
    (("on: [push]", "on: [pull_request_target]"), "trigger_not_allowed"),
    (("{contents: read}", "{contents: write}"), "permissions_not_as_declared"),
    (("@0123456789abcdef0123456789abcdef01234567", "@v4"), "action_not_pinned"),
    (("ubuntu-latest", "self-hosted"), "runner_not_allowed"),
    (("    steps:", "    env: {T: ${{ secrets.T }}}\n    steps:"), "secret_reference"),
    (("on: [push]", "on: [push"), "unreadable"),
])
def test_a_workflow_that_steps_outside_the_policy_is_found(change, rule):
    assert rule in [f.rule for f in workflows.Gate(POLICY).lint(".github/workflows/t.yml", GOOD.replace(*change))]


def test_only_a_named_workflow_leaves():
    gate = workflows.Gate(POLICY)
    assert not gate.stripped(".github/workflows/tests.yml")
    assert gate.stripped(".github/workflows/deploy.yml")


def answers(**over):
    told = {"total_count": 0, "approval_policy": "all_external_contributors"}
    told.update(over)
    return lambda endpoint: told


def test_a_target_with_nothing_to_take_passes():
    assert target.Gate(POLICY, ask=answers()).check("o/r") == []


def test_a_target_with_a_secret_or_open_fork_runs_is_refused():
    assert {f.rule for f in target.Gate(POLICY, ask=answers(total_count=2)).check("o/r")} == {"not_zero"}
    assert [f.rule for f in target.Gate(POLICY, ask=answers(approval_policy="first_time_contributors")).check("o/r")] \
        == ["setting_not_as_declared"]


def test_an_unanswered_question_or_no_target_is_a_finding():
    def down(endpoint):
        raise OSError("offline")
    assert {f.rule for f in target.Gate(POLICY, ask=down).check("o/r")} == {"unanswered"}
    assert [f.rule for f in target.Gate(POLICY, ask=answers()).check(None)] == ["no_target_declared"]


def test_in_source_code_only_a_string_literal_beside_a_secrets_name_counts(secrets):
    code = "def f(self):\n    token=Reader2.load(cfg).strip()\n    api_key = 'Xq7pLm2!vR9z'\n"
    assert rules(secrets.scan("pkg/mod.py", code)) == [("named_secret", 3)]


def test_the_same_code_in_a_file_that_is_not_source_keeps_every_value(secrets):
    assert "named_secret" in [f.rule for f in secrets.scan("notes.txt", "token=Reader2.load(cfg).strip()\n")]


def test_source_the_tokenizer_cannot_read_keeps_every_value(secrets):
    broken = "token=Reader2.load(cfg).strip()\nx = '''never closed\n"
    assert ("named_secret", 1) in rules(secrets.scan("pkg/broken.py", broken))


def test_a_lookup_named_key_is_not_a_secret_and_an_environment_key_is(secrets):
    assert secrets.scan("refs.json", '{"key": "Vaswani2017-Attention"}\n') == []
    assert [f.rule for f in secrets.scan("c.env", "SERPER_KEY=Xq7pLm2!vR9z\n")] == ["named_secret"]


def drawn_name(seed: int, length: int = 40) -> str:
    """A run of letters and digits drawn at random: a valid identifier, and random by any measure."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    rng = random.Random(seed)
    return rng.choice(alphabet[:52]) + "".join(rng.choice(alphabet) for _ in range(length - 1))


def test_in_source_code_a_run_that_is_one_identifier_is_a_name_and_the_same_run_in_a_string_is_not(secrets):
    name = drawn_name(11)
    assert "random_token" in [f.rule for f in secrets.scan("notes.txt", f"see {name}\n")]
    assert secrets.scan("pkg/mod.py", f"class {name}:\n    pass\n") == []
    assert ("random_token", 1) in rules(secrets.scan("pkg/mod.py", f"blob = '{name}'\n"))
    assert ("random_token", 1) in rules(secrets.scan("pkg/mod.py", f"# {name}\n"))


def test_an_identifier_run_in_source_the_tokenizer_cannot_read_is_still_found(secrets):
    name = drawn_name(12)
    assert ("random_token", 1) in rules(secrets.scan("pkg/broken.py", f"class {name}:\nx = '''never closed\n"))


def test_source_without_a_final_newline_is_read_not_faulted(secrets):
    found = secrets.scan("pkg/mod.py", f"class {drawn_name(13)}:\n    blob = '{drawn_name(14)}'")
    assert rules(found) == [("random_token", 2)]


@pytest.mark.parametrize("password", ["${GH_TOKEN}", "$GH_TOKEN", "{{ gh_token }}", "{token}", "<GH_TOKEN>", "%s", "%(token)s"])
def test_a_url_whose_password_is_only_a_templates_field_is_a_template(secrets, password):
    assert secrets.scan("run.sh", f"git clone https://x-access-token:{password}@github.com/o/r\n") == []


@pytest.mark.parametrize("password", ["Xq7pLm2vR9z", "TOKEN", "${GH_TOKEN}Xq7p", "{{gh_token}", "x$GH_TOKEN"])
def test_a_url_with_anything_concrete_where_the_password_goes_is_still_found(secrets, password):
    found = secrets.scan("run.sh", f"git clone https://x-access-token:{password}@github.com/o/r\n")
    assert ("url_credentials", 1) in rules(found)


def notebook(cells) -> str:
    import json
    return json.dumps({"cells": cells, "nbformat": 4}, indent=1, ensure_ascii=False) + "\n"


def picture(seed: int) -> str:
    return base64.b64encode(random.Random(seed).randbytes(600)).decode()


def test_a_notebooks_picture_output_is_pixels_and_the_same_run_elsewhere_in_it_is_not(secrets):
    blob = picture(21)
    pictured = notebook([{"cell_type": "code", "source": ["x = 1\n"],
                          "outputs": [{"output_type": "display_data", "data": {"image/png": blob}}]}])
    assert secrets.scan("a.ipynb", pictured) == []
    run = drawn_name(22)
    for cell in ({"cell_type": "code", "source": [f"key = '{run}'\n"], "outputs": []},
                 {"cell_type": "code", "source": [], "outputs": [{"output_type": "stream", "name": "stdout", "text": [run]}]},
                 {"cell_type": "markdown", "source": [run]}):
        assert "random_token" in [f.rule for f in secrets.scan("a.ipynb", notebook([cell]))]


@pytest.mark.parametrize("kind, value", [("image/svg+xml", "<svg>{run}</svg>"), ("image/png", "not base64 {run}"),
                                         ("text/plain", "{run}")])
def test_a_notebook_output_that_is_not_a_base64_picture_is_read(secrets, kind, value):
    cell = {"cell_type": "code", "source": [], "outputs": [{"output_type": "display_data",
                                                           "data": {kind: value.format(run=drawn_name(23))}}]}
    assert "random_token" in [f.rule for f in secrets.scan("a.ipynb", notebook([cell]))]


def test_a_picture_in_a_notebook_that_does_not_parse_or_is_not_a_notebook_is_read(secrets):
    blob = picture(24)
    broken = notebook([{"cell_type": "code", "source": [], "outputs": [{"data": {"image/png": blob}}]}])[:-3]
    assert "random_token" in [f.rule for f in secrets.scan("a.ipynb", broken)]
    assert "random_token" in [f.rule for f in secrets.scan("a.json", notebook([{"outputs": [{"data": {"image/png": blob}}]}]))]


def test_an_actions_pinned_commit_is_a_reference_and_the_same_run_elsewhere_is_not(secrets):
    pin = random.Random(7).randbytes(20).hex()
    assert secrets.scan(".github/workflows/t.yml", f"      - uses: actions/checkout@{pin} # v4\n") == []
    assert "random_token" in [f.rule for f in secrets.scan(".github/workflows/t.yml", f"      - run: echo {pin}\n")]
    assert "random_token" in [f.rule for f in secrets.scan("a.txt", f"uses = {pin}\n")]


def test_a_job_may_add_a_read_grant_and_no_other():
    def job_asks(grant: str) -> list:
        changed = GOOD.replace("    runs-on: ubuntu-latest", f"    permissions: {{{grant}}}\n    runs-on: ubuntu-latest")
        return [f.rule for f in workflows.Gate(POLICY).lint(".github/workflows/t.yml", changed)]
    assert job_asks("contents: read, actions: read") == []
    assert "job_widens_permissions" in job_asks("actions: write")
    assert "job_widens_permissions" in job_asks("contents: write")
    assert "job_widens_permissions" in job_asks("id-token: write")


@pytest.mark.parametrize("runs_on, allowed", [
    ("xcode-27", True),
    ("${{ matrix.runner }}", True),
    ("${{ needs.plan.outputs.native_runner }}", True),
    ("${{ inputs.runner }}", False),
    ("${{ matrix.runner }}-x", False),
    ("[self-hosted, macos]", False),
])
def test_a_runner_is_one_the_policy_names_or_an_expression_it_names(runs_on, allowed):
    found = workflows.Gate(POLICY).lint(".github/workflows/t.yml", GOOD.replace("ubuntu-latest", runs_on))
    assert ("runner_not_allowed" not in [f.rule for f in found]) is allowed


def test_a_target_a_runner_of_ours_could_reach_is_refused():
    def told(endpoint):
        return {"total_count": 1 if endpoint.endswith("/actions/runners") else 0,
                "approval_policy": "all_external_contributors"}
    found = target.Gate(POLICY, ask=told).check("o/r")
    assert [f.rule for f in found] == ["not_zero"] and "self_hosted_runners" in found[0].render()


ACTION = """name: a
runs:
  using: composite
  steps:
    - uses: actions/setup-python@0123456789abcdef0123456789abcdef01234567
    - run: echo hi
      shell: bash
"""


@pytest.mark.parametrize("change, rule", [
    (("@0123456789abcdef0123456789abcdef01234567", "@v5"), "action_not_pinned"),
    (("echo hi", "echo ${{ secrets.T }}"), "secret_reference"),
    (("runs:", "runs: [x"), "unreadable"),
])
def test_a_local_action_is_held_to_the_workflow_rules(change, rule):
    gate = workflows.Gate(POLICY)
    assert gate.lint(".github/actions/a/action.yml", ACTION) == []
    assert rule in [f.rule for f in gate.lint(".github/actions/a/action.yml", ACTION.replace(*change))]


def test_a_workflow_names_the_local_actions_it_calls():
    calls = GOOD + "      - uses: ./.github/actions/shard\n"
    assert workflows.Gate(POLICY).local_actions(calls) == [".github/actions/shard", "ci/local"]

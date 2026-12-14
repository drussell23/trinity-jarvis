"""One Keychain service and one set of accounts for every reader of a device's
pairing, and no pairing in anything the Apple build tracks.

The service is named once in ``brain_selection_policy.yaml``; project.yml copies
it into a build setting that each app's Info.plist reads, because a built app
cannot read the repository's policy. These tests are what keeps the copies equal,
and what keeps a credential from coming back into a scheme (2026-12-13: a real
device secret sat in project.yml and the generated .xcscheme).
"""
from __future__ import annotations

import plistlib
import re
from pathlib import Path

import pytest
import yaml

from backend.core import policy_file
from brainstem import credentials

ROOT = Path(__file__).resolve().parents[2]
APPLE = ROOT / "JARVIS-Apple"
PROJECT = yaml.safe_load((APPLE / "project.yml").read_text())
SWIFT_STORE = (APPLE / "JARVISKit/Sources/JARVISKit/Auth/KeychainStore.swift").read_text()
SETTING = "JARVIS_KEYCHAIN_SERVICE"
CREDENTIAL_VARIABLES = re.compile(r"JARVIS_(?:DEVICE_ID|DEVICE_SECRET|VERCEL_URL)\b")


def found(pattern: str, text: str, flags: int = 0) -> str:
    match = re.search(pattern, text, flags)
    assert match, pattern
    return match.group(1)


def service() -> str:
    return policy_file.section("security")["device_secret_keychain_service"]


def apps():
    return sorted(name for name, target in PROJECT["targets"].items() if target.get("type") == "application")


def test_the_project_and_the_generated_project_name_the_policys_service():
    assert PROJECT["settings"]["base"][SETTING] == service()
    generated = (APPLE / "JARVIS-Apple.xcodeproj/project.pbxproj").read_text()
    named = set(re.findall(rf"\b{SETTING} = ([^;]+);", generated))
    assert named == {service()}
    declared = {PROJECT["targets"][app]["settings"]["base"]["INFOPLIST_FILE"] for app in apps()}
    assert set(re.findall(r"\bINFOPLIST_FILE = ([^;]+);", generated)) == declared


@pytest.mark.parametrize("app", apps())
def test_each_app_reads_the_service_from_its_info_plist(app):
    plist_path = PROJECT["targets"][app]["settings"]["base"]["INFOPLIST_FILE"]
    info = plistlib.loads((APPLE / plist_path).read_bytes())
    key = found(r'serviceInfoKey = "([^"]+)"', SWIFT_STORE)
    assert info[key] == f"$({SETTING})"


def test_the_apps_and_the_brainstem_read_the_same_accounts():
    enum = found(r"enum DeviceCredentialKey[^{]*\{(.*?)\n\}", SWIFT_STORE, re.S)
    assert tuple(re.findall(r'case \w+ = "([^"]+)"', enum)) == credentials.ACCOUNTS


def test_no_scheme_carries_a_device_credential():
    declared = [variable for scheme in PROJECT.get("schemes", {}).values()
                for variable in ((scheme.get("run") or {}).get("environmentVariables") or {})]
    assert not [v for v in declared if CREDENTIAL_VARIABLES.match(v)]
    for scheme in APPLE.glob("**/*.xcscheme"):
        assert not CREDENTIAL_VARIABLES.search(scheme.read_text()), scheme.relative_to(ROOT)

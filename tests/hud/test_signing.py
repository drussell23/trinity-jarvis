"""No signing Team ID is tracked (desktop_distribution.md D7, section 6.3).

Every Apple target's DEVELOPMENT_TEAM is $(JARVIS_DEVELOPMENT_TEAM), which
JARVIS-Apple/Signing.xcconfig defines -- empty unless this machine's untracked
Signing.local.xcconfig names a team, or CI passes the variable to xcodebuild.
The generated project agrees with project.yml.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APPLE = ROOT / "JARVIS-Apple"
TEAM = re.compile(r"\b[A-Z0-9]{10}\b")
VARIABLE = "$(JARVIS_DEVELOPMENT_TEAM)"


def test_the_project_names_its_team_only_through_the_variable() -> None:
    spec = (APPLE / "project.yml").read_text(encoding="utf-8")
    teams = re.findall(r"DEVELOPMENT_TEAM:\s*(\S+)", spec)
    assert teams == [VARIABLE]                                    # once, for every target
    assert re.search(r"configFiles:\s*\n\s+Debug: Signing.xcconfig\s*\n\s+Release: Signing.xcconfig", spec)
    project = (APPLE / "JARVIS-Apple.xcodeproj" / "project.pbxproj").read_text(encoding="utf-8")
    values = set(re.findall(r"(?:DEVELOPMENT_TEAM|DevelopmentTeam) = ([^;]+);", project))
    assert values == {f'"{VARIABLE}"'}
    assert project.count("baseConfigurationReference") >= 2      # the project's Debug and Release


def test_the_tracked_config_names_no_team_and_the_local_one_is_ignored() -> None:
    config = (APPLE / "Signing.xcconfig").read_text(encoding="utf-8")
    settings = [ln for ln in config.splitlines() if ln.strip() and not ln.lstrip().startswith("//")]
    assert settings == ["JARVIS_DEVELOPMENT_TEAM =", '#include? "Signing.local.xcconfig"']
    ignored = subprocess.run(["git", "check-ignore", "-q", "JARVIS-Apple/Signing.local.xcconfig"], cwd=ROOT)
    assert ignored.returncode == 0
    tracked = subprocess.run(["git", "ls-files", "JARVIS-Apple"], cwd=ROOT, capture_output=True, text=True,
                             check=True).stdout.split("\n")
    assert "JARVIS-Apple/Signing.local.xcconfig" not in tracked

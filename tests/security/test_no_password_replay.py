"""No new code stores, fetches or types the macOS login password.

The rule (operator, 2026-08-07; ``backend/security/credential_eradication.py``
is where it is written down): JARVIS never holds the login password. It does not
keep it in the keychain, read it back, or type it into the lock screen. Voice
unlock is rebuilt on a voice-gated Secure Enclave token instead.

``test_credential_eradication.py`` guards the four modules that used to be the
live unlock path, and leaves "ad-hoc debug scripts" alone on purpose. That gap
is how ``test_password_typing.py`` (a script that fetched the stored password
and typed it) lived on until it was deleted on 2026-11-20. This guard covers the
whole tracked tree:

* **Sites.** A tracked source file that names the eradicated keychain item (the
  coordinates come from ``eradicated_credentials()``, not from here), drives the
  password typer, passes the password to a child, or is *named* for password
  typing or storage is a site. The sites that exist today are parked voice-unlock
  code, which the operator keeps (2026-11-16), plus a few one-off scripts. Each
  is listed in ``FENCE`` with why. The measured set must equal the fence exactly.
  A new site fails. So does a fixed one, until its entry is removed, so the fence
  only ever shrinks.
* **Scanner exemptions.** A CodeQL ``paths-ignore`` glob or a gitleaks allowlist
  path that covers a site hides it from the scanners. Only fenced sites marked
  ``exempt`` may be covered, so a new exemption for a password file fails, and so
  does an exemption for a file that no longer exists.
"""
from __future__ import annotations

import fnmatch
import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, FrozenSet, Iterator, List, Optional, Set, Tuple

import yaml

from backend.security.credential_eradication import eradicated_credentials

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Where the rule is written down, its own tests and this guard: they name the
#: shapes in order to forbid them.
AUTHORITIES = frozenset({
    "backend/security/credential_eradication.py",
    "tests/security/test_credential_eradication.py",
    "tests/security/test_no_password_replay.py",
    "tests/security/test_password_scripts_refuse.py",
})

#: Files that can run: code, shell and CI workflows. Prose (docs, Markdown)
#: may describe the old design; it cannot run it.
SOURCE = re.compile(r"\.(py|pyw|sh|bash|zsh|command|m|mm|h|c|swift|js|ts|applescript|ya?ml)$")

#: A file named for typing, fetching or storing the login password.
PASSWORD_NAME = re.compile(r"password_typ|typ(?:e|ing)_password|unlock_password|unlock_pass\b", re.I)

#: Driving the password typer, or handing the password to a child process.
TYPER = re.compile(r"\bsecure_password_typer\b|\bSecurePasswordTyper\b|\bJARVIS_UNLOCK_PASS\b")

CODEQL = ".github/workflows/codeql-analysis.yml"
GITLEAKS = ".gitleaks.toml"

PARKED = "parked voice unlock, kept by operator decision 2026-11-16"
ONE_OFF = "one-off script outside backend/voice_unlock; awaiting the operator's keep/gut/delete decision"


@dataclass(frozen=True)
class Site:
    kinds: FrozenSet[str]          # "keychain", "typer", "name"
    why: str
    exempt: bool = False           # a scanner exemption may cover it


def _site(*kinds: str, why: str, exempt: bool = False) -> Site:
    return Site(frozenset(kinds), why, exempt)


FENCE: Dict[str, Site] = {
    # --- parked voice unlock (backend/voice_unlock, backend/voice) -------------
    "backend/voice_unlock/secure_password_typer.py": _site(
        "typer", "name", exempt=True,
        why=PARKED + "; gutted: every typing entry point raises through credential_eradication"),
    "backend/voice_unlock/intelligent_voice_unlock_service.py": _site("keychain", "typer", exempt=True, why=PARKED),
    "backend/voice_unlock/enable_screen_unlock.sh": _site(
        "keychain", why=PARKED + "; gutted 2026-11-20: refuses at its first line, the old body is unreachable"),
    "backend/voice_unlock/setup_voice_unlock.py": _site("keychain", why=PARKED),
    "backend/voice_unlock/startup_integration.py": _site("keychain", why=PARKED),
    "backend/voice_unlock/test_complete_system.sh": _site("keychain", why=PARKED),
    "backend/voice_unlock/objc/security/JARVISScreenUnlockManager.m": _site("keychain", why=PARKED),
    "backend/voice_unlock/objc/server/websocket_server.py": _site("keychain", why=PARKED),
    "backend/voice/voice_unlock_integration.py": _site("keychain", why=PARKED),
    # --- CI end-to-end unlock suites -----------------------------------------
    ".github/workflows/unlock-integration-e2e.yml": _site(
        "keychain", "typer",
        why="CI: checks the eradicated item is ABSENT on the runner; runs when the typer file changes"),
    ".github/workflows/complete-unlock-test-suite.yml": _site(
        "typer", why="CI: runs when the typer file changes"),
    ".github/workflows/scripts/unlock_integration_e2e_test.py": _site(
        "typer", exempt=True, why=PARKED + " (its CI suite; gitleaks skips .github/workflows/scripts/)"),
    # --- archived records ----------------------------------------------------
    "backend/tests/archive/legacy/test_automated_unlock_flow.py": _site(
        "keychain", exempt=True, why="archived legacy test, kept as a record (both scanners skip archives)"),
    # --- one-off scripts at the top level and in backend/ --------------------
    "update_unlock_password.py": _site(
        "name", why="gutted 2026-11-20: refuses through credential_eradication (a site by its name only)"),
    "backend/fix_unlock_password.py": _site(
        "name", why="gutted 2026-11-20: refuses through credential_eradication (a site by its name only)"),
    "test_voice_biometric_unlock_e2e.py": _site("typer", exempt=True, why=ONE_OFF),
    "test_voice_unlock_pipeline.py": _site("keychain", why=ONE_OFF),
}


def _tracked() -> List[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=REPO_ROOT, check=True,
                         capture_output=True, text=True).stdout
    return [p for p in out.split("\0") if p]


def _kinds(rel: str, text: str) -> Set[str]:
    kinds: Set[str] = set()
    for service, account in (c.coordinates for c in eradicated_credentials()):
        if service in text and (account in text or "find-generic-password" in text
                                or "add-generic-password" in text):
            kinds.add("keychain")
    if TYPER.search(text):
        kinds.add("typer")
    if PASSWORD_NAME.search(Path(rel).name):
        kinds.add("name")
    return kinds


def measure(files: Optional[List[str]] = None) -> Dict[str, FrozenSet[str]]:
    """Every tracked source file that is a site, with what makes it one."""
    found: Dict[str, FrozenSet[str]] = {}
    for rel in _tracked() if files is None else files:
        if rel in AUTHORITIES or not SOURCE.search(rel):
            continue
        path = REPO_ROOT / rel
        if not path.is_file():
            continue
        kinds = _kinds(rel, path.read_text(errors="ignore"))
        if kinds:
            found[rel] = frozenset(kinds)
    return found


def _codeql_globs() -> Iterator[str]:
    workflow = yaml.safe_load((REPO_ROOT / CODEQL).read_text())

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "paths-ignore" and isinstance(value, list):
                    yield from (str(v) for v in value)
                else:
                    yield from walk(value)
        elif isinstance(node, list):
            for item in node:
                yield from walk(item)
        elif isinstance(node, str) and "paths-ignore" in node:
            # The CodeQL config is often inlined as a YAML string under `config:`.
            yield from walk(yaml.safe_load(node))

    yield from walk(workflow)


def _gitleaks_paths() -> List[str]:
    config = tomllib.loads((REPO_ROOT / GITLEAKS).read_text())
    return list(config.get("allowlist", {}).get("paths", []))


def _exempting(path: str) -> List[Tuple[str, str]]:
    """The scanner exemptions that cover ``path``: (scanner, pattern)."""
    hits = [("codeql", g) for g in _codeql_globs()
            if fnmatch.fnmatch(path, g) or fnmatch.fnmatch(path, g.rstrip("/") + "/*")
            or (g.startswith("**/") and fnmatch.fnmatch(Path(path).name, g[3:]))]
    hits += [("gitleaks", p) for p in _gitleaks_paths() if re.search(p, path)]
    return hits


# --- the fence --------------------------------------------------------------

def test_the_tree_holds_exactly_the_fenced_sites() -> None:
    measured = measure()
    new = {p: sorted(k) for p, k in measured.items() if p not in FENCE}
    gone = sorted(p for p in FENCE if p not in measured)
    changed = {p: (sorted(FENCE[p].kinds), sorted(k)) for p, k in measured.items()
               if p in FENCE and FENCE[p].kinds != k}
    assert not new, ("code that stores, fetches or types the macOS login password (the 2026-08-07 "
                     "rule; backend/security/credential_eradication.py). Unlock through the voice-gated "
                     "token instead:\n  " + "\n  ".join(f"{p}: {k}" for p, k in sorted(new.items())))
    assert not gone, ("no longer a site: remove from FENCE so it cannot come back:\n  " + "\n  ".join(gone))
    assert not changed, ("a fenced site changed what it does (fenced, measured):\n  "
                         + "\n  ".join(f"{p}: {v}" for p, v in sorted(changed.items())))


def test_password_typing_scripts_and_tests_are_gone_for_good() -> None:
    """(a) The script deleted on 2026-11-20 does not come back, under any name."""
    tracked = set(_tracked())
    assert "test_password_typing.py" not in tracked
    reborn = sorted(p for p in tracked if re.search(r"password_typ|typ(?:e|ing)_password", Path(p).name, re.I)
                    and p not in FENCE and p not in AUTHORITIES and SOURCE.search(p))
    assert not reborn, f"a password-typing script or test is back: {reborn}"


def test_scanner_exemptions_cover_only_fenced_exempt_sites() -> None:
    """(b) No CodeQL or gitleaks exemption hides an unfenced password site."""
    measured = measure()
    hidden = {p: _exempting(p) for p in measured}
    unexpected = {p: h for p, h in hidden.items() if h and not (p in FENCE and FENCE[p].exempt)}
    stale = sorted(p for p, site in FENCE.items() if site.exempt and not hidden.get(p))
    assert not unexpected, ("a scanner exemption hides a password site:\n  "
                            + "\n  ".join(f"{p}: {h}" for p, h in sorted(unexpected.items())))
    assert not stale, f"marked exempt but no exemption covers it any more; clear `exempt`: {stale}"


def test_no_exemption_names_a_password_file_that_is_not_there() -> None:
    """An exemption for a deleted password file is how one comes back unscanned."""
    tracked = _tracked()
    for scanner, pattern in [("codeql", g) for g in _codeql_globs()] + [("gitleaks", p) for p in _gitleaks_paths()]:
        if not PASSWORD_NAME.search(pattern):
            continue
        covered = [p for p in tracked if re.search(pattern, p)] if scanner == "gitleaks" else \
                  [p for p in tracked if fnmatch.fnmatch(p, pattern)]
        assert covered, f"{scanner} exempts {pattern!r}, which matches no tracked file: remove it"


# --- the detectors themselves -------------------------------------------------

def test_the_detectors_catch_each_shape() -> None:
    (service, account), = [c.coordinates for c in eradicated_credentials()][:1]
    samples = {
        "a.py": f"subprocess.run(['security', 'find-generic-password', '-s', '{service}', '-w'])",
        "b.sh": f"security add-generic-password -s {service} -a {account} -w \"$P\"",
        "c.py": "from backend.voice_unlock.secure_password_typer import type_password_securely",
        "d.py": "env['JARVIS_UNLOCK_PASS'] = secret",
        "tools/retype_unlock_password.py": "print('hi')",
    }
    expect = {"a.py": {"keychain"}, "b.sh": {"keychain"}, "c.py": {"typer"}, "d.py": {"typer"},
              "tools/retype_unlock_password.py": {"name"}}
    for rel, text in samples.items():
        assert _kinds(rel, text) == expect[rel], rel
    for rel, text in {"e.py": f"LABEL = '{service}'  # the app's bundle id",
                      "f.md": "", "g.py": "password = getpass.getpass()  # a database password"}.items():
        assert not _kinds(rel, text), rel


def test_prose_is_not_a_site() -> None:
    assert not SOURCE.search("backend/voice_unlock/SECURE_PASSWORD_TYPER.md")
    assert SOURCE.search(".github/workflows/unlock-integration-e2e.yml")


def test_the_exemption_matcher_reads_both_scanners() -> None:
    assert any("_deprecated_" in g for g in _codeql_globs()), "CodeQL paths-ignore not found"
    assert "backend/voice_unlock/secure_password_typer.py" in _gitleaks_paths()
    assert ("gitleaks", "backend/voice_unlock/secure_password_typer.py") in \
        _exempting("backend/voice_unlock/secure_password_typer.py")

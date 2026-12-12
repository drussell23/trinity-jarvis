"""code_signing - a code identity that stays the same when the kernel rebuilds.

WHY
---
The Swift build signs ``jarvis-audiod`` ad hoc. An ad hoc signature's
designated requirement is its code hash (``cdhash H"..."``), and every build
has a new one. macOS gives a Keychain item's access to the designated
requirement of each program the operator allowed. So every rebuild of the
daemon was a stranger to its own item, the "JARVIS voiceprint ledger anchor"
(``LedgerAnchor.swift``), and macOS asked for the login password again.
The item kept a list of six earlier builds, each trusted by one hash
(2026-11-23).

Signed by a developer identity with a designated requirement that names the
identifier and the signing team, every build of the daemon is the same
program to macOS. The operator allows it once ("Always Allow"), and later
rebuilds are trusted without a prompt.

WHICH IDENTITY
--------------
* ``JARVIS_CODESIGN_IDENTITY`` names one (its SHA-1 or its name, as
  ``security find-identity`` prints it). ``-`` means ad hoc on purpose.
* Otherwise the valid code signing identities in the Keychain whose
  certificate belongs to the team, preferring a Developer ID. The team is
  ``JARVIS_DEVELOPMENT_TEAM``, else this machine's untracked
  ``JARVIS-Apple/Signing.local.xcconfig`` (the HUD's setting, D7: no team ID
  is tracked). With no team set, the team that every identity shares, when
  they all share one.
* Otherwise ad hoc, as before, with the reason logged once.

Signing never fails a build. A product that cannot be signed still runs
signed ad hoc, and the log says why. A signature is written into a copy, which
is checked and then renamed over the product, so a running daemon keeps its
own file.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from backend.core.owned_process import float_env

logger = logging.getLogger("JARVIS.CodeSigning")

IDENTITY_ENV = "JARVIS_CODESIGN_IDENTITY"
TEAM_ENV = "JARVIS_DEVELOPMENT_TEAM"
AD_HOC = "-"

_IDENTITY_LINE = re.compile(r'\)\s+([0-9A-F]{40})\s+"([^"]+)"')
_TEAM_SETTING = re.compile(rf"^\s*{TEAM_ENV}\s*=\s*([A-Za-z0-9]+)\s*(?://.*)?$", re.MULTILINE)
# A team ID: ten upper-case letters or digits (Apple's format).
_TEAM_ID = re.compile(r"^[A-Z0-9]{10}$")


@dataclass(frozen=True)
class Identity:
    sha1: str
    name: str
    team: str            # the certificate's organizational unit; '' when unread


@dataclass(frozen=True)
class Resolution:
    identity: Optional[Identity]
    reason: str          # why it is this identity, or why it is ad hoc


def timeout_s() -> float:
    """``JARVIS_CODESIGN_TIMEOUT_S``: one ``codesign`` or ``security`` call.
    A Keychain that asks for its password on screen is waited on this long,
    then given up (the product stays signed ad hoc)."""
    return float_env("JARVIS_CODESIGN_TIMEOUT_S", 60.0, 1.0, log=logger)


def _run(argv: Sequence[str]):
    from backend.core.bounded_subprocess import run_bounded
    # Outside the breaker: these calls are rare (once per build), and a
    # refused one would leave the product ad hoc for no reason it could name.
    return run_bounded(list(argv), timeout=timeout_s(), text=True, breaker=False)


def parse_identities(text: str) -> List[Tuple[str, str]]:
    """``(sha1, name)`` for each line ``security find-identity`` prints."""
    return _IDENTITY_LINE.findall(text or "")


def configured_team(apple_root: Optional[Path] = None) -> str:
    """The signing team this machine names: ``JARVIS_DEVELOPMENT_TEAM``, else
    ``Signing.local.xcconfig`` beside ``JARVIS-Apple/Signing.xcconfig``. ''
    when neither names one."""
    team = (os.environ.get(TEAM_ENV) or "").strip()
    if team:
        return team
    if apple_root is None:
        apple_root = Path(__file__).resolve().parents[2] / "JARVIS-Apple"
    try:
        text = (apple_root / "Signing.local.xcconfig").read_text(encoding="utf-8")
    except OSError:
        return ""
    found = _TEAM_SETTING.findall(text)
    return found[-1] if found else ""


def certificate_team(pem: str) -> str:
    """The organizational unit of a certificate's subject (Apple puts the
    team ID there); '' when it cannot be read."""
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        cert = x509.load_pem_x509_certificate(pem.encode("ascii"))
        units = cert.subject.get_attributes_for_oid(NameOID.ORGANIZATIONAL_UNIT_NAME)
        return str(units[0].value) if units else ""
    except Exception as exc:  # noqa: BLE001 -- unreadable: the identity is not chosen by team
        logger.debug("[CodeSigning] certificate not read: %s", exc)
        return ""


def _team_of(sha1: str, name: str) -> str:
    done = _run(["security", "find-certificate", "-a", "-Z", "-p", "-c", name])
    if done is None or done.returncode != 0:
        return ""
    # Blocks: "SHA-256 hash: ...\nSHA-1 hash: <sha1>\n-----BEGIN CERTIFICATE-----...".
    for block in re.split(r"(?=^SHA-256 hash:)", done.stdout or "", flags=re.MULTILINE):
        if re.search(rf"^SHA-1 hash:\s*{sha1}\s*$", block, flags=re.MULTILINE | re.IGNORECASE):
            pem = re.search(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", block, flags=re.DOTALL)
            return certificate_team(pem.group(0)) if pem else ""
    return ""


def identities() -> List[Identity]:
    """The valid code signing identities in the Keychain, with their teams."""
    done = _run(["security", "find-identity", "-v", "-p", "codesigning"])
    if done is None or done.returncode != 0:
        return []
    return [Identity(sha1, name, _team_of(sha1, name)) for sha1, name in parse_identities(done.stdout or "")]


def _preference(identity: Identity) -> int:
    # Developer ID is the distributable identity; every other kind is equal.
    return 0 if identity.name.startswith("Developer ID Application") else 1


def choose(found: Sequence[Identity], *, explicit: str, team: str) -> Resolution:
    """Which of *found* signs, by the rules in the module docstring."""
    if explicit == AD_HOC:
        return Resolution(None, f"{IDENTITY_ENV}={AD_HOC} asks for ad hoc signing")
    if explicit:
        for identity in found:
            if explicit in (identity.sha1, identity.name) and identity.team:
                return Resolution(identity, f"named by {IDENTITY_ENV}")
        return Resolution(None, f"{IDENTITY_ENV} names no valid identity with a readable team in the Keychain")
    usable = [i for i in found if _TEAM_ID.match(i.team)]
    if not usable:
        return Resolution(None, "no valid code signing identity in the Keychain")
    if team:
        usable = [i for i in usable if i.team == team]
        if not usable:
            return Resolution(None, "no valid code signing identity in the Keychain belongs to the configured team")
        why = "the configured team's identity"
    else:
        teams = {i.team for i in usable}
        if len(teams) != 1:
            return Resolution(None, f"identities of {len(teams)} teams and none configured ({TEAM_ENV})")
        why = "the one team in the Keychain"
    return Resolution(sorted(usable, key=_preference)[0], why)


_RESOLVED: Optional[Resolution] = None
_LOCK = threading.Lock()


def resolve() -> Resolution:
    """The identity this process signs with, worked out once."""
    global _RESOLVED
    with _LOCK:
        if _RESOLVED is None:
            if not shutil.which("codesign") or not shutil.which("security"):
                _RESOLVED = Resolution(None, "codesign or security is not installed")
            else:
                explicit = (os.environ.get(IDENTITY_ENV) or "").strip()
                _RESOLVED = choose(identities() if explicit != AD_HOC else [], explicit=explicit,
                                   team=configured_team())
            if _RESOLVED.identity is None:
                logger.info("[CodeSigning] signing ad hoc: %s", _RESOLVED.reason)
        return _RESOLVED


def reset() -> None:
    """Forget the identity (tests; a Keychain that changed)."""
    global _RESOLVED
    with _LOCK:
        _RESOLVED = None


def requirement(identifier: str, team: str) -> str:
    """What a build must be to be the same program: this identifier, signed
    through Apple's chain by a certificate of this team."""
    return f'identifier "{identifier}" and anchor apple generic and certificate leaf[subject.OU] = "{team}"'


def satisfies(path: Path, identifier: str, team: str) -> bool:
    """*path* is validly signed and is the program :func:`requirement` names."""
    done = _run(["codesign", "--verify", "--strict", f"-R={requirement(identifier, team)}", str(path)])
    return done is not None and done.returncode == 0


def operator_signed() -> Tuple[str, ...]:
    """Code identifiers only the operator's own release identity signs (policy
    ``owner_authority.operator_signed_identifiers``, Item 6 decision 7)."""
    from backend.core import policy_file
    raw = policy_file.section("owner_authority").get("operator_signed_identifiers")
    return tuple(str(name) for name in raw) if isinstance(raw, (list, tuple)) else ()


def ensure_signed(path: Path, identifier: str) -> str:
    """Sign the bare executable *path* as *identifier* with the resolved
    identity, unless it already is, or unless only the operator signs it
    (:func:`operator_signed`). Returns what happened, for the log.
    NEVER raises."""
    try:
        if identifier in operator_signed():
            return (f"not signed ({identifier} is signed only by the operator's release identity: "
                    "owner_authority.operator_signed_identifiers)")
        resolution = resolve()
        identity = resolution.identity
        if identity is None:
            return f"ad hoc ({resolution.reason})"
        if satisfies(path, identifier, identity.team):
            return "already signed by its team"
        staged = path.with_name(f".{path.name}.signing-{os.getpid()}")
        try:
            shutil.copy2(path, staged)
            done = _run(["codesign", "--force", "--sign", identity.sha1, "--identifier", identifier,
                         "--preserve-metadata=entitlements", "--timestamp=none",
                         f"-r=designated => {requirement(identifier, identity.team)}", str(staged)])
            if done is None:
                return f"ad hoc (codesign did not finish within {timeout_s():.0f}s; is the Keychain locked?)"
            if done.returncode != 0:
                said = (done.stderr or "").strip().splitlines()
                return f"ad hoc (codesign: {said[-1] if said else f'exit {done.returncode}'})"
            if not satisfies(staged, identifier, identity.team):
                return "ad hoc (the signed copy did not verify)"
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)
        return f"signed by {identity.name} ({resolution.reason})"
    except Exception as exc:  # noqa: BLE001 -- signing is never the reason a product is missing
        logger.warning("[CodeSigning] %s not signed: %s", path, exc)
        return f"ad hoc ({exc})"


__all__ = ["AD_HOC", "IDENTITY_ENV", "Identity", "Resolution", "TEAM_ENV", "certificate_team", "choose",
           "configured_team", "ensure_signed", "identities", "operator_signed", "parse_identities", "requirement", "reset",
           "resolve", "satisfies", "timeout_s"]

"""Every build of the audio daemon is the same program to macOS (backend.core.code_signing).

An ad hoc signature is trusted by its code hash, which every build changes,
so the Keychain asked for the login password after each rebuild of
jarvis-audiod. Signed by the machine's team with a requirement that names
the identifier and the team, a rebuild is the program the operator allowed.

Nothing here runs codesign or security, or reads the Keychain: the commands
are answered by stand-ins that record them.
"""
from __future__ import annotations

import asyncio
import datetime
import os
import subprocess
from pathlib import Path
from typing import Any, Iterator, List, Optional

import pytest

from backend.core import code_signing as cs
from backend.core import native_build as nb

TEAM = "ABCDE12345"
OTHER = "ZZZZZ99999"
DEV = cs.Identity("A" * 40, "Apple Development: Someone (PERSON0001)", TEAM)
DIST = cs.Identity("B" * 40, "Developer ID Application: Someone (ABCDE12345)", TEAM)
FOREIGN = cs.Identity("C" * 40, "Apple Development: Other (PERSON0002)", OTHER)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.delenv(cs.IDENTITY_ENV, raising=False)
    monkeypatch.delenv(cs.TEAM_ENV, raising=False)
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path / "logs"))
    cs.reset()
    yield
    cs.reset()


# -- which identity ----------------------------------------------------------

def test_the_configured_teams_identity_signs_and_a_developer_id_is_preferred() -> None:
    chosen = cs.choose([FOREIGN, DEV, DIST], explicit="", team=TEAM)
    assert chosen.identity == DIST
    assert cs.choose([FOREIGN, DEV], explicit="", team=TEAM).identity == DEV


def test_no_identity_of_the_configured_team_is_ad_hoc_never_another_teams() -> None:
    chosen = cs.choose([FOREIGN], explicit="", team=TEAM)
    assert chosen.identity is None and "configured team" in chosen.reason


def test_with_no_team_configured_the_one_team_in_the_keychain_signs() -> None:
    assert cs.choose([DEV, DIST], explicit="", team="").identity == DIST
    ambiguous = cs.choose([DEV, FOREIGN], explicit="", team="")
    assert ambiguous.identity is None and "2 teams" in ambiguous.reason


def test_an_identity_whose_team_cannot_be_read_is_never_chosen() -> None:
    unread = cs.Identity("D" * 40, "Apple Development: Unread (X)", "")
    assert cs.choose([unread], explicit="", team="").identity is None
    assert cs.choose([unread], explicit=unread.sha1, team="").identity is None


def test_the_operator_names_an_identity_or_asks_for_ad_hoc() -> None:
    assert cs.choose([DEV, DIST], explicit=DEV.sha1, team="").identity == DEV
    assert cs.choose([DEV, DIST], explicit=DEV.name, team=OTHER).identity == DEV
    assert cs.choose([DEV], explicit="nobody", team="").identity is None
    assert cs.choose([DEV], explicit=cs.AD_HOC, team=TEAM).identity is None


def test_ad_hoc_on_purpose_reads_nothing_from_the_keychain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(cs.IDENTITY_ENV, cs.AD_HOC)
    monkeypatch.setattr(cs, "identities", lambda: pytest.fail("the Keychain was read"))
    assert cs.resolve().identity is None


def test_the_team_comes_from_the_environment_else_the_local_xcconfig(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    assert cs.configured_team(tmp_path) == ""                                  # no file
    (tmp_path / "Signing.local.xcconfig").write_text(
        f"// This machine's signing team\n// {cs.TEAM_ENV} = {OTHER}\n{cs.TEAM_ENV} = {TEAM}  // mine\n")
    assert cs.configured_team(tmp_path) == TEAM                                # the comment is not a setting
    monkeypatch.setenv(cs.TEAM_ENV, OTHER)
    assert cs.configured_team(tmp_path) == OTHER                               # CI's value wins


def test_identities_are_read_as_security_prints_them() -> None:
    out = (f'  1) {DEV.sha1} "{DEV.name}"\n  2) {DIST.sha1} "{DIST.name}"\n'
           '     2 valid identities found\n')
    assert cs.parse_identities(out) == [(DEV.sha1, DEV.name), (DIST.sha1, DIST.name)]
    assert cs.parse_identities("     0 valid identities found\n") == []


def test_the_team_is_the_certificates_organizational_unit() -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Apple Development: Someone"),
                      x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, TEAM)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    assert cs.certificate_team(cert.public_bytes(serialization.Encoding.PEM).decode()) == TEAM
    assert cs.certificate_team("not a certificate") == ""


# -- signing -----------------------------------------------------------------

class Codesign:
    """Answers codesign: a file is "signed by the team" once it was signed."""

    def __init__(self, *, sign_ok: bool = True, hangs: bool = False) -> None:
        self.calls: List[List[str]] = []
        self.signed: set = set()
        self.sign_ok, self.hangs = sign_ok, hangs

    def __call__(self, argv: List[str]) -> Optional[subprocess.CompletedProcess]:
        self.calls.append(list(argv))
        path = Path(argv[-1])
        if "--verify" in argv:
            ok = path.read_bytes() == b"signed"
            return subprocess.CompletedProcess(argv, 0 if ok else 1, "", "")
        if self.hangs:
            return None
        if not self.sign_ok:
            return subprocess.CompletedProcess(argv, 1, "", "error: The specified item could not be found in the keychain.\n")
        path.write_bytes(b"signed")
        return subprocess.CompletedProcess(argv, 0, "", "")


def _team_signs(monkeypatch: pytest.MonkeyPatch, codesign: Codesign) -> None:
    monkeypatch.setattr(cs, "resolve", lambda: cs.Resolution(DEV, "the configured team's identity"))
    monkeypatch.setattr(cs, "_run", codesign)


def test_a_product_is_signed_as_its_identifier_and_team_in_a_copy_put_in_its_place(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    product = tmp_path / "jarvis-audiod"
    product.write_bytes(b"ad hoc")
    product.chmod(0o755)
    inode = product.stat().st_ino
    codesign = Codesign()
    _team_signs(monkeypatch, codesign)
    outcome = cs.ensure_signed(product, "jarvis-audiod")
    assert outcome.startswith("signed by") and product.read_bytes() == b"signed"
    assert product.stat().st_ino != inode                                   # replaced, never rewritten in place
    assert os.access(product, os.X_OK)
    [sign] = [c for c in codesign.calls if "--sign" in c]
    assert Path(sign[-1]) != product                                        # the copy was signed
    assert sign[sign.index("--sign") + 1] == DEV.sha1
    assert sign[sign.index("--identifier") + 1] == "jarvis-audiod"
    designated = [a for a in sign if a.startswith("-r=")]
    assert designated == [f"-r=designated => {cs.requirement('jarvis-audiod', TEAM)}"]
    assert "cdhash" not in designated[0] and f'"{TEAM}"' in designated[0]
    assert list(tmp_path.iterdir()) == [product]                            # no copy left behind


def test_a_product_already_signed_by_its_team_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    product = tmp_path / "jarvis-audiod"
    product.write_bytes(b"signed")
    codesign = Codesign()
    _team_signs(monkeypatch, codesign)
    assert cs.ensure_signed(product, "jarvis-audiod") == "already signed by its team"
    assert all("--verify" in c for c in codesign.calls)


@pytest.mark.parametrize("codesign", [Codesign(sign_ok=False), Codesign(hangs=True)], ids=["refused", "hung"])
def test_a_signature_that_cannot_be_made_leaves_the_product_as_it_was(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codesign: Codesign) -> None:
    product = tmp_path / "jarvis-audiod"
    product.write_bytes(b"ad hoc")
    _team_signs(monkeypatch, codesign)
    outcome = cs.ensure_signed(product, "jarvis-audiod")
    assert outcome.startswith("ad hoc (") and product.read_bytes() == b"ad hoc"
    assert list(tmp_path.iterdir()) == [product]


def test_a_signed_copy_that_does_not_verify_is_not_put_in_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    product = tmp_path / "jarvis-audiod"
    product.write_bytes(b"ad hoc")
    codesign = Codesign()

    def wrong_team(argv: List[str]) -> Any:
        done = codesign(argv)
        if "--sign" in argv:
            Path(argv[-1]).write_bytes(b"someone else")
        return done
    _team_signs(monkeypatch, codesign)
    monkeypatch.setattr(cs, "_run", wrong_team)
    assert cs.ensure_signed(product, "jarvis-audiod") == "ad hoc (the signed copy did not verify)"
    assert product.read_bytes() == b"ad hoc" and list(tmp_path.iterdir()) == [product]


def test_with_no_identity_the_product_stays_ad_hoc_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    product = tmp_path / "jarvis-audiod"
    product.write_bytes(b"ad hoc")
    monkeypatch.setattr(cs, "resolve", lambda: cs.Resolution(None, "no valid code signing identity in the Keychain"))
    monkeypatch.setattr(cs, "_run", lambda argv: pytest.fail("codesign ran"))
    assert cs.ensure_signed(product, "jarvis-audiod") == "ad hoc (no valid code signing identity in the Keychain)"


# -- the kernel's build ------------------------------------------------------

def test_the_audio_daemon_is_signed_as_the_identifier_its_keychain_item_trusts() -> None:
    assert nb.audio_daemon().signing_identifier == "jarvis-audiod"


def test_only_the_daemons_macos_gives_permissions_to_are_signed_each_as_itself() -> None:
    """A build signed otherwise is another program to macOS: its permissions would be asked for again."""
    signed = {n: nb.ARTIFACTS[n]().signing_identifier for n in nb.ARTIFACTS if nb.ARTIFACTS[n]().signing_identifier}
    assert signed == {"jarvis-audiod": "jarvis-audiod", "jarvis-sightd": "jarvis-sightd"}


def _signed_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> nb.Artifact:
    monkeypatch.setenv("JARVIS_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setenv("JARVIS_NATIVE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv(nb.PRIORITY_ENV, "normal")
    nb.reset_builder()
    pkg = tmp_path / "pkg"
    (pkg / "Sources").mkdir(parents=True)
    (pkg / "out").mkdir()
    (pkg / "Sources" / "main.swift").write_text("print(1)\n")
    built = pkg / "out" / "product"

    def product() -> Optional[Path]:
        return built if built.is_file() and os.access(built, os.X_OK) else None

    return nb.Artifact(name="thing", title="the thing", product=product, sources=(pkg / "Sources",),
                       command=("sh", "-c", "printf 'ad hoc' > out/product && chmod +x out/product"), cwd=pkg,
                       tools=("sh",), expected=lambda: built, signing_identifier="thing")


def test_a_build_is_signed_before_it_is_kept_in_the_cache_and_a_restore_is_signed(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    codesign = Codesign()
    _team_signs(monkeypatch, codesign)
    artifact = _signed_artifact(tmp_path, monkeypatch)
    assert asyncio.run(nb.ensure(artifact)).built
    assert artifact.product().read_bytes() == b"signed"
    [entry] = (tmp_path / "cache" / "thing").iterdir()
    assert (entry / "product").read_bytes() == b"signed"                    # the cache keeps it as it runs
    artifact.product().unlink()
    restored = asyncio.run(nb.ensure(artifact))
    assert restored.reason.startswith("restored") and artifact.product().read_bytes() == b"signed"


def test_a_current_product_signed_ad_hoc_is_signed_without_a_rebuild(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    artifact = _signed_artifact(tmp_path, monkeypatch)
    monkeypatch.setattr(cs, "resolve", lambda: cs.Resolution(None, "no identity yet"))
    assert asyncio.run(nb.ensure(artifact)).built
    assert artifact.product().read_bytes() == b"ad hoc"
    codesign = Codesign()                                                   # an identity appears
    _team_signs(monkeypatch, codesign)
    result = asyncio.run(nb.ensure(artifact))
    assert result.reason == "current" and not result.built
    assert artifact.product().read_bytes() == b"signed"


def test_the_cache_tells_products_signed_by_different_teams_apart(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    artifact = _signed_artifact(tmp_path, monkeypatch)
    current = nb.fingerprint(artifact)
    monkeypatch.setattr(cs, "resolve", lambda: cs.Resolution(DEV, "team"))
    mine = nb.cache_key(artifact, current)
    monkeypatch.setattr(cs, "resolve", lambda: cs.Resolution(FOREIGN, "team"))
    theirs = nb.cache_key(artifact, current)
    monkeypatch.setattr(cs, "resolve", lambda: cs.Resolution(None, "ad hoc"))
    unsigned = nb.cache_key(artifact, current)
    assert len({mine, theirs, unsigned}) == 3 and all((mine, theirs, unsigned))
    plain = nb.Artifact(**{**artifact.__dict__, "signing_identifier": ""})
    monkeypatch.setattr(cs, "resolve", lambda: pytest.fail("an unsigned artifact asked for an identity"))
    assert nb.cache_key(plain, current)


def test_a_product_inside_a_bundle_is_left_to_its_own_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe = tmp_path / "Face.app" / "Contents" / "MacOS" / "Face"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    artifact = nb.Artifact(name="face", title="the face", product=lambda: exe, sources=(), command=("true",),
                           cwd=tmp_path, signing_identifier="face")
    monkeypatch.setattr(cs, "ensure_signed", lambda *a: pytest.fail("a bundle's executable was re-signed"))
    assert nb.sign_product(artifact) == ""


def test_an_identifier_only_the_operator_signs_is_never_signed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import policy_file
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name: {"operator_signed_identifiers": ["the-signer"]} if name == "owner_authority" else real(name))
    monkeypatch.setattr(cs, "resolve", lambda: pytest.fail("an identity was chosen"))
    monkeypatch.setattr(cs, "_run", lambda argv: pytest.fail("codesign ran"))
    exe = tmp_path / "the-signer"
    exe.write_bytes(b"\xcf\xfa\xed\xfe")
    said = cs.ensure_signed(exe, "the-signer")
    assert said.startswith("not signed (the-signer is signed only by the operator's release identity")
    assert exe.read_bytes() == b"\xcf\xfa\xed\xfe"
    assert cs.operator_signed() == ("the-signer",)


def test_the_operator_signed_list_comes_from_the_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "jarvis-owner-authority" in cs.operator_signed()                    # the shipped policy
    from backend.core import policy_file
    real = policy_file.section
    for broken in ({}, {"operator_signed_identifiers": "the-signer"}):
        monkeypatch.setattr(policy_file, "section", lambda name, b=broken: dict(b) if name == "owner_authority" else real(name))
        assert cs.operator_signed() == ()

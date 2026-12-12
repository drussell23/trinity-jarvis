"""attachment_admission -- the one authority on whether a file may become an attachment.

Every producer of an attachment asks here, and gets one answer: the REPL's
``/attach``, the ``@path`` mention, the intake hoist and
``Attachment.from_file`` (which any other producer calls). Before this, each
producer ran its own subset of the checks: the REPL matched the protected-path
list against the path AS TYPED while ``isfile`` and the reader followed links,
so a link named ``bug.png`` pointing into ``.ssh/`` was sent with the target's
bytes; the hoist ran no protected-path check at all; the type came from the
name, so a PDF named ``.png`` went out as an image (paper §114.8, 4/11/13).

:func:`admit_file`, in order:

* **resolve** -- a relative path is taken under the repository root (no root:
  refused), then ``os.path.realpath``, which follows every link of a chain and
  collapses ``..``;
* **protect** -- ``tool_executor._is_protected_path``, the protection
  authority (case-folded, ``..``-collapsed through ``path_protection``), is
  asked about the path as typed, the real path, and the real path relative to
  the root when it lies inside it. A check that cannot run refuses;
* **size** -- a regular file of at most ``attachments.max_file_bytes``, read
  through a bounded read (a huge file is never loaded to be hashed);
* **type** -- told from the bytes (``attachments.signatures``); a name whose
  extension says another type is refused;
* **hash** -- over the very bytes that were checked.

At send time the provider serializer reads through
``Attachment.read_bytes_verified`` and checks the type again, so a file
changed after admission is withheld rather than sent under its old hash.

Every bound and list is the policy's ``attachments`` section; a key missing or
malformed raises ``ValueError`` naming it, and every caller treats that as a
refusal (fail closed). This module never imports ``Attachment``: it answers
about files; ``op_context`` builds the record.
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

SECTION = "attachments"


class AttachmentRefused(ValueError):
    """A file the authority will not admit, or an attachment it will not send. ``str()`` is why."""


class AttachmentMissing(AttachmentRefused, FileNotFoundError):
    """The file is not there (or is not a regular file)."""


@dataclass(frozen=True)
class Policy:
    """The ``attachments`` section, checked."""
    max_file_bytes: int
    max_operation_bytes: int
    request_media_bytes: Mapping[str, int]
    provider_types: Mapping[str, Tuple[str, ...]]
    signatures: Mapping[str, Tuple[Tuple[int, bytes], ...]]
    said_ops_max: int


@dataclass(frozen=True)
class Admitted:
    """A file the authority admitted: where it really is, what it is, and its identity."""
    real_path: str
    mime_type: str
    hash8: str
    size: int


@dataclass(frozen=True)
class SendRules:
    """What one provider may be sent (:func:`send_rules`)."""
    provider: str
    types: Tuple[str, ...]
    request_bytes: int
    max_file_bytes: int
    policy: Policy


# -- policy ---------------------------------------------------------------------------------------

def _positive(section: Mapping[str, Any], key: str) -> int:
    value = section.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{SECTION}.{key} is not a positive whole number in the policy")
    return value


def _per_provider(section: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = section.get(key)
    if not isinstance(value, dict) or not value:
        raise ValueError(f"{SECTION}.{key} is not a mapping of provider to value in the policy")
    return value


def _signatures(section: Mapping[str, Any]) -> Dict[str, Tuple[Tuple[int, bytes], ...]]:
    raw = _per_provider(section, "signatures")
    out: Dict[str, Tuple[Tuple[int, bytes], ...]] = {}
    for mime, pairs in raw.items():
        try:
            out[str(mime)] = tuple((int(at), bytes.fromhex(str(hexed))) for at, hexed in pairs)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{SECTION}.signatures.{mime} is not a list of [offset, hex] pairs") from exc
        if not out[str(mime)] or any(at < 0 or not sig for at, sig in out[str(mime)]):
            raise ValueError(f"{SECTION}.signatures.{mime} is not a list of [offset, hex] pairs")
    return out


def _types(section: Mapping[str, Any], known: Sequence[str]) -> Dict[str, Tuple[str, ...]]:
    out: Dict[str, Tuple[str, ...]] = {}
    for provider, types in _per_provider(section, "provider_types").items():
        if not isinstance(types, list) or any(t not in known for t in types):
            raise ValueError(f"{SECTION}.provider_types.{provider} names a type with no signature")
        out[str(provider)] = tuple(types)
    return out


def policy() -> Policy:
    """The checked ``attachments`` section. Raises ``ValueError`` naming the bad key."""
    from backend.core import policy_file
    section = policy_file.section(SECTION)
    if not section:
        raise ValueError(f"the policy has no {SECTION} section")
    signatures = _signatures(section)
    media = {str(k): v for k, v in _per_provider(section, "request_media_bytes").items()}
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in media.values()):
        raise ValueError(f"{SECTION}.request_media_bytes has a value that is not a positive whole number")
    return Policy(
        max_file_bytes=_positive(section, "max_file_bytes"),
        max_operation_bytes=_positive(section, "max_operation_bytes"),
        request_media_bytes=media,
        provider_types=_types(section, tuple(signatures)),
        signatures=signatures,
        said_ops_max=_positive(section, "said_ops_max"),
    )


def send_rules(provider: str) -> SendRules:
    """What *provider* may be sent. Raises ``ValueError`` when the policy does not say."""
    pol = policy()
    if provider not in pol.provider_types or provider not in pol.request_media_bytes:
        raise ValueError(f"{SECTION}.provider_types / request_media_bytes do not name {provider!r}")
    return SendRules(provider, pol.provider_types[provider], pol.request_media_bytes[provider],
                     pol.max_file_bytes, pol)


# -- type -----------------------------------------------------------------------------------------

def sniff(head: bytes, pol: Policy) -> Optional[str]:
    """The type *head* (a file's first bytes) is, by the policy's signatures; None when none matches."""
    for mime, pairs in pol.signatures.items():
        if all(head[at:at + len(sig)] == sig for at, sig in pairs):
            return mime
    return None


def _head_len(pol: Policy) -> int:
    return max(at + len(sig) for pairs in pol.signatures.values() for at, sig in pairs)


def check_type(data: bytes, mime: str, pol: Policy) -> None:
    """Refuse unless *data* is a *mime* file by its bytes."""
    found = sniff(data[:_head_len(pol)], pol)
    if found != mime:
        raise AttachmentRefused(f"its bytes are {found or 'no allowed type'}, not {mime}")


def _type_of(head: bytes, real: str, pol: Policy) -> str:
    mime = sniff(head, pol)
    if mime is None:
        raise AttachmentRefused(f"its bytes are none of {sorted(pol.signatures)}")
    from backend.core.ouroboros.governance.op_context import _ATTACHMENT_EXT_TO_MIME
    named = _ATTACHMENT_EXT_TO_MIME.get(os.path.splitext(real)[1].lower())
    if named is not None and named != mime:
        raise AttachmentRefused(f"its name says {named} but its bytes are {mime}")
    return mime


# -- path -----------------------------------------------------------------------------------------

def _resolve(path: object, repo_root: Optional[object]) -> Tuple[str, str]:
    """(the path as typed, made absolute; its real path). Refuses a relative path with no root."""
    if not isinstance(path, str) or not path.strip():
        raise AttachmentRefused("no path was given")
    typed = os.path.expanduser(path.strip())
    if not os.path.isabs(typed):
        if not repo_root:
            raise AttachmentRefused(f"{path!r} is relative and there is no repository root to read it under")
        typed = os.path.join(str(repo_root), typed)
    real = os.path.realpath(typed)
    if not os.path.isfile(real):
        raise AttachmentMissing(f"{path!r} is not a file that exists")
    return typed, real


def _inside(real: str, repo_root: Optional[object]) -> Optional[str]:
    """*real* relative to the root's real path, when it lies inside it."""
    if not repo_root:
        return None
    root = os.path.realpath(str(repo_root))
    try:
        if os.path.commonpath([root, real]) != root:
            return None
    except ValueError:  # another drive (Windows): not inside
        return None
    return os.path.relpath(real, root)


def _refuse_protected(path: object, typed: str, real: str, repo_root: Optional[object]) -> None:
    """Ask the protection authority about every name the file goes by; refuse on any hit."""
    names = [str(path), typed, real, _inside(real, repo_root)]
    try:
        from backend.core.ouroboros.governance.tool_executor import _is_protected_path
        for name in dict.fromkeys(n for n in names if n):
            reason = _is_protected_path(name)
            if reason:
                raise AttachmentRefused(f"protected path: {reason}")
    except AttachmentRefused:
        raise
    except Exception as exc:  # noqa: BLE001 -- a check that cannot run refuses
        raise AttachmentRefused(f"the protected-path check could not run ({exc}); refusing") from exc


def _read_checked(real: str, pol: Policy) -> Tuple[bytes, str, int]:
    """(first bytes, sha256 hex, size) of *real*, reading at most one byte past the cap."""
    digest, size, head = hashlib.sha256(), 0, b""
    with open(real, "rb") as fh:
        while True:
            chunk = fh.read(min(1 << 20, pol.max_file_bytes + 1 - size))
            if not chunk:
                break
            head = head or chunk[:_head_len(pol)]
            digest.update(chunk)
            size += len(chunk)
            if size > pol.max_file_bytes:
                raise AttachmentRefused(f"it is over the {pol.max_file_bytes}-byte cap for one file")
    return head, digest.hexdigest(), size


def admit_file(path: object, *, repo_root: Optional[object] = None) -> Admitted:
    """Admit *path* as an attachment, or raise :class:`AttachmentRefused` saying why.

    Blocking (it reads the file): call it off the event loop."""
    try:
        pol = policy()
    except ValueError as exc:
        raise AttachmentRefused(f"attachment policy unreadable: {exc}") from exc
    typed, real = _resolve(path, repo_root)
    _refuse_protected(path, typed, real, repo_root)
    head, digest, size = _read_checked(real, pol)
    return Admitted(real_path=real, mime_type=_type_of(head, real, pol), hash8=digest[:8], size=size)


# -- the operation's record ------------------------------------------------------------------------

_said_lock = threading.Lock()
_said: "OrderedDict[str, set]" = OrderedDict()


def _first_time(op_id: str, key: Tuple[str, ...], keep: int) -> bool:
    with _said_lock:
        seen = _said.setdefault(op_id, set())
        _said.move_to_end(op_id)
        while len(_said) > keep:
            _said.popitem(last=False)
        if key in seen:
            return False
        seen.add(key)
        return True


def record(op_id: object, *, what: str, verdict: str, reason: str, provider: str = "",
           hash8: str = "", mime: str = "") -> bool:
    """Say on the operation's record that an attachment was *verdict* (refused / withheld), and why:
    a WARNING line keyed ``op=<op_id>`` and an ``op.attachment`` event on the spine. Each
    (attachment, provider, reason) is said once per operation. False when it was said before."""
    op = str(op_id or "") or "-"
    try:
        keep = policy().said_ops_max
    except ValueError:
        keep = 1  # the policy is already being refused by name; still say this once
    if not _first_time(op, (what, hash8, provider, verdict, reason), keep):
        return False
    logger.warning("[Attachments] %s op=%s %s%s hash8=%s mime=%s: %s", verdict, op, what,
                   f" provider={provider}" if provider else "", hash8 or "-", mime or "-", reason)
    from backend.core.ouroboros.governance import op_events
    op_events.attachment(op, f"{what} {verdict}{' for ' + provider if provider else ''}: {reason}",
                         {"verdict": verdict, "what": what, "provider": provider,
                          "hash8": hash8, "mime": mime, "reason": reason})
    return True


def reset_for_tests() -> None:
    with _said_lock:
        _said.clear()


__all__ = [
    "Admitted", "AttachmentMissing", "AttachmentRefused", "Policy", "SendRules",
    "admit_file", "check_type", "policy", "record", "reset_for_tests", "send_rules", "sniff",
]

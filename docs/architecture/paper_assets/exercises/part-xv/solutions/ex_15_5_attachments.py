"""Exercise 15.5 — the attachment admission authority, the Attachment record and provider
serialization (§84, §85, §114.8). Reference solution.

Reimplement the one authority every producer of an attachment asks
(``admit_file``, backend/core/ouroboros/governance/attachment_admission.py:147-261), the
``Attachment`` record whose ``from_file`` goes through it (op_context.py:607-794), the check in
``OperationContext.with_attachments`` (op_context.py:2193-2236), and ``_serialize_attachments``
(providers.py:1740-1873) with its kill switch (:1379-1382). The bounds, the provider types and
the format signatures are the policy's ``attachments`` section
(brain_selection_policy.yaml:1223-1249), copied below as ``POLICY``. Then write the two ways the
providers splice blocks into the user message and the content conversion J-Prime's vision server
applies on receipt (jarvis-prime/vision_server.py:159-176).

Left out: reading the policy file (and its fail-closed checks), the protection authority itself
(``tool_executor._is_protected_path``: a small stand-in is given, and every function that asks
takes the check as ``is_protected``), the folder list and the screen gate behind a picture's approval
(``approve_picture`` takes both as callables), the per-operation byte bound and ``admit_attachments``, the
operation's record of what was refused or withheld, the context hash, logging and HTTP.
Code references are to jarvis ``228c008665``, except ``approve_picture``, which follows
``_operator_approval`` (providers.py:1882 at ``6cb13aea1b``). Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xv -k ex_15_5
Use only the standard library.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import time
from dataclasses import dataclass
from typing import (Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple,
                    Union)

VALID_KINDS: Tuple[str, ...] = ("pre_apply", "post_apply", "user_provided")
VALID_MIMES: Tuple[str, ...] = ("image/jpeg", "image/png", "image/webp", "application/pdf")
HASH8_PATTERN = re.compile(r"^[0-9a-f]{8}$")
MAX_IMAGE_BYTES = 10 * 1024 * 1024          # read_bytes' default cap (op_context)
MAX_PATH_LEN = 512
MAX_APP_ID_LEN = 256
MAX_PER_CTX = 8
EXT_TO_MIME: Dict[str, str] = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".pdf": "application/pdf",
}

PURPOSES_ALLOWED = frozenset({"visual_verify", "generate"})
STRIPPED_ROUTES = frozenset({"background", "speculative"})
PROVIDER_KINDS = frozenset({"claude", "doubleword", "jprime"})
GENERATE_ENV = "JARVIS_GENERATE_ATTACHMENTS_ENABLED"
SCREEN_KINDS = frozenset({"pre_apply", "post_apply"})     # O+V's own captures of the screen

# The policy's ``attachments`` section (brain_selection_policy.yaml), already checked.
SIGNATURES: Dict[str, Tuple[Tuple[int, bytes], ...]] = {
    "image/png": ((0, bytes.fromhex("89504e470d0a1a0a")),),
    "image/jpeg": ((0, bytes.fromhex("ffd8ff")),),
    "image/webp": ((0, bytes.fromhex("52494646")), (8, bytes.fromhex("57454250"))),
    "application/pdf": ((0, bytes.fromhex("255044462d")),),
}
MAX_FILE_BYTES = 10485760
REQUEST_MEDIA_BYTES: Dict[str, int] = {"claude": 30000000, "doubleword": 30000000, "jprime": 30000000}
PROVIDER_TYPES: Dict[str, Tuple[str, ...]] = {
    "claude": ("image/png", "image/jpeg", "image/webp", "application/pdf"),
    "doubleword": ("image/png", "image/jpeg", "image/webp"),
    "jprime": ("image/png", "image/jpeg", "image/webp"),
}

# A stand-in for the protection authority (tool_executor._is_protected_path): the first few of its
# hard-coded substrings, matched case-folded. The real one also reads env, memories and zones.
PROTECTED_SUBSTRINGS: Tuple[str, ...] = (".git/", "/.git", ".env", "credentials", "secret", ".ssh/",
                                         "id_rsa", "id_ed25519", ".aws/", ".netrc")


class AttachmentRefused(ValueError):
    """A file the authority will not admit, or an attachment it will not send. ``str()`` is why."""


class AttachmentMissing(AttachmentRefused, FileNotFoundError):
    """The file is not there (or is not a regular file)."""


@dataclass(frozen=True)
class Policy:
    max_file_bytes: int
    request_media_bytes: Mapping[str, int]
    provider_types: Mapping[str, Tuple[str, ...]]
    signatures: Mapping[str, Tuple[Tuple[int, bytes], ...]]


POLICY = Policy(MAX_FILE_BYTES, REQUEST_MEDIA_BYTES, PROVIDER_TYPES, SIGNATURES)


@dataclass(frozen=True)
class Admitted:
    real_path: str
    mime_type: str
    hash8: str
    size: int


@dataclass(frozen=True)
class SendRules:
    provider: str
    types: Tuple[str, ...]
    request_bytes: int
    max_file_bytes: int
    policy: Policy


def protected_stand_in(name: str) -> Optional[str]:
    """Why *name* is protected (``protected path pattern '<p>' matched``), or None."""
    folded = name.replace("\\", "/").casefold()
    for pat in PROTECTED_SUBSTRINGS:
        if pat.casefold() in folded:
            return f"protected path pattern {pat!r} matched"
    return None


# -- type -------------------------------------------------------------------------------------------

def sniff(head: bytes, policy: Policy = POLICY) -> Optional[str]:
    """The first type whose every (offset, bytes) pair matches *head*; None when none does."""
    for mime, pairs in policy.signatures.items():
        if all(head[at:at + len(sig)] == sig for at, sig in pairs):
            return mime
    return None


def head_len(policy: Policy = POLICY) -> int:
    """How many leading bytes the signatures look at (12: WEBP's tag ends at 8 + 4)."""
    return max(at + len(sig) for pairs in policy.signatures.values() for at, sig in pairs)


def check_type(data: bytes, mime: str, policy: Policy = POLICY) -> None:
    found = sniff(data[:head_len(policy)], policy)
    if found != mime:
        raise AttachmentRefused(f"its bytes are {found or 'no allowed type'}, not {mime}")


def _type_of(head: bytes, real: str, policy: Policy) -> str:
    mime = sniff(head, policy)
    if mime is None:
        raise AttachmentRefused(f"its bytes are none of {sorted(policy.signatures)}")
    # The extension may only agree: a name that says another type is refused, an unknown one is not.
    named = EXT_TO_MIME.get(os.path.splitext(real)[1].lower())
    if named is not None and named != mime:
        raise AttachmentRefused(f"its name says {named} but its bytes are {mime}")
    return mime


# -- path -------------------------------------------------------------------------------------------

def _resolve(path: object, repo_root: Optional[str]) -> Tuple[str, str]:
    """(the path as typed, made absolute; its real path, every link followed)."""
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


def _inside(real: str, repo_root: Optional[str]) -> Optional[str]:
    if not repo_root:
        return None
    root = os.path.realpath(str(repo_root))
    try:
        if os.path.commonpath([root, real]) != root:
            return None
    except ValueError:
        return None
    return os.path.relpath(real, root)


def _refuse_protected(names: Sequence[Optional[str]],
                      is_protected: Callable[[str], Optional[str]]) -> None:
    """Ask about every name the file goes by (a link named bug.png into .ssh/ is caught by its real
    path); a check that cannot run refuses."""
    try:
        for name in dict.fromkeys(n for n in names if n):
            reason = is_protected(name)
            if reason:
                raise AttachmentRefused(f"protected path: {reason}")
    except AttachmentRefused:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AttachmentRefused(f"the protected-path check could not run ({exc}); refusing") from exc


def _read_checked(real: str, policy: Policy) -> Tuple[bytes, str, int]:
    """(first bytes, sha256 hex, size), reading at most one byte past the cap."""
    digest, size, head = hashlib.sha256(), 0, b""
    with open(real, "rb") as fh:
        while True:
            chunk = fh.read(min(1 << 20, policy.max_file_bytes + 1 - size))
            if not chunk:
                break
            head = head or chunk[:head_len(policy)]
            digest.update(chunk)
            size += len(chunk)
            if size > policy.max_file_bytes:
                raise AttachmentRefused(f"it is over the {policy.max_file_bytes}-byte cap for one file")
    return head, digest.hexdigest(), size


def admit_file(path: object, *, repo_root: Optional[str] = None, policy: Policy = POLICY,
               is_protected: Callable[[str], Optional[str]] = protected_stand_in) -> Admitted:
    """Resolve, protect, size, type, hash -- in that order -- or raise AttachmentRefused."""
    typed, real = _resolve(path, repo_root)
    _refuse_protected([str(path), typed, real, _inside(real, repo_root)], is_protected)
    head, digest, size = _read_checked(real, policy)
    return Admitted(real_path=real, mime_type=_type_of(head, real, policy), hash8=digest[:8], size=size)


# -- the record -------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Attachment:
    kind: str
    image_path: str
    mime_type: str
    hash8: str
    ts: float
    app_id: Optional[str] = None

    def __post_init__(self) -> None:
        if self.kind not in VALID_KINDS:
            raise ValueError(f"kind must be one of {VALID_KINDS}; got {self.kind!r}")
        if not isinstance(self.image_path, str) or not self.image_path:
            raise ValueError("image_path must be a non-empty string")
        if not os.path.isabs(self.image_path):
            raise ValueError(f"image_path must be absolute; got {self.image_path!r}")
        if len(self.image_path) > MAX_PATH_LEN:
            raise ValueError("image_path too long")
        if self.mime_type not in VALID_MIMES:
            raise ValueError(f"mime_type must be one of {VALID_MIMES}")
        if not isinstance(self.hash8, str) or not HASH8_PATTERN.match(self.hash8):
            raise ValueError("hash8 must be exactly 8 lowercase hex chars")
        # bool is an int, so True passes here exactly as it does in the real class.
        if not isinstance(self.ts, (int, float)) or self.ts < 0:
            raise ValueError("ts must be a non-negative number")
        if self.app_id is not None:
            if not isinstance(self.app_id, str) or not self.app_id:
                raise ValueError("app_id, if set, must be a non-empty string")
            if len(self.app_id) > MAX_APP_ID_LEN:
                raise ValueError("app_id too long")

    def __repr__(self) -> str:
        basename = os.path.basename(self.image_path) if self.image_path else "<unset>"
        return (f"Attachment(kind={self.kind!r}, hash8={self.hash8!r}, mime={self.mime_type!r}, "
                f"app_id={self.app_id!r}, path=<redacted:basename={basename!r}>)")

    __str__ = __repr__

    @classmethod
    def from_file(cls, path: str, *, kind: str, app_id: Optional[str] = None,
                  ts: Optional[float] = None, repo_root: Optional[str] = None,
                  policy: Policy = POLICY,
                  is_protected: Callable[[str], Optional[str]] = protected_stand_in) -> "Attachment":
        # Admission first: a refused file is refused before the kind is even looked at.
        found = admit_file(path, repo_root=repo_root, policy=policy, is_protected=is_protected)
        return cls(kind=kind, image_path=found.real_path, mime_type=found.mime_type, hash8=found.hash8,
                   ts=ts if ts is not None else time.monotonic(), app_id=app_id)

    def read_bytes(self, *, max_bytes: Optional[int] = None) -> bytes:
        cap = max_bytes if max_bytes is not None else MAX_IMAGE_BYTES
        if cap <= 0:
            raise ValueError("max_bytes must be positive")
        if not os.path.exists(self.image_path):
            raise FileNotFoundError(self.image_path)
        size = os.path.getsize(self.image_path)
        if size > cap:
            raise ValueError(f"size={size} > max_bytes={cap}")
        with open(self.image_path, "rb") as fh:
            return fh.read()

    def read_bytes_verified(self, *, max_bytes: Optional[int] = None) -> bytes:
        data = self.read_bytes(max_bytes=max_bytes)
        actual = hashlib.sha256(data).hexdigest()[:8]
        if actual != self.hash8:
            raise ValueError(f"expected hash8={self.hash8}, on-disk hash8={actual}")
        return data


def check_ctx_attachments(attachments: Iterable[Any]) -> Tuple[Attachment, ...]:
    """The validation of ``OperationContext.with_attachments``: tuple, at most 8, all Attachments."""
    atts = attachments if isinstance(attachments, tuple) else tuple(attachments)
    if len(atts) > MAX_PER_CTX:
        raise ValueError(f"at most {MAX_PER_CTX} attachments per context; got {len(atts)}")
    for i, a in enumerate(atts):
        if not isinstance(a, Attachment):
            raise TypeError(f"attachments[{i}] must be Attachment")
    return atts


# -- send -------------------------------------------------------------------------------------------

def generate_enabled(env: Mapping[str, str]) -> bool:
    return env.get(GENERATE_ENV, "true").strip().lower() not in {"0", "false", "no", "off"}


def send_rules(provider: str, policy: Policy = POLICY) -> SendRules:
    if provider not in policy.provider_types or provider not in policy.request_media_bytes:
        raise ValueError(f"attachments.provider_types / request_media_bytes do not name {provider!r}")
    return SendRules(provider, tuple(policy.provider_types[provider]),
                     policy.request_media_bytes[provider], policy.max_file_bytes, policy)


def gate_open(kind: str, purpose: str, route: Optional[str], env: Mapping[str, str]) -> bool:
    """The four whole-call gates, in the code's order: purpose, kill switch, route, provider kind."""
    if purpose not in PURPOSES_ALLOWED:
        return False
    if purpose == "generate" and not generate_enabled(env):
        return False
    if (route or "").strip().lower() in STRIPPED_ROUTES:
        return False
    return kind in PROVIDER_KINDS


def approve_nothing_asked(att: Attachment, data: bytes) -> None:
    """The default for ``approve``: no approval step. The real serializer always has one."""


def approve_picture(att: Attachment, data: bytes, *, is_own_file: Callable[[str], bool],
                    screen_refusal: Callable[[bytes], str]) -> None:
    """A picture's approval for the bytes read, or ValueError saying why it stays here."""
    if not att.mime_type.startswith("image/"):
        return                                          # a document: not a picture
    if att.kind in SCREEN_KINDS:
        reason = screen_refusal(data)
        if reason:
            raise ValueError(f"the screen gate withheld a screen capture: {reason}")
        return
    if att.kind != "user_provided":
        raise ValueError(f"a {att.kind} attachment is neither the operator's file nor a screen capture")
    if is_own_file(att.image_path):
        raise ValueError("the file is under one of JARVIS's own folders")


def attachment_block(att: Attachment, rules: SendRules, spent: int,
                     approve: Callable[[Attachment, bytes], None] = approve_nothing_asked) -> Tuple[Dict[str, Any], int]:
    """(the provider-shaped block, its base64 length), or ValueError / OSError saying why it is withheld."""
    if att.mime_type not in rules.types:
        raise ValueError(f"{rules.provider} is not sent {att.mime_type}")
    data = att.read_bytes_verified(max_bytes=rules.max_file_bytes)
    check_type(data, att.mime_type, rules.policy)
    approve(att, data)
    weight = 4 * ((len(data) + 2) // 3)
    if spent + weight > rules.request_bytes:
        raise ValueError(f"it would take the request's media to {spent + weight} bytes, "
                         f"past {rules.request_bytes}")
    b64 = base64.b64encode(data).decode("ascii")
    if rules.provider != "claude":
        return {"type": "image_url", "image_url": {"url": f"data:{att.mime_type};base64,{b64}"}}, weight
    shape = "document" if att.mime_type == "application/pdf" else "image"
    return {"type": shape, "source": {"type": "base64", "media_type": att.mime_type, "data": b64}}, weight


def serialize(attachments: Iterable[Attachment], *, provider_kind: str, purpose: str = "generate",
              route: Optional[str] = "", env: Optional[Mapping[str, str]] = None,
              policy: Policy = POLICY,
              approve: Callable[[Attachment, bytes], None] = approve_nothing_asked) -> List[Dict[str, Any]]:
    atts = tuple(attachments or ())
    if not atts:
        return []
    kind = (provider_kind or "").strip().lower()
    if not gate_open(kind, purpose, route, {} if env is None else env):
        return []
    try:
        rules = send_rules(kind, policy)
    except ValueError:
        return []                                       # no rule for this provider: nothing leaves
    blocks: List[Dict[str, Any]] = []
    spent = 0
    for att in atts:
        try:
            block, weight = attachment_block(att, rules, spent, approve)
        except (FileNotFoundError, ValueError, OSError):
            continue                                    # withheld alone; the call goes on
        blocks.append(block)
        spent += weight
    return blocks


def claude_user_content(blocks: List[Dict[str, Any]], prompt: str) -> Union[str, List[Dict[str, Any]]]:
    """Claude puts media first (providers.py:11593); no blocks means the plain prompt string."""
    return [*blocks, {"type": "text", "text": prompt}] if blocks else prompt


def dw_user_content(blocks: List[Dict[str, Any]], prompt: str) -> Union[str, List[Dict[str, Any]]]:
    """DoubleWord puts the text first (doubleword_provider.py:5281)."""
    return [{"type": "text", "text": prompt}, *blocks] if blocks else prompt


def jprime_convert(content: Union[str, List[Dict[str, Any]]]) -> Union[str, List[Dict[str, Any]]]:
    """J-Prime vision_server._convert_messages for one message's content."""
    if isinstance(content, str):
        return content
    parts: List[Dict[str, Any]] = []
    for block in content:
        btype = block.get("type")
        if btype == "text" and block.get("text"):
            parts.append({"type": "text", "text": block["text"]})
        elif btype == "image_url" and block.get("image_url"):
            parts.append({"type": "image_url", "image_url": {"url": block["image_url"]["url"]}})
        # anything else (a Claude "image" or "document" block, an empty text) is dropped silently
    return parts

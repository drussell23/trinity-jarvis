"""Exercise 15.5 — the attachment admission authority, the Attachment record and provider
serialization (§84, §85, §114.8).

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
    """The type *head* (a file's first bytes) is: the first mime in ``policy.signatures`` (in its
    order) whose every ``(offset, sig)`` pair has ``head[offset:offset + len(sig)] == sig``. None when
    no type matches, including when *head* is too short to hold a signature. O(size of the table)."""
    raise NotImplementedError


def head_len(policy: Policy = POLICY) -> int:
    """How many leading bytes the signatures look at: the largest ``offset + len(sig)`` (12 here)."""
    raise NotImplementedError


def check_type(data: bytes, mime: str, policy: Policy = POLICY) -> None:
    """The send-time check. Sniff ``data[:head_len(policy)]``; unless that is *mime*, raise
    ``AttachmentRefused("its bytes are <found>, not <mime>")``, where <found> is the sniffed type or
    the words ``no allowed type``."""
    raise NotImplementedError


# -- admission --------------------------------------------------------------------------------------

def admit_file(path: object, *, repo_root: Optional[str] = None, policy: Policy = POLICY,
               is_protected: Callable[[str], Optional[str]] = protected_stand_in) -> Admitted:
    """Admit *path* as an attachment or raise ``AttachmentRefused`` (a ValueError) saying why. In order:

    1. Resolve. Not a str, or blank after ``strip()``: ``"no path was given"``. Strip it and
       ``os.path.expanduser``. A relative path is joined to *repo_root*; with no root, refuse with
       ``f"{path!r} is relative and there is no repository root to read it under"``. Then
       ``os.path.realpath`` (every link followed, ``..`` collapsed). Not a regular file: raise
       ``AttachmentMissing(f"{path!r} is not a file that exists")`` (also a FileNotFoundError).
    2. Protect. Ask ``is_protected`` about every name the file goes by, each once, in this order:
       *path* as given, the absolute path as typed, the real path, and the real path relative to
       the real *repo_root* when it lies inside it. A truthy answer r refuses with
       ``f"protected path: {r}"``; a check that raises refuses with
       ``f"the protected-path check could not run ({exc}); refusing"``. So a link named bug.png
       that points into .ssh/ is refused by its real path.
    3. Size. Read in chunks, never more than ``policy.max_file_bytes + 1`` bytes in all; past the cap
       refuse with ``f"it is over the {cap}-byte cap for one file"`` (before the type is looked at).
    4. Type, from the bytes. No signature matches the first ``head_len`` bytes:
       ``f"its bytes are none of {sorted(policy.signatures)}"``. If the real path's lower-cased
       extension is in EXT_TO_MIME and names another type: ``f"its name says {named} but its bytes are
       {mime}"``. An extension EXT_TO_MIME does not know (``.bin``, none) is not refused.
    5. Hash: sha256 over the bytes read. Return ``Admitted(real_path, mime_type, hash8, size)``.

    Other OSErrors (a file you may not read) propagate. O(file size) time, O(chunk) memory."""
    raise NotImplementedError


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
        """Raise ValueError unless: kind in VALID_KINDS; image_path a non-empty str, absolute, at most
        MAX_PATH_LEN chars; mime_type in VALID_MIMES; hash8 a str matching HASH8_PATTERN; ts an int or
        float and >= 0; app_id None, or a non-empty str of at most MAX_APP_ID_LEN chars."""
        raise NotImplementedError

    def __repr__(self) -> str:
        """Exactly ``Attachment(kind=K, hash8=H, mime=M, app_id=A, path=<redacted:basename=B>)`` where
        K, H, M, A, B are ``repr`` of kind, hash8, mime_type, app_id and ``os.path.basename(image_path)``.
        The full path never appears. ``str`` is the same."""
        raise NotImplementedError

    @classmethod
    def from_file(cls, path: str, *, kind: str, app_id: Optional[str] = None,
                  ts: Optional[float] = None, repo_root: Optional[str] = None,
                  policy: Policy = POLICY,
                  is_protected: Callable[[str], Optional[str]] = protected_stand_in) -> "Attachment":
        """The canonical constructor: ``admit_file`` first (its refusals propagate unchanged, before
        *kind* is looked at), then the record of what it admitted -- the REAL path, the sniffed mime,
        the hash8 -- with ts = ``time.monotonic()`` unless given; ``__post_init__`` checks the rest."""
        raise NotImplementedError

    def read_bytes(self, *, max_bytes: Optional[int] = None) -> bytes:
        """Return the file's bytes. The cap is ``max_bytes`` or MAX_IMAGE_BYTES. ValueError for a cap
        <= 0, FileNotFoundError if the file is gone, ValueError if its size exceeds the cap. The hash is
        NOT re-checked."""
        raise NotImplementedError

    def read_bytes_verified(self, *, max_bytes: Optional[int] = None) -> bytes:
        """``read_bytes``, then ValueError unless the first 8 hex chars of the bytes' sha256 are still
        ``hash8``: a file changed since admission is not sent under its old hash."""
        raise NotImplementedError


def check_ctx_attachments(attachments: Iterable[Any]) -> Tuple[Attachment, ...]:
    """Convert to a tuple; ValueError if longer than MAX_PER_CTX; TypeError if any element is not an
    Attachment. Return the tuple."""
    raise NotImplementedError


# -- send -------------------------------------------------------------------------------------------

def generate_enabled(env: Mapping[str, str]) -> bool:
    """The kill switch: ``env.get(GENERATE_ENV, "true")``, stripped and lower-cased, is off only for
    "0", "false", "no" or "off"."""
    raise NotImplementedError


def send_rules(provider: str, policy: Policy = POLICY) -> SendRules:
    """What *provider* (already normalised) may be sent: ``SendRules(provider, types, request_bytes,
    policy.max_file_bytes, policy)`` from ``policy.provider_types`` and ``policy.request_media_bytes``.
    ValueError when either table does not name it."""
    raise NotImplementedError


def gate_open(kind: str, purpose: str, route: Optional[str], env: Mapping[str, str]) -> bool:
    """The whole-call gates, in order: purpose in PURPOSES_ALLOWED; for "generate", the kill switch
    on; route (None as "", stripped, lower-cased) not in STRIPPED_ROUTES; *kind* (already
    normalised) in PROVIDER_KINDS."""
    raise NotImplementedError


def approve_nothing_asked(att: Attachment, data: bytes) -> None:
    """The default for ``approve``: no approval step. The real serializer always has one."""


def approve_picture(att: Attachment, data: bytes, *, is_own_file: Callable[[str], bool],
                    screen_refusal: Callable[[bytes], str]) -> None:
    """A picture's approval for the bytes read; returns None, or raises ValueError (withheld). A mime that
    does not start with ``image/`` needs none. A kind in SCREEN_KINDS is O+V's own capture: refuse when
    ``screen_refusal(data)`` answers a non-empty reason. Any other kind but ``user_provided`` is
    refused. The operator's file is refused when ``is_own_file(att.image_path)``: it lies in one of
    JARVIS's own folders, so it is not the operator's."""
    raise NotImplementedError


def attachment_block(att: Attachment, rules: SendRules, spent: int,
                     approve: Callable[[Attachment, bytes], None] = approve_nothing_asked) -> Tuple[Dict[str, Any], int]:
    """One attachment's block and its weight, or ValueError / OSError when it is withheld. In order:
    a mime not in ``rules.types`` (ValueError); ``read_bytes_verified(max_bytes=rules.max_file_bytes)``;
    ``check_type`` on those bytes; ``approve(att, data)``, which raises to withhold; weight = base64 length ``4 * ceil(len / 3)``, and ValueError when
    ``spent + weight > rules.request_bytes``. Claude: a PDF becomes ``{"type": "document", "source":
    {"type": "base64", "media_type": "application/pdf", "data": b64}}``, an image ``{"type": "image",
    "source": {...same...}}``. DoubleWord and J-Prime: ``{"type": "image_url", "image_url": {"url":
    "data:<mime>;base64,<b64>"}}``."""
    raise NotImplementedError


def serialize(attachments: Iterable[Attachment], *, provider_kind: str, purpose: str = "generate",
              route: Optional[str] = "", env: Optional[Mapping[str, str]] = None,
              policy: Policy = POLICY,
              approve: Callable[[Attachment, bytes], None] = approve_nothing_asked) -> List[Dict[str, Any]]:
    """``_serialize_attachments``. [] for no attachments; normalise the provider kind (strip,
    lower-case); [] unless ``gate_open`` (``env`` None means {}); [] when ``send_rules`` raises.
    Then each attachment in order through ``attachment_block``, with *approve*: a withheld one (FileNotFoundError,
    ValueError, OSError) is skipped alone and adds nothing to the media spent; the rest are
    returned in order. O(total bytes)."""
    raise NotImplementedError


def claude_user_content(blocks: List[Dict[str, Any]], prompt: str) -> Union[str, List[Dict[str, Any]]]:
    """Claude's user content: the blocks first, then ``{"type": "text", "text": prompt}``; the bare
    prompt string when there are no blocks."""
    raise NotImplementedError


def dw_user_content(blocks: List[Dict[str, Any]], prompt: str) -> Union[str, List[Dict[str, Any]]]:
    """DoubleWord's user content: the text block first, then the blocks; the bare prompt string when
    there are no blocks."""
    raise NotImplementedError


def jprime_convert(content: Union[str, List[Dict[str, Any]]]) -> Union[str, List[Dict[str, Any]]]:
    """J-Prime's conversion of one message's content. A string is returned unchanged. For a list,
    keep ``{"type": "text", "text": t}`` when t is truthy, and ``{"type": "image_url", "image_url":
    {"url": u}}`` when the block's image_url dict is truthy (u is its "url"); drop everything else,
    silently, keeping the order."""
    raise NotImplementedError

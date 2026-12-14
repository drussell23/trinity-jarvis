"""Gate 2: key material and passwords in text.

Three questions, each asked of the whole file:

* a key with a known prefix -- the tree's one list of shapes
  (``egress_redactor.TOKEN_SHAPES``), unless its secret part is nothing but a
  template's fields (``https://x:${GH_TOKEN}@``);
* a run that reads as randomly drawn -- the redactor's own test
  (``egress_redactor.high_entropy_secret``). In source code, a run that is one
  whole identifier by the tokenizer (a long class name) is a name, never a value,
  and in a notebook a picture among a cell's outputs (base64 under an image type)
  is pixels, never a key;
* a value written beside a name that says it is a secret -- the redactor's name
  test (``names_a_credential``) and the policy's measures of the value. In a
  file the policy says is source code (``source_globs``), the value must be a
  string literal by the language's own tokenizer: ``token=self._read()`` is code,
  not a password. A file the tokenizer cannot read keeps every value (fail closed).

A finding carries the rule and the line, never the value. A fault while reading
a file is itself a finding: a file nobody could read is not a clean file.
"""
from __future__ import annotations

import base64
import binascii
import bisect
import collections
import fnmatch
import io
import json
import re
import tokenize
from typing import Any, Dict, List, Optional, Pattern, Sequence, Tuple

from backend.core.redaction import egress_redactor
from backend.core.redaction.entropy import shannon_entropy
from scripts.public_export import policy as policy_file
from scripts.public_export.findings import Finding

GATE = "secrets"
KEYS = ("token", "named", "placeholders", "named_min_length", "named_min_classes", "named_min_bits_per_char",
        "source_globs", "template_fields", "notebook_globs", "notebook_image_types", "references")
#: The tokenizer's kinds whose text is a literal the program carries (3.12+ splits f-strings).
LITERALS = frozenset(kind for kind in (tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", None)) if kind is not None)
#: The tokenizer's kind for an identifier: a name the program uses, never a value it carries.
NAMES = frozenset((tokenize.NAME,))
#: The kinds the gate reads; the rest (an end marker past the last line among them) are never placed.
READ = LITERALS | NAMES
CONTEXT = 64             #: characters before a run that the randomness test reads (a digest's label)


def compiled(patterns: Sequence[Any]) -> List[Pattern[str]]:
    try:
        return [re.compile(str(pattern)) for pattern in patterns]
    except re.error as exc:
        raise policy_file.PolicyError(f"a secrets pattern does not compile: {exc}") from exc


def classes(value: str) -> int:
    """How many of lower, upper, digit and other *value* mixes."""
    return sum((any(c.islower() for c in value), any(c.isupper() for c in value),
                any(c.isdigit() for c in value), any(not c.isalnum() for c in value)))


def bits_per_char(value: str) -> float:
    return shannon_entropy(tuple(collections.Counter(value).values()))


class Lines:
    """Line numbers of offsets in one text."""

    def __init__(self, text: str) -> None:
        self._starts = [0] + [found.end() for found in re.finditer("\n", text)]

    def at(self, offset: int) -> int:
        return bisect.bisect_right(self._starts, offset)

    def offset(self, row: int, column: int) -> int:
        """The offset of a tokenizer position (row from 1, column in characters)."""
        return self._starts[row - 1] + column


Spans = List[Tuple[int, int, int]]


def source_tokens(text: str, lines: Lines) -> Optional[Spans]:
    """Each literal and identifier token of *text* as (start, end, kind) offsets,
    by Python's tokenizer; None when the tokenizer cannot read it, so the caller
    keeps every match."""
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, SyntaxError):
        return None
    return [(lines.offset(*token.start), lines.offset(*token.end), token.type) for token in tokens if token.type in READ]


def of_kind(tokens: Optional[Spans], kinds: frozenset) -> Optional[List[Tuple[int, int]]]:
    """The spans of *tokens* whose kind is one of *kinds*; None stays None."""
    return None if tokens is None else [(start, end) for start, end, kind in tokens if kind in kinds]


def inside(offset: int, spans: Optional[List[Tuple[int, int]]]) -> bool:
    if spans is None:
        return True
    at = bisect.bisect_right(spans, (offset, float("inf"))) - 1
    return at >= 0 and spans[at][0] <= offset < spans[at][1]


def covered(start: int, end: int, spans: Optional[List[Tuple[int, int]]]) -> bool:
    """Whether [start, end) lies within one span; never when there are no spans."""
    if not spans:
        return False
    at = bisect.bisect_right(spans, (start, float("inf"))) - 1
    return at >= 0 and spans[at][0] <= start and end <= spans[at][1]


def matches(name: str, globs: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, glob) for glob in globs)


def output_values(book: Any) -> List[Tuple[str, Any]]:
    """Each (type, value) in a notebook's cells' ``outputs[].data``; nothing
    from a document that is not shaped like one."""
    cells = book.get("cells") if isinstance(book, dict) else None
    outputs = [output for cell in (cells if isinstance(cells, list) else []) if isinstance(cell, dict)
               for output in (cell.get("outputs") if isinstance(cell.get("outputs"), list) else [])]
    return [(str(kind), value) for output in outputs if isinstance(output, dict) and isinstance(output.get("data"), dict)
            for kind, value in output["data"].items()]


def is_base64(parts: Sequence[str]) -> bool:
    try:
        base64.b64decode("".join("".join(parts).split()), validate=True)
    except (binascii.Error, ValueError):
        return False
    return True


def image_spans(text: str, types: Sequence[str]) -> List[Tuple[int, int]]:
    """Where a notebook's base64 pictures sit in its text, found by their own
    JSON encoding; a picture that cannot be found that way is read as usual."""
    try:
        book = json.loads(text)
    except ValueError:
        return []
    spans: List[Tuple[int, int]] = []
    for kind, value in output_values(book):
        parts = [value] if isinstance(value, str) else value if isinstance(value, list) else []
        if not matches(kind, types) or not parts or not all(isinstance(part, str) for part in parts) or not is_base64(parts):
            continue
        for part in parts:
            encoded = json.dumps(part, ensure_ascii=False)[1:-1]
            spans += [(found.start(), found.end()) for found in re.finditer(re.escape(encoded), text)] if encoded else []
    return sorted(spans)


class Gate:
    """The policy's ``secrets`` section, ready to read text."""

    def __init__(self, policy: Dict[str, Any]) -> None:
        declared = policy_file.section(policy, GATE, KEYS)
        self.token, = compiled([declared["token"]])
        self.named = compiled(declared["named"])
        self.placeholders = compiled(declared["placeholders"])
        self.min_length = int(declared["named_min_length"])
        self.min_classes = int(declared["named_min_classes"])
        self.min_bits = float(declared["named_min_bits_per_char"])
        if any(not {"name", "value"} <= set(pattern.groupindex) for pattern in self.named):
            raise policy_file.PolicyError("each secrets.named pattern captures `name` and `value`")
        self.source_globs = [str(glob) for glob in declared["source_globs"]]
        self.template_fields, = compiled([declared["template_fields"]])
        self.notebook_globs = [str(glob) for glob in declared["notebook_globs"]]
        self.image_types = [str(kind) for kind in declared["notebook_image_types"]]
        self.references = compiled(declared["references"])
        if any("commit" not in pattern.groupindex for pattern in self.references):
            raise policy_file.PolicyError("each secrets.references pattern captures `commit`")

    def is_password(self, value: str) -> bool:
        """Whether a value beside a secret's name is one, by the policy's measures."""
        if len(value) < self.min_length or any(pattern.search(value) for pattern in self.placeholders):
            return False
        return classes(value) >= self.min_classes and bits_per_char(value) >= self.min_bits

    def _shapes(self, path: str, text: str, lines: Lines) -> List[Finding]:
        return [Finding(GATE, kind, path, lines.at(found.start()))
                for kind, pattern in egress_redactor.TOKEN_SHAPES for found in pattern.finditer(text)
                if not egress_redactor.made_of(egress_redactor.secret_part(kind, found.group(0)), self.template_fields)]

    def _random(self, path: str, text: str, lines: Lines, tokens: Optional[Spans]) -> List[Finding]:
        skipped = sorted((of_kind(tokens, NAMES) or [])
                         + (image_spans(text, self.image_types) if matches(path, self.notebook_globs) else [])
                         + [found.span("commit") for pattern in self.references for found in pattern.finditer(text)])
        return [Finding(GATE, "random_token", path, lines.at(found.start()), f"{len(found.group(0))} characters")
                for found in self.token.finditer(text)
                if not covered(found.start(), found.end(), skipped)
                and egress_redactor.high_entropy_secret(found.group(0), text[max(0, found.start() - CONTEXT):found.start()])]

    def tokens(self, path: str, text: str, lines: Lines) -> Optional[Spans]:
        """The tokens of a source file the policy names; None (every match
        counts) for any other file or one the tokenizer cannot read."""
        return source_tokens(text, lines) if matches(path, self.source_globs) else None

    def _named(self, path: str, text: str, lines: Lines, tokens: Optional[Spans]) -> List[Finding]:
        spans = of_kind(tokens, LITERALS)
        return [Finding(GATE, "named_secret", path, lines.at(found.start("value")), f"{len(found.group('value'))} characters")
                for pattern in self.named for found in pattern.finditer(text)
                if inside(found.start("value"), spans)
                and egress_redactor.names_a_credential(found.group("name")) and self.is_password(found.group("value"))]

    def scan(self, path: str, text: str) -> List[Finding]:
        """Every finding in one file's text, one per place (a key that two
        questions both see is one finding), in line order."""
        try:
            lines = Lines(text)
            tokens = self.tokens(path, text, lines)
            found = (self._shapes(path, text, lines) + self._random(path, text, lines, tokens)
                     + self._named(path, text, lines, tokens))
        except Exception as exc:  # noqa: BLE001 -- fail closed: an unread file is reported, not passed
            return [Finding(GATE, "scanner_fault", path, note=type(exc).__name__)]
        first: Dict[int, Finding] = {}
        for finding in found:
            first.setdefault(finding.line, finding)
        return [first[line] for line in sorted(first)]

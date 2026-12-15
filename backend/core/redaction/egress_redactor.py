"""Scrub secrets out of a payload before it leaves this machine.

Why this fails CLOSED
---------------------

Every other guard in this tree is fail-soft, and correctly so: a telemetry
fault must not break the FSM, a context fault must not block generation. This
one is the exception, and the asymmetry is deliberate.

Fail-soft on an egress scrubber means "when unsure, send it". The payload is
`RepairTrajectoryEmitter`'s preference pair, which carries whole candidate
source in `assistant_output`, `original_response` and `corrected_response`,
and the destination is a network endpoint outside this host. A scrubber that
degrades to pass-through converts one bug into a credential disclosure, and
there is no rollback for bytes that have already left.

So: any fault, any unparseable payload, any unexpected type -> the payload is
DROPPED, not sent. Losing a training sample costs one row in a DPO corpus.
The other failure costs a key.

What it looks for
-----------------

Four passes, all deterministic, no model:

1. **Named assignment** -- `API_KEY = "..."`, `password: str = "..."`,
   `SECRET=...` in .env shape. The NAME is the signal; the value can be
   anything, which is what catches a credential no pattern would recognise.
2. **Known token shapes** -- provider key prefixes, PEM blocks, JWTs,
   connection strings with inline credentials. These catch a secret that was
   never assigned to an obvious name.
3. **AST pass for Python** -- the same question as (1) asked of the parsed
   tree, so a multi-line or concatenated literal is caught where a
   line-oriented regex would miss it.
4. **Entropy** -- a run of base64, base64url or hex characters long enough to
   hold a credential and as random as one: Base64-wrapped keys, raw hex
   secrets, obfuscated tokens with no prefix and no telling name. See
   :func:`_redact_high_entropy`.

A redaction preserves structure: the value is replaced, not deleted, so the
scrubbed source still parses and remains usable as training data.
"""
from __future__ import annotations

import ast
import logging
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

logger = logging.getLogger("Ouroboros.EgressRedactor")

REDACTED = "[REDACTED]"

# Names whose VALUE is a secret regardless of the value's shape. This is the
# pass that catches a credential no token pattern would recognise.
#
# A word is bounded by anything that is not a letter or digit. ``\b`` was the
# boundary once, and ``_`` is a word character to it -- so ``ANTHROPIC_API_KEY``,
# ``my_password`` and ``GITHUB_TOKEN`` never matched: the convention every
# environment and most code use to name a credential was the one it missed.
_SECRET_NAME = re.compile(
    r"(?i)(?<![a-z0-9])("
    r"api[_-]?key|apikey|secrets?|passwd|password|passphrase|"
    r"token|bearer|credentials?|private[_-]?key|"
    r"session[_-]?key|encryption[_-]?key|salt|webhook|dsn|cookie|"
    r"aws[_-]?access[_-]?key[_-]?id"
    r")(?![a-z0-9])"
)
# An environment variable whose last word is KEY names a credential
# (``SERPER_KEY``, ``GOOGLE_SEARCH_KEY``) by the same convention. Only for a
# name that is a variable's: in code, ``key = "id"`` is a dict key.
_ENV_KEY_SUFFIX = re.compile(r"(?i)(?<![a-z0-9])key$")
# How an environment variable is spelled where it is NOT on a .env line (in
# code, YAML, JSON): upper case. Case matters here, unlike in _ENV_LINE, which
# reads a .env file where every name is a variable's.
_ENV_SPELLING = re.compile(r"[A-Z][A-Z0-9_]*")

# `NAME = "value"` / `NAME: str = "value"` / `NAME='value'`
_ASSIGN = re.compile(
    r"""(?im)^(?P<lead>\s*(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*"""
    r"""(?::\s*[A-Za-z_\[\]\.\, ]+\s*)?=\s*)"""
    r"""(?P<quote>['"])(?P<value>(?:\\.|(?!\2).)*)(?P=quote)"""
)

# `KEY=value` with no quotes -- .env shape.
_ENV_LINE = re.compile(
    r"(?im)^(?P<lead>\s*(?:export\s+)?(?P<name>[A-Z][A-Z0-9_]*)\s*=\s*)"
    r"(?P<value>[^\s#'\"][^\s#]*)"
)

# Dict/JSON entry: "api_key": "value"
_MAPPING = re.compile(
    r"""(?i)(?P<lead>['"](?P<name>[A-Za-z0-9_\-]*"""
    r"""(?:key|secret|token|password|passwd|credential)[A-Za-z0-9_\-]*)"""
    r"""['"]\s*:\s*)(?P<quote>['"])(?P<value>(?:\\.|(?!\3).)*)(?P=quote)"""
)

# Shapes that are secrets wherever they appear.
#
# THE token-shape list of this tree. ConversationBridge, ClassifyClarify,
# SemanticGuardian, SemanticFirewall and VisionSensor read it through
# :data:`TOKEN_SHAPES` / :func:`redact_text`; a shape added here reaches every
# one of them. Order matters: the more specific shape runs first, so an
# Anthropic key is labelled ``anthropic_key`` before ``sk-`` can claim it.
_TOKEN_SHAPES: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{16,}\b")),
    # ``sk-`` keys: classic (one unbroken run), segmented (``sk-proj-…``,
    # ``sk-svcacct-…``, ``sk-or-…``). A hyphenated word like
    # ``sk-learn-compatible-…`` has the same alphabet; what it lacks is key
    # material: it holds no digit and no unbroken alphanumeric run of 16.
    # A key holds at least one of the two.
    ("openai_key", re.compile(
        r"\bsk-(?=[A-Za-z0-9_\-]*(?:\d|[A-Za-z0-9]{16}))[A-Za-z0-9_\-]{16,}\b"
    )),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    # Fine-grained personal access tokens: ``github_pat_`` + id + ``_`` + secret.
    ("github_token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    # Widened from an exact {35}. Redacting a string that merely LOOKS
    # like a Google key costs one training row; missing a real one
    # costs the key, and only one of those is recoverable.
    ("google_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b")),
    # An Authorization header's value as it is pasted or read out: "Bearer"
    # and the token after it. The token holds a digit and is at least 16
    # long -- "bearer of bad news" is neither.
    ("bearer_token", re.compile(r"(?i)\bbearer\s+(?=[A-Za-z0-9._~+/=\-]*\d)[A-Za-z0-9._~+/=\-]{16,}")),
    # A header with no END line (a block cut short, or pasted in part) still
    # opens key material: everything after it is redacted. Fail closed.
    ("pem_block", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
        r"(?:.*?-----END [A-Z ]*PRIVATE KEY-----|.*)",
        re.DOTALL,
    )),
    ("url_credentials", re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/@]+:[^\s:/@]+@")),
)


#: The shapes, public: ``(kind, compiled pattern)`` pairs, most specific
#: first. Detectors that only ask "is a credential here?" read this.
TOKEN_SHAPES = _TOKEN_SHAPES

#: Turns a finding's kind into the text that replaces it. A caller with its
#: own marker format (``[REDACTED:openai-key]``, ``[REDACTED_SECRET]``) passes
#: one to :func:`redact_text`; the default is :data:`REDACTED` for every kind.
Marker = Callable[[str], str]


def _default_marker(_kind: str) -> str:
    return REDACTED


@dataclass
class RedactionReport:
    """What was removed, so a drop is never silent."""

    redactions: int = 0
    kinds: List[str] = field(default_factory=list)
    #: Characters of the input that were replaced. A count, never the text.
    chars: int = 0
    dropped: bool = False
    reason: str = ""

    @property
    def clean(self) -> bool:
        return self.redactions == 0 and not self.dropped

    def render(self) -> str:
        if self.dropped:
            return f"DROPPED ({self.reason})"
        if not self.redactions:
            return "clean"
        return f"redacted={self.redactions} kinds={sorted(set(self.kinds))}"


def _note(report: RedactionReport, kind: str, chars: int = 0) -> None:
    report.redactions += 1
    report.kinds.append(kind)
    report.chars += chars


def _redact_named_assignments(text: str, report: RedactionReport,
                              marker: Marker = _default_marker) -> str:
    # A value that is already this pass's marker was redacted before (a
    # caller may scan twice); replacing it again would count it twice.
    def _sub_assign(m: "re.Match[str]") -> str:
        value = m.group("value")
        if not _SECRET_NAME.search(m.group("name")):
            return m.group(0)
        if not value or value == marker("named_assignment"):
            return m.group(0)
        _note(report, "named_assignment", len(value))
        return f"{m.group('lead')}{m.group('quote')}{marker('named_assignment')}{m.group('quote')}"

    def _sub_env(m: "re.Match[str]") -> str:
        value = m.group("value")
        if not _SECRET_NAME.search(m.group("name")) or value == marker("env_line"):
            return m.group(0)
        _note(report, "env_line", len(value))
        return f"{m.group('lead')}{marker('env_line')}"

    def _sub_map(m: "re.Match[str]") -> str:
        value = m.group("value")
        if not value or value == marker("mapping_entry"):
            return m.group(0)
        _note(report, "mapping_entry", len(value))
        return f"{m.group('lead')}{m.group('quote')}{marker('mapping_entry')}{m.group('quote')}"

    text = _ASSIGN.sub(_sub_assign, text)
    text = _ENV_LINE.sub(_sub_env, text)
    return _MAPPING.sub(_sub_map, text)


def _redact_token_shapes(text: str, report: RedactionReport,
                         marker: Marker = _default_marker) -> str:
    for kind, pattern in _TOKEN_SHAPES:
        # A credentialed URL keeps its trailing "@" so the remainder still
        # reads as a URL; every other shape is replaced outright.
        replacement = marker(kind) + ("@" if kind == "url_credentials" else "")

        def _sub(m: "re.Match[str]", kind: str = kind, replacement: str = replacement) -> str:
            _note(report, kind, len(m.group(0)))
            return replacement

        text = pattern.sub(_sub, text)
    return text


# ---------------------------------------------------------------------------
# Pass 4 -- entropy
# ---------------------------------------------------------------------------
#
# A credential is a long run of symbols drawn close to uniformly from its
# alphabet; prose, identifiers and paths are not. So a token is flagged when
# it is LONG ENOUGH to carry a credential's strength and its empirical Shannon
# entropy is CLOSE to what a uniform random string of the same length over the
# same alphabet would show. Neither number is a magic constant:
#
# * length: ``ceil(bits / log2(alphabet))`` -- the shortest run of that
#   alphabet that can hold ``JARVIS_SECRET_MIN_BITS`` of key material (128,
#   the floor for a symmetric key): 32 hex characters, 22 base64.
# * randomness: the token's entropy against the EXPECTED entropy of a uniform
#   sample of its length (Miller-Madow: ``log2(k) - (k-1)/(2n ln 2)``, capped
#   at ``log2(n)`` for short samples), as a ratio a deployment may tune
#   (``JARVIS_SECRET_ENTROPY_RATIO``).
#
# Two structural exclusions keep it from eating ordinary data, and both are
# about what a value IS, not a length cut-off: a digest (pure hex that the
# text calls a sha/hash/commit/digest/checksum, or that git prints) and a
# UUID. A hex secret given a credential's name is still caught -- by pass 1.

_ENTROPY_TOKEN = re.compile(r"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_=-]+(?![A-Za-z0-9+/_=-])")
_HEX = frozenset("0123456789abcdefABCDEF")
_SEPARATORS = re.compile(r"[-/_=+.:]+")
_UUID = re.compile(r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
_DIGEST_CONTEXT = re.compile(
    r"(?i)(?:sha\d*|hash|digest|checksum|commit|revision|rev|object|blob|tree|"
    r"parent|merge|fingerprint|etag|integrity)[\w\s\"':=(\[]{0,24}$"
)
# An identifier the text itself names as one: a trace's ``trace_id`` /
# ``span_id`` (random hex by construction, W3C trace context) and a
# provider's ``request_id`` (random base62, issued to be quoted to support).
# They are as random as keys and open nothing; a log or a trace with them
# redacted cannot be followed. (Found in real files, 2026-11-22: a turn
# trace's ``continues.trace_id`` and 98 logged ``request_id`` values read as
# key material.) Whatever the alphabet.
_ID_CONTEXT = re.compile(r"(?i)(?:trace|span|request)[_ -]?id[\w\s\"':=(\[]{0,24}$")
# A digest that names its own algorithm: Subresource Integrity's ``sha512-<base64>``
# (W3C SRI; every npm lockfile's ``integrity``). The label says what it is, so the
# base64 after it is a digest of public content, never key material.
_SRI_DIGEST = re.compile(r"^sha(?:256|384|512)-[A-Za-z0-9+/]+$")
# The same, with the scheme as a prefix the token stands right after: Go's module
# hash ``h1:<base64>`` (go.sum, Terraform's ``.terraform.lock.hcl``) and
# Terraform's zip hash ``zh:<hex>``. Adjacent only -- a scheme word nearby is not one.
_SCHEME_LABEL = re.compile(r"(?<![A-Za-z0-9])(?:h1|zh):$")


def _secret_bits() -> float:
    try:
        return max(1.0, float(os.environ.get("JARVIS_SECRET_MIN_BITS", "128")))
    except ValueError:
        return 128.0


def _entropy_ratio() -> float:
    try:
        return min(1.0, max(0.1, float(os.environ.get("JARVIS_SECRET_ENTROPY_RATIO", "0.9"))))
    except ValueError:
        return 0.9


def _randomness_z() -> float:
    try:
        return max(0.0, float(os.environ.get("JARVIS_SECRET_RANDOMNESS_Z", "2.0")))
    except ValueError:
        return 2.0


def _char_class(c: str) -> int:
    return 0 if c.islower() else 1 if c.isupper() else 2 if c.isdigit() else 3


def _looks_random(token: str, classes: Tuple[int, ...]) -> bool:
    """Whether *token* is consistent with a uniform random draw from an
    alphabet whose character classes (lower, upper, digit, other) have the
    sizes *classes*. Two tests, both against that null model:

    * symbol entropy near the expected entropy of a uniform sample of this
      length (catches repetition and small vocabularies);
    * class switches: a random draw changes class between neighbours with
      probability ``1 - sum(p_c^2)``; text built from words (``CamelCase``,
      ``snake_case``, paths) changes far less often. The observed count must
      lie within ``JARVIS_SECRET_RANDOMNESS_Z`` standard deviations below
      the expectation."""
    from collections import Counter

    from backend.core.redaction.entropy import shannon_entropy

    alphabet = sum(classes)
    n = len(token)
    if n < math.ceil(_secret_bits() / math.log2(alphabet)):
        return False
    expected = min(math.log2(alphabet) - (alphabet - 1) / (2 * n * math.log(2)), math.log2(n))
    if shannon_entropy(tuple(Counter(token).values())) < _entropy_ratio() * expected:
        return False
    q = 1.0 - sum((c / alphabet) ** 2 for c in classes)
    switches = sum(_char_class(a) != _char_class(b) for a, b in zip(token, token[1:]))
    mean = (n - 1) * q
    z = _randomness_z()
    if switches < mean - z * math.sqrt((n - 1) * q * (1 - q)):
        return False
    # CamelCase: a capital opens a word, so the next letter is lowercase
    # nearly always; in a random draw it is lowercase with probability
    # lower/alphabet. Too many capital-then-lowercase pairs to be chance.
    if classes[0] and classes[1]:
        after_upper = [b for a, b in zip(token, token[1:]) if a.isupper()]
        k = sum(b.islower() for b in after_upper)
        if after_upper and _upper_tail(len(after_upper), k, classes[0] / alphabet) < _tail(z):
            return False
    return True


def _tail(z: float) -> float:
    """One-sided normal tail beyond *z*: the significance the z-test above
    uses, so both tests reject at the same level."""
    return 0.5 * math.erfc(z / math.sqrt(2))


def _upper_tail(n: int, k: int, p: float) -> float:
    """``P(X >= k)`` for ``X ~ Binomial(n, p)``, summed in log space: exact to
    a float's precision at any length. (``math.comb``'s integers outgrow a float
    past a few hundred trials, so a long run -- a notebook's embedded image --
    raised OverflowError here.)"""
    if k <= 0 or p >= 1.0:
        return 1.0
    if k > n or p <= 0.0:
        return 0.0
    log_p, log_q = math.log(p), math.log1p(-p)
    whole = math.lgamma(n + 1)
    terms = [whole - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * log_p + (n - i) * log_q
             for i in range(k, n + 1)]
    top = max(terms)
    return min(1.0, math.exp(top) * math.fsum(math.exp(term - top) for term in terms))


def high_entropy_secret(token: str, preceding: str = "") -> bool:
    """Whether *token* reads as key material (pass 4). *preceding* is the text
    just before it, which says whether a hex run is a digest."""
    token = token.strip("=")
    if not token or _UUID.match(token) or _SRI_DIGEST.match(token) or _SCHEME_LABEL.search(preceding):
        return False
    if _ID_CONTEXT.search(preceding[-64:]):
        return False
    if set(token) <= _HEX:
        if _DIGEST_CONTEXT.search(preceding[-64:]):
            return False
        return _looks_random(token.lower(), (6, 0, 10, 0))
    # Separators split words, not key material: base64's ``+/``, base64url's
    # ``-_`` and padding each turn up a few times per key, so a key's longest
    # unbroken run still carries most of its strength, while a model name, a
    # path or a ``FLAG=value`` breaks into word-sized pieces.
    seps = sum(len(m.group(0)) for m in _SEPARATORS.finditer(token))
    p_sep = 2 / 64
    n = len(token)
    if seps <= n * p_sep + _randomness_z() * math.sqrt(n * p_sep * (1 - p_sep)):
        run = _SEPARATORS.sub("", token)     # as many separators as a key has
    else:
        run = max(_SEPARATORS.split(token), key=len)
    # A random draw holds all three classes almost surely (a 22-symbol draw
    # misses digits under 3% of the time); a word in CamelCase does not.
    if not (any(c.islower() for c in run) and any(c.isupper() for c in run)
            and any(c.isdigit() for c in run)):
        return False
    return _looks_random(run, (26, 26, 10))


def _bound_names(tree: ast.AST) -> FrozenSet[str]:
    """Every name the source itself defines: assigned, deleted, imported,
    declared as a function, class, parameter or type parameter, caught by an
    ``except`` or a ``match`` pattern, or declared global/nonlocal."""
    bound = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bound.add(node.id)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, ast.alias):
            bound.add(node.asname or node.name.split(".")[0])
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
        elif isinstance(node, ast.MatchMapping):
            if node.rest:
                bound.add(node.rest)
        else:
            # def/class, except handlers, match captures, type parameters
            name = getattr(node, "name", None)
            if isinstance(name, str):
                bound.add(name)
    return frozenset(bound)


def _entropy_spans(text: str) -> List[Tuple[int, int]]:
    """Where key material can sit. Text that is not Python is scanned whole.
    In Python source: string literals, comments, and FREE names.

    An identifier the source defines is code (CamelCase test names are as
    random-looking as text gets), so it is skipped. But parsing is weak
    evidence that text IS code: a bare token, or a ``FOO=value`` line, is
    valid Python too, and its value is a name nothing defines. A free name
    is therefore unverified text, and gets the same randomness tests as a
    literal (builtins and names from elsewhere read as words and pass)."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return [(0, len(text))]
    import io
    import tokenize
    lines = text.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    spans = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type in (tokenize.STRING, tokenize.COMMENT) or tok.type == getattr(
                    tokenize, "FSTRING_MIDDLE", -1):
                spans.append((starts[tok.start[0] - 1] + tok.start[1],
                              starts[tok.end[0] - 1] + tok.end[1]))
    except (tokenize.TokenError, IndentationError, IndexError):
        return [(0, len(text))]
    bound = _bound_names(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) \
                and node.id not in bound:
            # AST columns count UTF-8 bytes; spans count characters.
            line = lines[node.lineno - 1]
            col = len(line.encode("utf-8")[:node.col_offset].decode("utf-8", "replace"))
            spans.append((starts[node.lineno - 1] + col,
                          starts[node.lineno - 1] + col + len(node.id)))
    spans.sort()
    return spans


def _redact_high_entropy(text: str, report: RedactionReport,
                         marker: Marker = _default_marker) -> str:
    out, last = [], 0
    for lo, hi in _entropy_spans(text):
        # A span is a whole lexical unit (a literal, a comment, a name, or
        # all of the text), so its edges are token boundaries: matched on the
        # slice, a name after ``FOO=`` is a token, though ``=`` is a token
        # character to the lookbehind.
        for m in _ENTROPY_TOKEN.finditer(text[lo:hi]):
            start, end = lo + m.start(), lo + m.end()
            if start < last:
                continue
            out, last = _redact_one(text, start, end, out, last, report, marker)
    if not out:
        return text
    out.append(text[last:])
    return "".join(out)


def _redact_one(text: str, start: int, end: int, out: List[str], last: int,
                report: RedactionReport,
                marker: Marker = _default_marker) -> Tuple[List[str], int]:
    """Redact one entropy candidate if it reads as key material."""
    if text[start:end] == REDACTED.strip("[]") or not high_entropy_secret(
        text[start:end], text[max(0, start - 64):start],
    ):
        return out, last
    out.append(text[last:start])
    out.append(marker("high_entropy"))
    _note(report, "high_entropy", end - start)
    return out, end


def _redact_python_ast(text: str, report: RedactionReport,
                       marker: Marker = _default_marker) -> str:
    """Catch secret-named assignments a line regex cannot see.

    A concatenated or multi-line literal spans lines, so the line-oriented
    pass misses it; the parsed tree does not. Skipped when the text is not
    Python -- which is normal here, since a candidate may be JSON or YAML.
    """
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return text

    spans: List[Tuple[int, int, str]] = []
    for node in ast.walk(tree):
        names: List[str] = []
        value = None
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            value = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
            value = node.value
        if not names or value is None:
            continue
        if not any(_SECRET_NAME.search(n) for n in names):
            continue
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            if not value.value or value.value == marker("ast_assignment"):
                continue
            spans.append((value.lineno, value.end_lineno or value.lineno, "ast_assignment"))

    if not spans:
        return text
    lines = text.splitlines(keepends=True)
    for start, end, kind in sorted(spans, reverse=True):
        if start < 1 or end > len(lines):
            continue
        indent = len(lines[start - 1]) - len(lines[start - 1].lstrip())
        head = lines[start - 1][:indent]
        eq = lines[start - 1].split("=", 1)[0]
        replaced = "".join(lines[start - 1:end])
        mark = marker(kind)
        lines[start - 1:end] = [f"{eq}= \"{mark}\"\n" if "=" in lines[start - 1]
                                else f"{head}\"{mark}\"\n"]
        _note(report, kind, len(replaced))
    return "".join(lines)


def redact_text(text: str, *, marker: Optional[Marker] = None, spoken: bool = False,
                known: FrozenSet[str] = frozenset()) -> Tuple[str, RedactionReport]:
    """Scrub one string. Raises nothing; the caller decides on the report.

    *marker* maps a finding's kind (``openai_key``, ``env_line``, …) to its
    replacement text; by default every finding becomes :data:`REDACTED`.
    Scanning text that is already scrubbed with the same *marker* finds
    nothing new.

    *spoken*: the text is what someone SAID (a transcript, a spoken reply, a
    window's title) rather than code. The same passes run, and then the
    spoken tier (:mod:`spoken_secrets`): a payment card, and the numbers and
    passwords a speaker names as secret, read through a view that takes
    "four three nine", "4 3 9" and "439" for the same digits. Code is not
    read that way -- a number in source is a constant, and a card-length
    literal is a fixture -- so the default leaves code as it always was.
    The spoken tier FAILS CLOSED: a fault in it reports the text ``dropped``
    and returns none of it. *known*: secrets other texts of the same exchange
    named (``spoken_secrets.values``); they go from this one too, wherever
    it says them again.

    Scrub the WHOLE text, then cut it (:func:`truncate_redacted`): a key cut
    first can lose the tail its shape needs and survive as a bare prefix."""
    report = RedactionReport()
    if not isinstance(text, str) or not text:
        return text if isinstance(text, str) else "", report
    mark = marker or _default_marker
    out = _redact_named_assignments(text, report, mark)
    out = _redact_token_shapes(out, report, mark)
    out = _redact_python_ast(out, report, mark)
    out = _redact_high_entropy(out, report, mark)
    if spoken:
        try:
            out = _redact_spoken(out, report, mark, known)
        except Exception as exc:  # noqa: BLE001 -- fail CLOSED: unread speech is not kept
            report.dropped = True
            report.reason = f"spoken tier: {type(exc).__name__}: {exc}"
            logger.warning("[EgressRedactor] spoken text DROPPED rather than kept unscrubbed: %s", report.reason)
            return "", report
    return out, report


def redact_shown(text: str, *, marker: Optional[Marker] = None,
                 known: FrozenSet[str] = frozenset()) -> Tuple[str, RedactionReport]:
    """Scrub text read off a SCREEN -- a window's Accessibility text, what
    OCR read in a frame -- before it may reach a model, O+V or a cloud
    vision call. What a screen shows reads like what a person says
    ("Password: hunter2", "Your code is 482913", "Recovery phrase: apple
    banana ..."), so it is the spoken tier's to read, and it fails closed as
    that tier does (``dropped``: none of it may go). The ONE seam for screen
    text: ``VisionSensor`` and ``ghost_sight`` text go through this (Ferrari
    PR 2), never a scrubber of their own.

    Pixels are not text: a frame bound for a cloud model has every secure
    field (``AXSecureTextField``) blacked out in memory first, projected with
    ``CaptureGeometry.to_pixels`` as ``capture_mask`` masks a field typed
    into, and a frame whose secure fields cannot be located does not leave
    (``secret_vault.frames_leave_unmasked``) -- built in Ferrari PR 2."""
    return redact_text(text, marker=marker, spoken=True, known=known)


def _redact_spoken(text: str, report: RedactionReport, marker: Marker = _default_marker,
                   known: FrozenSet[str] = frozenset()) -> str:
    """Pass 5, for speech: replace each span :func:`spoken_secrets.spans`
    finds in *text* with its marker."""
    from backend.core.redaction import spoken_secrets

    found = spoken_secrets.spans(text, known)
    if not found:
        return text
    out: List[str] = []
    last = 0
    for span in found:
        out.append(text[last:span.start])
        out.append(marker(span.kind))
        _note(report, span.kind, span.end - span.start)
        last = span.end
    out.append(text[last:])
    return "".join(out)


#: Any marker a caller's *marker* produces: it starts with "[REDACTED" and ends
#: at the first "]" (``[REDACTED]``, ``[REDACTED:openai-key]``,
#: ``[REDACTED_SECRET]``). THE marker contract: a reader that must tell a
#: redaction from text (the spoken tier, the recogniser's bias compiler) uses
#: this, never a pattern of its own.
REDACTION_MARKER = re.compile(r"\[REDACTED[^\[\]\s]*\]")
_MARKER = REDACTION_MARKER                      # (the name callers used before it was public)


def truncate_redacted(text: str, max_len: int) -> str:
    """Cut scrubbed *text* to at most *max_len* characters, never through a
    redaction marker: a cut that would split one ends before it instead.

    The cut is safe for secrets only because the text was scrubbed WHOLE
    first -- whatever a shape matched is already gone, so no prefix of it can
    remain."""
    if not isinstance(text, str):
        return ""
    max_len = max(0, int(max_len))
    if len(text) <= max_len:
        return text
    # A marker holds no "[", so one the cut splits opens at the last "["
    # before the cut.
    cut = max_len
    start = text.rfind("[", 0, max_len)
    if start >= 0:
        m = _MARKER.match(text, start)
        if m and m.end() > max_len:
            cut = start
    return text[:cut]


def secret_part(kind: str, matched: str) -> str:
    """The part of a ``TOKEN_SHAPES`` match that would be the secret: a URL's
    password (``scheme://user:<password>@``), else the whole match."""
    return matched[:-1].rsplit(":", 1)[1] if kind == "url_credentials" else matched


def made_of(value: str, fields: "re.Pattern[str]") -> bool:
    """Whether *value* is nothing but a template's *fields* (``${TOKEN}``,
    ``{{token}}``): one concrete character beside them and it is not, so a real
    value written where the placeholder was still counts."""
    return bool(value) and fields.sub("", value) == ""


def names_a_credential(name: str) -> bool:
    """Whether a name found in code, YAML or JSON names a credential: the
    named-assignment rule always; the ``*_KEY`` convention only for a name
    spelled as an environment variable is (``SERPER_KEY``), since in code
    ``key``, ``cache_key`` or ``partition_key`` names a lookup, not a secret."""
    name = str(name)
    return bool(_SECRET_NAME.search(name)
                or (_ENV_SPELLING.fullmatch(name) and _ENV_KEY_SUFFIX.search(name)))


def is_secret_variable(name: str, value: str = "") -> bool:
    """Whether an environment variable carries a credential -- by its NAME
    (the named-assignment rule, plus the ``*_KEY`` convention) or by its
    VALUE's shape (a key, token or credentialed URL, however it is named).

    The same two questions :func:`redact_text` asks of a ``.env`` line, asked
    of one variable. Undecidable input counts as a secret: the callers drop
    what this flags, and dropping a variable costs less than leaking one."""
    try:
        name = str(name)
        if _SECRET_NAME.search(name) or _ENV_KEY_SUFFIX.search(name):
            return True
        value = str(value or "")
        if not value:
            return False
        if any(p.search(value) for _, p in _TOKEN_SHAPES):
            return True
        return any(high_entropy_secret(m.group(0), value[:m.start()])
                   for m in _ENTROPY_TOKEN.finditer(value))
    except Exception:  # noqa: BLE001 -- fail closed
        return True


def redact_payload(payload: Any, *, spoken: bool = False) -> Tuple[Any, RedactionReport]:
    """Scrub every string in a payload, recursively. FAILS CLOSED.
    *spoken*: as for :func:`redact_text`.

    On any fault the payload is reported ``dropped`` and the caller must not
    send it. That inverts this tree's usual fail-soft posture on purpose:
    degrading to pass-through here would turn a scrubber bug into a
    credential disclosure, and bytes that have left cannot be recalled.
    """
    report = RedactionReport()

    def _walk(node: Any, depth: int = 0) -> Any:
        if depth > 32:
            raise ValueError("payload nested beyond 32 levels")
        if isinstance(node, str):
            scrubbed, sub = redact_text(node, spoken=spoken)
            if sub.dropped:
                raise ValueError(sub.reason)
            report.redactions += sub.redactions
            report.kinds.extend(sub.kinds)
            return scrubbed
        if isinstance(node, dict):
            return {k: _walk(v, depth + 1) for k, v in node.items()}
        if isinstance(node, (list, tuple)):
            return type(node)(_walk(v, depth + 1) for v in node)
        if isinstance(node, (int, float, bool)) or node is None:
            return node
        raise TypeError(f"unscrubbable payload member: {type(node).__name__}")

    try:
        return _walk(payload), report
    except Exception as exc:  # noqa: BLE001 — fail CLOSED
        report.dropped = True
        report.reason = f"{type(exc).__name__}: {exc}"
        logger.warning(
            "[EgressRedactor] payload DROPPED rather than sent unscrubbed: %s",
            report.reason,
        )
        return None, report


__all__ = [
    "REDACTED",
    "REDACTION_MARKER",
    "redact_shown",
    "Marker",
    "RedactionReport",
    "TOKEN_SHAPES",
    "high_entropy_secret",
    "is_secret_variable",
    "made_of",
    "names_a_credential",
    "secret_part",
    "redact_payload",
    "redact_text",
    "truncate_redacted",
]

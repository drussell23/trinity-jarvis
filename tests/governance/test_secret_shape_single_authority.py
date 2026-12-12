"""One secret-shape authority, redaction before truncation (O+V paper
§106.5, defect 2).

ConversationBridge kept its own seven-shape list, so AWS ``ASIA`` keys,
Google ``AIza`` keys, JWTs, credentials in URLs and ``NAME=value`` secrets
reached the prompt; and it cut each turn to its cap BEFORE redacting, so a
key that straddled the cap survived as an unmatched prefix (the probe:
``sk-`` and 19 key characters). ClassifyClarify, SemanticGuardian,
SemanticFirewall and VisionSensor each kept another copy. The egress
redactor's shapes are now the only list; every copy reads it, and each keeps
its own output format.

Every credential here is assembled from fragments (tests/support) or drawn
from a seeded RNG: none is real.
"""
from __future__ import annotations

import os
import random
import string

import pytest

from backend.core.ouroboros.governance import conversation_bridge as cb
from backend.core.ouroboros.governance import egress_redactor as er
from tests.support import fake_credentials as fc

_RNG = random.Random(20261108)
_ALNUM = string.ascii_letters + string.digits


# Assembled so the source never holds a literal NAME=value secret (gitleaks).
DB_PASSWORD_NAME = fc.assemble("DB_", "PASS", "WORD")


def _body(n: int) -> str:
    return "".join(_RNG.choice(_ALNUM) for _ in range(n))


ASIA_KEY = fc.assemble("AS", "IA", "IOSFODNN7", "EXAMPLE")
OPENAI_CLASSIC = fc.assemble("sk", "-", _body(48))
#: Shapes the bridge's own list missed (probe table, §34.4).
MISSED = {
    "aws-access-key": ASIA_KEY,
    "google-key": fc.GOOGLE_API_KEY,
    "jwt": fc.JWT,
    "url-credentials": fc.url_with_credentials(password="pw" + _body(12)),
}


@pytest.fixture(autouse=True)
def _bridge(monkeypatch):
    for key in list(os.environ):
        if key.startswith("JARVIS_CONVERSATION_BRIDGE_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("JARVIS_CONVERSATION_BRIDGE_ENABLED", "true")
    cb.reset_default_bridge()
    yield
    cb.reset_default_bridge()


def _stored(text: str) -> str:
    bridge = cb.ConversationBridge()
    bridge.record_turn("user", text, source="tui_user")
    turns = bridge.snapshot()
    assert len(turns) == 1, "turn was dropped"
    return turns[0].text


# ------------------------------------------------------------ the bridge


@pytest.mark.parametrize("label,secret", sorted(MISSED.items()))
def test_the_bridge_redacts_the_shapes_its_own_list_missed(label, secret):
    out = _stored(f"here it is {secret} thanks")
    assert secret not in out
    assert f"[REDACTED:{label}]" in out


def test_a_named_secret_is_redacted_on_any_line_of_the_turn():
    value = "hunter2" + _body(10)
    out = _stored(f"the config is\n{DB_PASSWORD_NAME}={value}\nand that is all")
    assert value not in out
    assert f"{DB_PASSWORD_NAME}=[REDACTED:named-secret]" in out


def test_the_seven_labels_the_bridge_always_emitted_are_unchanged():
    for secret, label in [
        (fc.ANTHROPIC_KEY, "anthropic-key"), (OPENAI_CLASSIC, "openai-key"),
        (fc.SLACK_TOKEN, "slack-token"), (fc.AWS_ACCESS_KEY, "aws-access-key"),
        (fc.GITHUB_TOKEN, "github-token"), (fc.PEM_PRIVATE_KEY, "private-key-block"),
    ]:
        out, n = cb.redact_secrets(f"x {secret} y")
        assert out == f"x [REDACTED:{label}] y" and n == len(secret), label


@pytest.mark.parametrize("offset", [78, 90, 99])
def test_a_key_straddling_the_cap_leaves_no_prefix(monkeypatch, offset):
    """The probe: cap 100, a classic key starting at character 78. Cut
    first, ``sk-`` plus 19 characters were stored unredacted."""
    monkeypatch.setenv("JARVIS_CONVERSATION_BRIDGE_MAX_CHARS_PER_TURN", "100")
    out = _stored("a" * offset + " " + OPENAI_CLASSIC + " tail")
    assert len(out) <= 100
    assert "sk-" not in out
    assert OPENAI_CLASSIC[3:11] not in out


def test_the_cap_never_splits_a_marker(monkeypatch):
    monkeypatch.setenv("JARVIS_CONVERSATION_BRIDGE_MAX_CHARS_PER_TURN", "100")
    out = _stored("b" * 90 + " " + fc.ANTHROPIC_KEY)
    assert len(out) <= 100
    assert "[REDACTED" not in out or out.endswith("]")
    assert not out.rstrip().endswith("[REDAC")


def test_a_key_split_by_a_control_character_is_caught_once_joined():
    """Stripping control characters joins the halves into a key shape."""
    half = len(fc.ANTHROPIC_KEY) // 2
    out = _stored(fc.ANTHROPIC_KEY[:half] + "\x00" + fc.ANTHROPIC_KEY[half:])
    assert fc.ANTHROPIC_KEY not in out
    assert "[REDACTED:anthropic-key]" in out


def test_a_redaction_fault_withholds_the_text(monkeypatch):
    """Fail closed: text that could not be scanned is not passed through."""
    def _boom(*_a, **_k):
        raise RecursionError("too deep")
    monkeypatch.setattr(cb, "redact_text", _boom)
    out, n = cb.redact_secrets("secret " + OPENAI_CLASSIC)
    assert OPENAI_CLASSIC not in out and n > 0


def test_redaction_off_still_caps(monkeypatch):
    monkeypatch.setenv("JARVIS_CONVERSATION_BRIDGE_REDACT_ENABLED", "false")
    monkeypatch.setenv("JARVIS_CONVERSATION_BRIDGE_MAX_CHARS_PER_TURN", "10")
    assert _stored("c" * 50) == "c" * 10


def test_a_segmented_key_without_a_digit_is_still_a_key():
    key = fc.assemble("sk", "-or-", "abcdefghijklmnopqrstuv")
    assert "[REDACTED:openai-key]" in _stored(f"OPENROUTER {key}")


def test_ordinary_text_is_left_alone():
    text = "pip install sk-learn-compatible-estimator-toolkit; risk-assessmentframeworkoverview"
    assert _stored(text) == text


# ----------------------------------------- every other caller that cut first


def test_last_session_summary_redacts_before_its_field_cap():
    from backend.core.ouroboros.governance import last_session_summary as lss
    cap = lss._PER_FIELD_MAX_CHARS
    out = lss._sanitize_field("x" * (cap - 20) + " " + OPENAI_CLASSIC)
    assert len(out) <= cap and "sk-" not in out


def test_sanitize_and_redact_is_the_one_safe_order():
    out, n = cb.sanitize_and_redact("y" * 30 + " " + OPENAI_CLASSIC, 40)
    assert len(out) <= 40 and "sk-" not in out and n == len(OPENAI_CLASSIC)


# ------------------------------------------------------- one authority


def test_every_detector_reads_the_egress_shape_list():
    from backend.core.ouroboros.governance import semantic_firewall, semantic_guardian
    shapes = tuple(p for _k, p in er.TOKEN_SHAPES)
    assert semantic_firewall._CREDENTIAL_SHAPE_PATTERNS == shapes
    assert tuple(p for p, _h in semantic_guardian._CREDENTIAL_SHAPES[:len(shapes)]) == shapes


def test_the_redactors_call_the_egress_redactor_at_run_time(monkeypatch):
    """A shape the egress redactor learns reaches both prompt redactors."""
    from backend.core.ouroboros.governance import classify_clarify
    novel = "zz-novel-shape"      # low entropy: only the patched shape can catch it
    real = er.redact_text

    def _with_novel(text, *, marker=None):
        out, rep = real(text, marker=marker)
        if novel in out:
            out = out.replace(novel, (marker or (lambda _k: er.REDACTED))("novel"))
            rep.chars += len(novel)
        return out, rep

    monkeypatch.setattr(cb, "redact_text", _with_novel)
    monkeypatch.setattr(classify_clarify, "redact_text", _with_novel)
    assert cb.redact_secrets(f"k {novel}")[0] == "k [REDACTED:novel]"
    assert classify_clarify.sanitize_answer(f"k {novel}") == "k [REDACTED_SECRET]"


@pytest.mark.parametrize("secret", sorted(MISSED.values()))
def test_classify_clarify_redacts_the_full_shape_set(secret):
    from backend.core.ouroboros.governance.classify_clarify import sanitize_answer
    out = sanitize_answer(f"use {secret} please")
    assert secret not in out and "[REDACTED_SECRET]" in out


def test_classify_clarify_cut_leaves_no_prefix():
    from backend.core.ouroboros.governance.classify_clarify import sanitize_answer
    out = sanitize_answer("z" * 30 + " " + OPENAI_CLASSIC, max_chars=40)
    assert "sk-" not in out


@pytest.mark.parametrize("secret", [ASIA_KEY, fc.GOOGLE_API_KEY, fc.JWT])
def test_the_guardian_flags_the_shapes_it_missed(monkeypatch, secret):
    from backend.core.ouroboros.governance.semantic_guardian import SemanticGuardian
    monkeypatch.setenv("JARVIS_SEMANTIC_GUARD_ENABLED", "1")
    hits = {d.pattern for d in SemanticGuardian().inspect(
        file_path="x.py", old_content="", new_content=f"v = '{secret}'\n")}
    assert "credential_shape_introduced" in hits


@pytest.mark.parametrize("secret", [ASIA_KEY, fc.GOOGLE_API_KEY, fc.JWT])
def test_the_firewall_rejects_and_redacts_the_shapes_it_missed(secret):
    from backend.core.ouroboros.governance.semantic_firewall import sanitize_for_firewall
    res = sanitize_for_firewall(f"goal {secret}")
    assert res.rejected and secret not in res.sanitized


def test_the_firewall_redacts_before_its_log_cut():
    from backend.core.ouroboros.governance.semantic_firewall import sanitize_for_firewall
    res = sanitize_for_firewall("w" * 190 + " " + OPENAI_CLASSIC)
    assert "sk-" not in res.sanitized


# ------------------------------------------------------ the authority itself


def test_an_anthropic_key_is_labelled_before_the_broader_sk_shape():
    _out, rep = er.redact_text(f"k {fc.ANTHROPIC_KEY}")
    assert rep.kinds == ["anthropic_key"]


def test_a_pem_header_without_its_end_line_still_redacts_the_body():
    cut = fc.PEM_PRIVATE_KEY.split("-----END")[0]
    out, _ = er.redact_text("before\n" + cut)
    assert fc.PEM_BODY not in out and out.startswith("before\n")


def test_scanning_scrubbed_text_again_finds_nothing_new():
    marker = cb._bridge_marker
    text = f"{DB_PASSWORD_NAME}=hunter2{_body(8)}\nAPI_KEY = 'v{_body(9)}'\n{fc.url_with_credentials()} {OPENAI_CLASSIC}"
    once, first = er.redact_text(text, marker=marker)
    twice, second = er.redact_text(once, marker=marker)
    assert first.redactions and twice == once and second.redactions == 0


@pytest.mark.parametrize("cap", range(0, 30))
def test_truncate_redacted_never_splits_a_marker(cap):
    text = "ab [REDACTED:openai-key] cd [REDACTED] e"
    out = er.truncate_redacted(text, cap)
    assert len(out) <= cap and text.startswith(out)
    assert out.count("[") == out.count("]")

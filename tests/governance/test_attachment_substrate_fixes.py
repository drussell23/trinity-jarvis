"""The attachment substrate's defects of paper §114.8 (4, 5, 7-13), as contracts.

One authority (``attachment_admission.admit_file``) decides whether a file
may become an attachment, for every producer: ``/attach``, ``@path``, the
intake hoist and ``Attachment.from_file``. These tests drive each producer and
each provider lane with harmless files under ``tmp_path``: "protected" files
are PNG bytes in a fake ``.ssh`` folder, never a real secret, and every
provider client is a fake.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import attachment_admission as admission
from backend.core.ouroboros.governance.op_context import (
    Attachment,
    OperationContext,
    admit_attachments,
)
from backend.core.ouroboros.governance.providers import _serialize_attachments

from tests.support.operator_files import operator_files_in_tmp  # noqa: F401,E402 -- the fixture, by name

# The attachments these tests write are the operator's files (tests/support/operator_files.py).
pytestmark = pytest.mark.usefixtures("operator_files_in_tmp")


PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
PNG_B = b"\x89PNG\r\n\x1a\n" + b"other pixels"
PDF = b"%PDF-1.4 a document"
_FUTURE_DL = datetime(2099, 1, 1, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _fresh_record():
    admission.reset_for_tests()
    yield
    admission.reset_for_tests()


def _write(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def _protected(tmp_path: Path, folder: str = ".ssh") -> str:
    """A harmless PNG inside a folder the protected-path list names (its own bytes)."""
    return _write(tmp_path / folder / "id_test.png", PNG + b" stand-in for a key")


def _policy(monkeypatch, **over):
    real = policy_file.section

    def section(name):
        got = real(name)
        return {**got, **over} if name == admission.SECTION else got
    monkeypatch.setattr(policy_file, "section", section)


def _ctx(atts, op_id="op-attach-test", route=""):
    ctx = OperationContext.create(target_files=("docs/file.md",), description="x",
                                  op_id=op_id, attachments=tuple(atts))
    if route:
        import dataclasses
        ctx = dataclasses.replace(ctx, provider_route=route)
    return ctx


def _records(caplog, verdict):
    return [r.getMessage() for r in caplog.records if f"[Attachments] {verdict}" in r.getMessage()]


# ---------------------------------------------------------------------------
# #4 -- links, chains, `..` and case cannot carry a protected file past the check
# ---------------------------------------------------------------------------


def test_symlink_named_like_an_image_into_a_protected_folder_is_refused(tmp_path):
    link = tmp_path / "bug.png"
    os.symlink(_protected(tmp_path), link)
    with pytest.raises(admission.AttachmentRefused, match="protected"):
        admission.admit_file(str(link))
    with pytest.raises(ValueError, match="protected"):
        Attachment.from_file(str(link), kind="user_provided")


def test_symlink_chain_is_followed_to_its_end(tmp_path):
    hop2 = tmp_path / "b" / "hop2.png"
    hop2.parent.mkdir()
    os.symlink(_protected(tmp_path), hop2)
    hop1 = tmp_path / "hop1.png"
    os.symlink(hop2, hop1)
    with pytest.raises(admission.AttachmentRefused, match="protected"):
        admission.admit_file(str(hop1))


def test_dotdot_traversal_into_a_protected_folder_is_refused(tmp_path):
    _protected(tmp_path)
    (tmp_path / "pics").mkdir()
    with pytest.raises(admission.AttachmentRefused, match="protected"):
        admission.admit_file(str(tmp_path / "pics" / ".." / ".ssh" / "id_test.png"))


def test_case_variant_of_a_protected_folder_is_refused(tmp_path):
    secret = _protected(tmp_path, folder=".SSH")
    with pytest.raises(admission.AttachmentRefused, match="protected"):
        admission.admit_file(secret)


def test_the_record_names_the_real_path_not_the_link(tmp_path):
    target = _write(tmp_path / "real" / "shot.png", PNG)
    link = tmp_path / "alias.png"
    os.symlink(target, link)
    att = Attachment.from_file(str(link), kind="user_provided")
    assert att.image_path == os.path.realpath(target)


def test_a_protected_check_that_cannot_run_refuses(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance import tool_executor

    def broken(_path):
        raise RuntimeError("manifest unreadable")
    monkeypatch.setattr(tool_executor, "_is_protected_path", broken)
    with pytest.raises(admission.AttachmentRefused, match="could not run"):
        admission.admit_file(_write(tmp_path / "ok.png", PNG))


def test_a_missing_policy_section_refuses_by_name(tmp_path, monkeypatch):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n: {} if n == admission.SECTION else real(n))
    with pytest.raises(admission.AttachmentRefused, match="has no attachments section"):
        admission.admit_file(_write(tmp_path / "ok.png", PNG))


def test_a_relative_path_with_no_root_is_refused_not_read_from_the_cwd(tmp_path, monkeypatch):
    _write(tmp_path / "here.png", PNG)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(admission.AttachmentRefused, match="relative"):
        admission.admit_file("here.png")
    assert admission.admit_file("here.png", repo_root=str(tmp_path)).real_path == os.path.realpath(
        str(tmp_path / "here.png"))


# ---------------------------------------------------------------------------
# #11 -- the type comes from the bytes; the hash is checked when sent
# ---------------------------------------------------------------------------


def test_a_riff_file_that_is_not_webp_is_refused(tmp_path):
    # RIFF is the first of webp's two signature pairs; a WAVE file matches it and not the second.
    wav = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\0" * 16
    with pytest.raises(admission.AttachmentRefused, match="bytes are none of"):
        admission.admit_file(_write(tmp_path / "sound.webp", wav))
    webp = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\0" * 16
    assert admission.admit_file(_write(tmp_path / "real.webp", webp)).mime_type == "image/webp"


def test_claude_is_sent_a_pdf_as_a_document_block(tmp_path):
    att = Attachment.from_file(_write(tmp_path / "spec.pdf", PDF), kind="user_provided")
    (block,) = _serialize_attachments(_ctx([att]), provider_kind="claude", purpose="generate")
    assert block["type"] == "document" and block["source"]["media_type"] == "application/pdf"
    png = Attachment.from_file(_write(tmp_path / "shot.png", PNG), kind="user_provided")
    (block,) = _serialize_attachments(_ctx([png]), provider_kind="claude", purpose="generate")
    assert block["type"] == "image"


def test_a_pdf_named_png_is_refused(tmp_path):
    with pytest.raises(admission.AttachmentRefused, match="bytes are application/pdf"):
        admission.admit_file(_write(tmp_path / "report.png", PDF))


def test_a_text_file_is_not_an_attachment_whatever_its_name(tmp_path):
    with pytest.raises(admission.AttachmentRefused, match="bytes are none of"):
        admission.admit_file(_write(tmp_path / "auth.py", b"def f():\n    pass\n"))


def test_the_type_is_the_bytes_type(tmp_path):
    assert admission.admit_file(_write(tmp_path / "doc.pdf", PDF)).mime_type == "application/pdf"
    assert admission.admit_file(_write(tmp_path / "noext", PNG)).mime_type == "image/png"


def test_a_file_swapped_after_intake_is_withheld_not_sent(tmp_path, caplog):
    path = _write(tmp_path / "shot.png", PNG)
    ctx = _ctx([Attachment.from_file(path, kind="user_provided")])
    _write(tmp_path / "shot.png", PNG_B)
    with caplog.at_level(logging.WARNING):
        assert _serialize_attachments(ctx, provider_kind="claude", purpose="generate") == []
    assert any("integrity" in m and "op=op-attach-test" in m for m in _records(caplog, "withheld"))


def test_a_link_retargeted_after_intake_cannot_redirect_the_read(tmp_path):
    good = _write(tmp_path / "good.png", PNG)
    link = tmp_path / "view.png"
    os.symlink(good, link)
    ctx = _ctx([Attachment.from_file(str(link), kind="user_provided")])
    os.unlink(link)
    os.symlink(_protected(tmp_path), link)
    blocks = _serialize_attachments(ctx, provider_kind="claude", purpose="generate")
    assert base64.b64decode(blocks[0]["source"]["data"]) == PNG


def test_a_record_whose_bytes_are_not_its_type_is_withheld(tmp_path, caplog):
    path = _write(tmp_path / "forged.png", PDF)
    forged = Attachment(kind="user_provided", image_path=path, mime_type="image/png",
                        hash8=hashlib.sha256(PDF).hexdigest()[:8], ts=0.0)
    with caplog.at_level(logging.WARNING):
        assert _serialize_attachments(_ctx([forged]), provider_kind="claude") == []
    assert any("not image/png" in m for m in _records(caplog, "withheld"))


# ---------------------------------------------------------------------------
# #9 -- a per-operation bound and per-provider request bounds, from policy
# ---------------------------------------------------------------------------


def test_one_file_is_held_to_the_per_file_cap(tmp_path, monkeypatch):
    _policy(monkeypatch, max_file_bytes=100)
    assert admission.admit_file(_write(tmp_path / "at.png", PNG + b"x" * (100 - len(PNG)))).size == 100
    with pytest.raises(admission.AttachmentRefused, match="100-byte cap"):
        admission.admit_file(_write(tmp_path / "over.png", PNG + b"x" * (101 - len(PNG))))


def test_the_policy_keeps_a_whole_operation_under_claudes_request_limit():
    pol = admission.policy()
    as_sent = 4 * ((pol.max_operation_bytes + 2) // 3)
    assert as_sent <= pol.request_media_bytes["claude"] < 32_000_000


def test_eight_large_attachments_are_bounded_per_operation(tmp_path, monkeypatch, caplog):
    _policy(monkeypatch, max_file_bytes=200, max_operation_bytes=450)
    paths = [_write(tmp_path / f"big{i}.png", PNG + bytes([i]) * 180) for i in range(8)]
    kept, refused = admit_attachments(paths, kind="user_provided")
    assert len(kept) == 2 and len(refused) == 6
    assert all("past 450" in why for _, why in refused)


def test_a_request_is_held_to_its_providers_media_bound(tmp_path, monkeypatch, caplog):
    atts = [Attachment.from_file(_write(tmp_path / f"m{i}.png", PNG + bytes([i]) * 60),
                                 kind="user_provided") for i in range(4)]
    _policy(monkeypatch, request_media_bytes={"claude": 200, "doubleword": 200, "jprime": 200})
    with caplog.at_level(logging.WARNING):
        blocks = _serialize_attachments(_ctx(atts), provider_kind="claude")
    assert len(blocks) == 2
    sent = sum(len(b["source"]["data"]) for b in blocks)
    assert sent <= 200
    assert len(_records(caplog, "withheld")) == 2


# ---------------------------------------------------------------------------
# #13 -- the hoist checks every entry and drops only the bad one
# ---------------------------------------------------------------------------


def _hoist(ctx, entries, root=None):
    from backend.core.ouroboros.governance.intake.unified_intake_router import (
        _hoist_user_attachments,
    )
    env = SimpleNamespace(evidence={"user_attachments": entries}, source="voice_human")
    return asyncio.run(_hoist_user_attachments(ctx, env, root))


def test_one_bad_entry_among_good_ones_drops_alone(tmp_path, caplog):
    good1 = _write(tmp_path / "a.png", PNG)
    good2 = _write(tmp_path / "b.png", PNG_B)
    link = tmp_path / "bug.png"
    os.symlink(_protected(tmp_path), link)
    entries = [{"path": good1}, {"path": str(link)}, {"path": str(tmp_path / "gone.png")},
               "not-a-dict", {"path": good2}]
    with caplog.at_level(logging.INFO):
        ctx = _hoist(_ctx([], op_id="op-hoist"), entries)
    assert [a.hash8 for a in ctx.attachments] == [
        hashlib.sha256(PNG).hexdigest()[:8], hashlib.sha256(PNG_B).hexdigest()[:8]]
    refused = _records(caplog, "refused")
    assert len(refused) == 3 and all("op=op-hoist" in m for m in refused)
    assert any("protected" in m for m in refused)


def test_a_refusal_is_an_event_on_the_operations_record(tmp_path, monkeypatch):
    from backend.core import event_spine as es, policy_file
    from backend.core.ouroboros.governance import op_events
    # The policy's own section, so a key the spine comes to require is present here too;
    # only the sizes and timings this test needs are its own.
    settings = es.parse({
        **policy_file.section("event_spine"),
        "max_events": 50, "max_age_s": 3600, "segment_events": 50, "queue_max": 64, "batch_max": 8,
        "lock_timeout_s": 2, "say_max_chars": 200, "event_max_bytes": 4000, "id_block": 4,
        "poll_min_s": 0.01, "poll_max_s": 0.05, "read_max": 50, "op_refs_max": 8,
        "who": {"kernel": "JARVIS", "ov": "O+V"}, "reserve": {"kernel": ["finding"], "ov": ["finding", "op"]},
    })
    es.reset_for_tests(); op_events.reset_for_tests()
    monkeypatch.setattr(es, "settings", lambda: settings)
    monkeypatch.setattr(es, "directory", lambda: tmp_path / "event_spine")
    spine = es.attach("ov")
    try:
        _hoist(_ctx([], op_id="op-evented"), [{"path": str(tmp_path / "gone.png")}])
        assert spine.flush(5)
        (event,) = [e for e in es.read().events if e["kind"] == "op.attachment"]
        assert event["data"]["op_id"] == "op-evented" and event["data"]["verdict"] == "refused"
    finally:
        es.reset_for_tests(); op_events.reset_for_tests()


def test_a_direct_producer_is_held_to_the_protected_path_check(tmp_path):
    link = tmp_path / "shot.png"
    os.symlink(_protected(tmp_path), link)
    ctx = _hoist(_ctx([], op_id="op-direct"), [{"path": str(link), "kind": "user_provided"}])
    assert ctx.attachments == ()


def test_a_ninth_attachment_costs_only_itself(tmp_path):
    paths = [{"path": _write(tmp_path / f"f{i}.png", PNG + bytes([i]))} for i in range(9)]
    ctx = _hoist(_ctx([], op_id="op-nine"), paths)
    assert len(ctx.attachments) == 8


# ---------------------------------------------------------------------------
# #5 -- J-Prime sends the attachments, or the record says why not
# ---------------------------------------------------------------------------


class _MediaClient:
    """A fake J-Prime client that records what it is sent."""

    def __init__(self, content):
        self.calls = []
        self._content = content

    async def generate(self, prompt, system_prompt=None, max_tokens=4096, temperature=0.7,
                       model_name=None, task_profile=None, media_parts=None, **kw):
        self.calls.append({"prompt": prompt, "media_parts": media_parts})
        resp = MagicMock()
        resp.content, resp.model, resp.tokens_used, resp.metadata = self._content, "t", 1, {}
        return resp


def _noop_reply():
    import json
    return json.dumps({"schema_version": "2b.1-noop", "reason": "already there"})


def _jprime_run(tmp_path, client, atts, op_id, tools_enabled=False):
    from backend.core.ouroboros.governance.providers import PrimeProvider
    _write(tmp_path / "docs" / "file.md", b"alpha\n")
    provider = PrimeProvider(prime_client=client, repo_root=tmp_path, tools_enabled=tools_enabled)
    try:
        asyncio.run(provider.generate(_ctx(atts, op_id=op_id), _FUTURE_DL))
    except Exception:  # noqa: BLE001 -- the reply's fate is not under test; the request is
        pass


@pytest.mark.parametrize("tools_enabled", [False, True])  # True: the inline tool loop's call
def test_jprime_sends_image_parts_to_a_client_that_takes_them(tmp_path, caplog, tools_enabled):
    att = Attachment.from_file(_write(tmp_path / "shot.png", PNG), kind="user_provided")
    client = _MediaClient(_noop_reply())
    with caplog.at_level(logging.INFO):
        _jprime_run(tmp_path, client, [att], "op-jprime-media", tools_enabled)
    parts = client.calls[0]["media_parts"]
    assert parts == [{"type": "image_url",
                      "image_url": {"url": "data:image/png;base64," + base64.b64encode(PNG).decode()}}]
    assert any("[PrimeProvider] multi_modal op=op-jprime-media" in r.getMessage() for r in caplog.records)


def test_jprime_withholds_a_pdf_and_says_so(tmp_path, caplog):
    img = Attachment.from_file(_write(tmp_path / "shot.png", PNG), kind="user_provided")
    pdf = Attachment.from_file(_write(tmp_path / "doc.pdf", PDF), kind="user_provided")
    client = _MediaClient(_noop_reply())
    with caplog.at_level(logging.WARNING):
        _jprime_run(tmp_path, client, [img, pdf], "op-jprime-pdf")
    assert len(client.calls[0]["media_parts"]) == 1
    withheld = _records(caplog, "withheld")
    assert any("op=op-jprime-pdf" in m and "application/pdf" in m and "jprime" in m for m in withheld)


def test_a_text_only_client_is_never_a_silent_drop(tmp_path, caplog):
    att = Attachment.from_file(_write(tmp_path / "shot.png", PNG), kind="user_provided")
    client = AsyncMock()
    client.generate = AsyncMock(return_value=MagicMock(content=_noop_reply(), model="t",
                                                       tokens_used=1, metadata={}))
    from backend.core.ouroboros.governance.providers import PrimeProvider
    _write(tmp_path / "docs" / "file.md", b"alpha\n")
    with caplog.at_level(logging.WARNING):
        try:
            asyncio.run(PrimeProvider(prime_client=client, repo_root=tmp_path).generate(
                _ctx([att], op_id="op-text-only"), _FUTURE_DL))
        except Exception:  # noqa: BLE001
            pass
    assert "media_parts" not in client.generate.await_args.kwargs
    assert any("op=op-text-only" in m and "text only" in m for m in _records(caplog, "withheld"))


def test_prime_client_puts_media_parts_in_the_user_message():
    from backend.core.prime_client import PrimeClient, PrimeRequest
    part = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    payload = PrimeClient._build_payload(object.__new__(PrimeClient),
                                         PrimeRequest(prompt="look", media_parts=[part]))
    assert payload["messages"][-1] == {"role": "user",
                                       "content": [{"type": "text", "text": "look"}, part]}
    plain = PrimeClient._build_payload(object.__new__(PrimeClient), PrimeRequest(prompt="look"))
    assert plain["messages"][-1]["content"] == "look"


def test_prime_client_generate_carries_media_parts_to_the_request(monkeypatch):
    from backend.core.prime_client import PrimeClient
    client = object.__new__(PrimeClient)
    sent = []

    async def execute(request):
        sent.append(request)
        return "ok"
    monkeypatch.setattr(client, "_execute_request", execute, raising=False)
    part = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    asyncio.run(client.generate("look", media_parts=[part]))
    assert sent[0].media_parts == [part] and "media_parts" not in sent[0].metadata


def test_each_withheld_attachment_is_said_once_per_operation(tmp_path, caplog):
    pdf = Attachment.from_file(_write(tmp_path / "doc.pdf", PDF), kind="user_provided")
    ctx = _ctx([pdf], op_id="op-rounds")
    with caplog.at_level(logging.WARNING):
        for _ in range(3):  # a tool loop rebuilds its request every round
            _serialize_attachments(ctx, provider_kind="doubleword")
    assert len(_records(caplog, "withheld")) == 1


def test_a_route_strip_is_said_not_silent(tmp_path, caplog):
    att = Attachment.from_file(_write(tmp_path / "shot.png", PNG), kind="user_provided")
    with caplog.at_level(logging.WARNING):
        assert _serialize_attachments(_ctx([att], route="background"), provider_kind="jprime") == []
    assert any("route background" in m for m in _records(caplog, "withheld"))


# ---------------------------------------------------------------------------
# #8 -- the multi_modal line carries the op id
# ---------------------------------------------------------------------------


def test_multi_modal_line_names_the_op(tmp_path, caplog):
    from backend.core.ouroboros.governance.providers import _log_multi_modal
    att = Attachment.from_file(_write(tmp_path / "shot.png", PNG), kind="user_provided")
    with caplog.at_level(logging.INFO):
        _log_multi_modal("[ClaudeProvider]", _ctx([att], op_id="op-logline"), 1)
    assert any("multi_modal op=op-logline " in r.getMessage() for r in caplog.records)


def test_no_provider_reads_the_nonexistent_operation_id_field():
    root = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance"
    for name in ("providers.py", "doubleword_provider.py"):
        src = (root / name).read_text()
        assert 'getattr(context, "operation_id", "-")' not in src
        assert 'getattr(ctx, "operation_id", f"dw-' not in src


def test_doubleword_says_its_multi_modal_line_through_the_shared_helper():
    # Driving DoubleWord's realtime path needs its whole transport; the helper's own line is
    # tested above, so this pins that the provider calls it with its tag and the context.
    import ast
    root = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance"
    tree = ast.parse((root / "doubleword_provider.py").read_text())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
             and n.func.id == "_dw_log_multi_modal"]
    assert len(calls) == 1
    tag, ctx_arg = calls[0].args[:2]
    assert tag.value == "[DoublewordProvider]" and ctx_arg.id == "context"


# ---------------------------------------------------------------------------
# #10 -- the DoubleWord ceiling weighs text, not an image's base64
# ---------------------------------------------------------------------------


def _dw_body(text_chars, image_bytes):
    data = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * image_bytes).decode()
    return {"model": "m", "messages": [
        {"role": "system", "content": "s"},
        {"role": "user", "content": [{"type": "text", "text": "x" * text_chars},
                                     {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}]},
    ]}


def test_an_image_over_440_kib_is_not_overweight_text(monkeypatch):
    from backend.core.ouroboros.governance import dw_egress_interceptor as egi
    monkeypatch.setattr(egi, "_model_card_char_budget", lambda _m: None)
    monkeypatch.setenv("JARVIS_DW_EGRESS_MAX_CHARS", "600000")
    body = _dw_body(1000, 1024 * 1024)
    assert egi.estimate_body_chars(body) == 1001
    egi.assert_egress_weight(body, "m")  # no raise: the image is not prompt text
    # The ceiling still holds the text beside an image to it.
    monkeypatch.setenv("JARVIS_DW_EGRESS_MAX_CHARS", "1000")
    with pytest.raises(egi.LocalEgressOverweightError):
        egi.assert_egress_weight(_dw_body(5000, 10), "m")


# ---------------------------------------------------------------------------
# #7 -- the documented @path form, round trip through the REPL and the hoist
# ---------------------------------------------------------------------------


class _Console:
    def __init__(self):
        self.lines = []

    def print(self, text, **_kw):
        self.lines.append(str(text))


class _Router:
    def __init__(self):
        self.envelopes = []

    async def ingest(self, envelope):
        self.envelopes.append(envelope)
        return "enqueued"


def _repl(root):
    from backend.core.ouroboros.battle_test.serpent_flow import SerpentREPL

    class _Repl:
        _handle_attach = SerpentREPL._handle_attach
        _attach_say = SerpentREPL._attach_say
        _admit_attachment = SerpentREPL._admit_attachment
        _attach_admitted = SerpentREPL._attach_admitted
        _polish_mentions = SerpentREPL._polish_mentions

    repl = _Repl()
    repl._flow = SimpleNamespace(console=_Console(), _repo_path=root)
    repl._gls = SimpleNamespace(_intake_router=_Router())
    return repl


def test_a_mention_that_cannot_be_attached_stays_in_the_goal(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_REPL_INPUT_POLISH_ENABLED", raising=False)
    _write(tmp_path / "backend" / "auth.py", b"def login():\n    pass\n")
    repl = _repl(tmp_path)
    line = asyncio.run(repl._polish_mentions("@backend/auth.py do X"))
    assert line == "@backend/auth.py do X"
    assert repl._gls._intake_router.envelopes == []
    assert any("@backend/auth.py stays in the goal" in t and "none of" in t
               for t in repl._flow.console.lines)


def test_a_relative_image_mention_attaches_and_round_trips_to_the_hoist(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_REPL_INPUT_POLISH_ENABLED", raising=False)
    shot = _write(tmp_path / "docs" / "shot.png", PNG)
    repl = _repl(tmp_path)
    line = asyncio.run(repl._polish_mentions("look at @docs/shot.png please"))
    assert line == "look at please"
    (env,) = repl._gls._intake_router.envelopes
    assert env.evidence["user_attachments"] == [{"path": os.path.realpath(shot), "kind": "user_provided"}]
    ctx = _hoist(_ctx([], op_id="op-mention"), env.evidence["user_attachments"])
    assert [a.hash8 for a in ctx.attachments] == [hashlib.sha256(PNG).hexdigest()[:8]]


def test_only_attached_mentions_leave_the_line():
    from backend.core.ouroboros.battle_test.repl_input_polish import extract_attachments
    out = extract_attachments("see @a.png and @b.py now", attached={"a.png"})
    assert out.cleaned_line == "see and @b.py now"
    assert out.paths == ("a.png",)


def test_attach_refuses_a_symlink_into_a_protected_folder(tmp_path):
    link = tmp_path / "bug.png"
    os.symlink(_protected(tmp_path), link)
    repl = _repl(tmp_path)
    asyncio.run(repl._handle_attach(f"/attach {link}"))
    assert repl._gls._intake_router.envelopes == []
    assert any("protected" in t for t in repl._flow.console.lines)


def test_attach_submits_the_real_path_of_an_admitted_file(tmp_path):
    shot = _write(tmp_path / "pics" / "shot.png", PNG)
    repl = _repl(tmp_path)
    asyncio.run(repl._handle_attach("/attach pics/shot.png the login form"))
    (env,) = repl._gls._intake_router.envelopes
    assert env.description == "the login form"
    assert env.evidence["user_attachments"][0]["path"] == os.path.realpath(shot)

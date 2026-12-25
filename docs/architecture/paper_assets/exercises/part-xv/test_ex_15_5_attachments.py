"""Tests for Exercise 15.5. Run: pytest docs/architecture/paper_assets/exercises/part-xv -k ex_15_5"""
from __future__ import annotations

import base64
import dataclasses
import hashlib
import importlib.util
import os
import random
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from _exlib import load

m = load("ex_15_5_attachments")

# The formats' published signatures, written out here so a wrong table in the module cannot pass.
PNG = bytes.fromhex("89504e470d0a1a0a")
JPEG = bytes.fromhex("ffd8ff")
PDF = b"%PDF-"
ALL_TYPES = ["application/pdf", "image/jpeg", "image/png", "image/webp"]
EXT_OF = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "application/pdf": ".pdf"}
NONE_OF = f"its bytes are none of {ALL_TYPES}"


def signed(mime, tail=b""):
    """A file of type *mime* by its bytes: the signature, then *tail*."""
    if mime == "image/webp":
        return b"RIFF" + (4 + len(tail)).to_bytes(4, "little") + b"WEBP" + tail
    return {"image/png": PNG, "image/jpeg": JPEG, "application/pdf": PDF}[mime] + tail


def b64len(n):
    return 4 * ((n + 2) // 3)


FIXTURES = [
    ("shot.png", signed("image/png", b" png body")), ("Frame.JPG", signed("image/jpeg", b"\xe0 jpeg")),
    ("doc.pdf", signed("application/pdf", b"1.4 tiny")), ("pic.webp", signed("image/webp", b"VP8 ")),
    ("shot.bin", signed("image/png", b" no known extension")), ("noext", signed("image/webp", b"VP8L")),
    ("pdf_named.png", signed("application/pdf", b"1.7")), ("jpeg_named.webp", signed("image/jpeg", b"x")),
    ("fake.png", b"\x89PNG fake png"), ("riff.webp", b"RIFF\x10\x00\x00\x00AVI LIST"),
    ("notes.gif", b"GIF89a"), ("secret.env", b"KEY=1"), ("big.png", signed("image/png", b"x" * 92)),
]


@pytest.fixture
def files(tmp_path):
    out = {}
    for name, data in FIXTURES:
        p = tmp_path / name
        p.write_bytes(data)
        out[name] = str(p)
    return out


def raw(name):
    return dict(FIXTURES)[name]


def small_policy(**kw):
    return dataclasses.replace(m.POLICY, **kw)


def test_from_file_derives_hash_and_mime(files):
    a = m.Attachment.from_file(files["Frame.JPG"], kind="user_provided", app_id="com.apple.Terminal", ts=3.0)
    assert a.mime_type == "image/jpeg" and a.hash8 == hashlib.sha256(raw("Frame.JPG")).hexdigest()[:8]
    assert (a.kind, a.ts, a.app_id) == ("user_provided", 3.0, "com.apple.Terminal")
    assert a.image_path == os.path.realpath(files["Frame.JPG"])             # the REAL path is recorded
    assert m.Attachment.from_file(files["doc.pdf"], kind="user_provided").mime_type == "application/pdf"
    assert m.Attachment.from_file(files["pic.webp"], kind="user_provided").mime_type == "image/webp"
    with pytest.raises(m.AttachmentRefused, match="is relative and there is no repository root"):
        m.Attachment.from_file("relative/shot.png", kind="user_provided")
    with pytest.raises(FileNotFoundError) as missing:
        m.Attachment.from_file(files["shot.png"] + ".missing.png", kind="user_provided")
    assert isinstance(missing.value, m.AttachmentRefused) and "is not a file that exists" in str(missing.value)
    with pytest.raises(m.AttachmentRefused, match="no path was given"):
        m.Attachment.from_file("   ", kind="user_provided")
    for bad in ("notes.gif", "secret.env"):
        with pytest.raises(ValueError):
            m.Attachment.from_file(files[bad], kind="user_provided")
    with pytest.raises(ValueError):
        m.Attachment.from_file(files["shot.png"], kind="screenshot")


def test_type_comes_from_the_bytes(files):
    assert m.Attachment.from_file(files["shot.bin"], kind="user_provided").mime_type == "image/png"
    assert m.Attachment.from_file(files["noext"], kind="user_provided").mime_type == "image/webp"
    assert m.sniff(signed("image/jpeg")) == "image/jpeg" and m.sniff(signed("application/pdf")) == "application/pdf"
    assert m.sniff(signed("image/webp")) == "image/webp" and m.sniff(signed("image/png", b"...")) == "image/png"
    assert m.sniff(raw("riff.webp")) is None and m.sniff(b"RIFF") is None and m.sniff(PNG[:7]) is None
    assert m.sniff(b"") is None and m.head_len() == 12
    m.check_type(raw("doc.pdf"), "application/pdf")
    with pytest.raises(m.AttachmentRefused, match="its bytes are application/pdf, not image/png"):
        m.check_type(raw("doc.pdf"), "image/png")
    with pytest.raises(m.AttachmentRefused, match="its bytes are no allowed type, not image/png"):
        m.check_type(raw("fake.png"), "image/png")


def test_extension_naming_another_type_is_refused(files):
    for name, said, real in [("pdf_named.png", "image/png", "application/pdf"),
                             ("jpeg_named.webp", "image/webp", "image/jpeg")]:
        with pytest.raises(m.AttachmentRefused) as info:
            m.Attachment.from_file(files[name], kind="user_provided")
        assert str(info.value) == f"its name says {said} but its bytes are {real}"
        assert isinstance(info.value, ValueError)


def test_unknown_bytes_are_refused(files):
    for name in ("fake.png", "riff.webp", "notes.gif"):
        with pytest.raises(m.AttachmentRefused) as info:
            m.Attachment.from_file(files[name], kind="user_provided")
        assert str(info.value) == NONE_OF


def test_size_cap_is_checked_before_the_type(tmp_path):
    pol = small_policy(max_file_bytes=100)
    ok, over, junk = tmp_path / "ok.png", tmp_path / "over.png", tmp_path / "junk.png"
    ok.write_bytes(signed("image/png", b"z" * 92))
    over.write_bytes(signed("image/png", b"z" * 93))
    junk.write_bytes(b"?" * 101)
    found = m.admit_file(str(ok), policy=pol)
    assert (found.size, found.mime_type) == (100, "image/png")
    assert found.hash8 == hashlib.sha256(ok.read_bytes()).hexdigest()[:8]
    for p in (over, junk):
        with pytest.raises(m.AttachmentRefused) as info:
            m.Attachment.from_file(str(p), kind="user_provided", policy=pol)
        assert str(info.value) == "it is over the 100-byte cap for one file"


def test_protected_paths_are_refused_by_every_name(tmp_path):
    (tmp_path / ".ssh").mkdir()
    key = tmp_path / ".ssh" / "key.png"
    key.write_bytes(signed("image/png"))
    link = tmp_path / "bug.png"
    link.symlink_to(key)
    for p in (key, link):                       # the link is caught by its real path
        with pytest.raises(m.AttachmentRefused) as info:
            m.Attachment.from_file(str(p), kind="user_provided")
        assert str(info.value) == "protected path: protected path pattern '.ssh/' matched"
    def boom(name):
        raise RuntimeError("no zones file")
    plain = tmp_path / "plain.png"
    plain.write_bytes(signed("image/png"))
    with pytest.raises(m.AttachmentRefused, match=r"could not run \(no zones file\); refusing"):
        m.admit_file(str(plain), is_protected=boom)


def test_relative_path_under_a_root_and_the_names_asked(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.png").write_bytes(signed("image/png"))
    asked = []
    found = m.admit_file("sub/a.png", repo_root=str(tmp_path), is_protected=lambda n: asked.append(n))
    real = os.path.realpath(tmp_path / "sub" / "a.png")
    assert found.real_path == real and found.mime_type == "image/png"
    assert asked[0] == "sub/a.png" and real in asked and len(asked) == len(set(asked))
    found_abs = m.admit_file(real, is_protected=lambda n: asked.append(n))
    assert found_abs.hash8 == found.hash8


@pytest.mark.parametrize("field, value", [
    ("kind", "pre-apply"), ("image_path", ""), ("image_path", "rel.png"), ("image_path", "/" + "a" * 512),
    ("mime_type", "image/gif"), ("hash8", "ABCDEF12"), ("hash8", "abcdef1"), ("hash8", 12345678),
    ("ts", -0.5), ("ts", "1"), ("app_id", ""), ("app_id", "x" * 257),
])
def test_post_init_rejects(field, value):
    ok = dict(kind="post_apply", image_path="/tmp/a.png", mime_type="image/png", hash8="0a1b2c3d", ts=0.0)
    ok[field] = value
    with pytest.raises(ValueError):
        m.Attachment(**ok)


def test_boundaries_accepted_and_repr_redacts():
    a = m.Attachment(kind="pre_apply", image_path="/" + "p" * 511, mime_type="image/webp",
                     hash8="deadbeef", ts=0, app_id="y" * 256)
    assert len(a.image_path) == 512
    b = m.Attachment(kind="user_provided", image_path="/Users/me/private/bug.png", mime_type="image/png",
                     hash8="00ff00ff", ts=1.5)
    assert repr(b) == ("Attachment(kind='user_provided', hash8='00ff00ff', mime='image/png', "
                       "app_id=None, path=<redacted:basename='bug.png'>)")
    assert "private" not in str(b)


def test_read_bytes_cap_and_verified_read(files):
    a = m.Attachment.from_file(files["big.png"], kind="user_provided")
    assert a.read_bytes(max_bytes=100) == raw("big.png") == a.read_bytes_verified(max_bytes=100)
    with pytest.raises(ValueError):
        a.read_bytes(max_bytes=99)
    with pytest.raises(ValueError):
        a.read_bytes(max_bytes=0)
    Path(files["big.png"]).write_bytes(signed("image/png", b"y" * 92))      # same size, new bytes
    assert a.read_bytes() != raw("big.png")                                 # the plain read does not notice
    with pytest.raises(ValueError):
        a.read_bytes_verified()
    os.unlink(files["big.png"])
    with pytest.raises(FileNotFoundError):
        a.read_bytes()


def test_context_cap_and_types(files):
    a = m.Attachment.from_file(files["shot.png"], kind="user_provided")
    assert m.check_ctx_attachments([a] * 8) == (a,) * 8
    with pytest.raises(ValueError):
        m.check_ctx_attachments([a] * 9)
    with pytest.raises(TypeError):
        m.check_ctx_attachments([a, files["shot.png"]])


@pytest.mark.parametrize("raw_value, want", [(None, True), ("true", True), (" OFF ", False), ("False", False),
                                             ("0", False), ("no", False), ("nope", True), ("", True)])
def test_kill_switch(raw_value, want):
    env = {} if raw_value is None else {m.GENERATE_ENV: raw_value}
    assert m.generate_enabled(env) is want


def test_send_rules_come_from_the_policy():
    claude, dw = m.send_rules("claude"), m.send_rules("doubleword")
    assert "application/pdf" in claude.types and "application/pdf" not in dw.types
    assert set(dw.types) == {"image/png", "image/jpeg", "image/webp"} == set(m.send_rules("jprime").types)
    assert claude.max_file_bytes == m.POLICY.max_file_bytes and claude.request_bytes > 0
    with pytest.raises(ValueError):
        m.send_rules("gemini")
    with pytest.raises(ValueError):
        m.send_rules("Claude")                  # the serializer normalises; send_rules does not


def test_serializer_gates_and_shapes(files):
    png = m.Attachment.from_file(files["shot.png"], kind="user_provided")
    pdf = m.Attachment.from_file(files["doc.pdf"], kind="user_provided")
    both = (pdf, png)
    assert m.serialize(both, provider_kind="claude", purpose="summarize") == []
    assert m.serialize(both, provider_kind="claude", env={m.GENERATE_ENV: "off"}) == []
    assert m.serialize(both, provider_kind="claude", purpose="visual_verify",
                       env={m.GENERATE_ENV: "off"}) != []          # the switch is GENERATE-only
    assert m.serialize((), provider_kind="claude") == []
    assert m.serialize(both, provider_kind="claude", route=" Background ") == []
    assert m.serialize(both, provider_kind="openai") == []
    claude = m.serialize(both, provider_kind="  CLAUDE ", route=None)
    assert [b["type"] for b in claude] == ["document", "image"]
    assert claude[0]["source"] == {"type": "base64", "media_type": "application/pdf",
                                   "data": base64.b64encode(raw("doc.pdf")).decode()}
    assert base64.b64decode(claude[1]["source"]["data"]) == raw("shot.png")
    dw = m.serialize(both, provider_kind="jprime", route="standard")
    assert dw == [{"type": "image_url", "image_url": {
        "url": "data:image/png;base64," + base64.b64encode(raw("shot.png")).decode()}}]


def test_withheld_attachments_are_dropped_one_by_one(files, tmp_path):
    big = m.Attachment.from_file(files["big.png"], kind="user_provided")
    gone = m.Attachment.from_file(files["pic.webp"], kind="user_provided")
    os.unlink(files["pic.webp"])
    changed = m.Attachment.from_file(files["Frame.JPG"], kind="user_provided")
    Path(files["Frame.JPG"]).write_bytes(signed("image/jpeg", b"\xe1 jpeg"))
    jpeg = tmp_path / "real.jpg"
    jpeg.write_bytes(signed("image/jpeg", b"pixels"))
    forged = m.Attachment(kind="user_provided", image_path=str(jpeg), mime_type="image/png",
                          hash8=hashlib.sha256(jpeg.read_bytes()).hexdigest()[:8], ts=0.0)
    ok = m.Attachment.from_file(files["shot.png"], kind="user_provided")
    out = m.serialize((big, gone, changed, forged, ok), provider_kind="doubleword",
                      policy=small_policy(max_file_bytes=50))
    assert len(out) == 1 and out[0]["image_url"]["url"].startswith("data:image/png;base64,")


def test_request_media_bound(files):
    png = m.Attachment.from_file(files["shot.png"], kind="user_provided")
    pdf = m.Attachment.from_file(files["doc.pdf"], kind="user_provided")
    room = b64len(len(raw("shot.png")))
    pol = small_policy(request_media_bytes={"claude": room + b64len(len(raw("doc.pdf"))) - 1})
    out = m.serialize((png, pdf, png), provider_kind="claude", policy=pol)
    assert [b["type"] for b in out] == ["image"]                            # the pdf would go past
    pol = small_policy(request_media_bytes={"claude": 2 * room})
    assert len(m.serialize((png, pdf, png), provider_kind="claude", policy=pol)) == 2
    assert m.serialize((png,), provider_kind="doubleword", policy=pol) == []   # no rule: nothing leaves


def test_user_content_order_differs_by_provider():
    blk = [{"type": "image", "source": {}}]
    assert m.claude_user_content(blk, "fix it") == [blk[0], {"type": "text", "text": "fix it"}]
    assert m.dw_user_content(blk, "fix it") == [{"type": "text", "text": "fix it"}, blk[0]]
    assert m.claude_user_content([], "p") == "p" and m.dw_user_content([], "p") == "p"


def test_jprime_drops_what_it_does_not_understand():
    url = {"url": "data:image/png;base64,AAAA"}
    content = [{"type": "text", "text": ""}, {"type": "image", "source": {"data": "AAAA"}},
               {"type": "text", "text": "what is wrong?"}, {"type": "image_url", "image_url": url},
               {"type": "document", "source": {}}]
    assert m.jprime_convert(content) == [{"type": "text", "text": "what is wrong?"},
                                         {"type": "image_url", "image_url": {"url": url["url"]}}]
    assert m.jprime_convert("plain") == "plain"


def _model_count(atts, kind, cap, request):
    """How many blocks the serializer sends once the gates are open: in order, a type the provider
    takes, within the file cap, and within what is left of the request's media bound."""
    spent = sent = 0
    for a in atts:
        size = os.path.getsize(a.image_path)
        if (kind != "claude" and a.mime_type == "application/pdf") or size > cap:
            continue
        if spent + b64len(size) <= request:
            spent, sent = spent + b64len(size), sent + 1
    return sent


def test_block_count_matches_a_simple_model(tmp_path):
    rng = random.Random(155)
    pool = []
    for i in range(12):
        mime = rng.choice(ALL_TYPES)
        p = tmp_path / f"f{i}{EXT_OF[mime]}"
        p.write_bytes(signed(mime, bytes(rng.randrange(256) for _ in range(rng.randrange(0, 60)))))
        pool.append(m.Attachment.from_file(str(p), kind="user_provided"))
    for _ in range(300):
        atts = tuple(rng.sample(pool, rng.randrange(0, 6)))
        kind = rng.choice(["claude", "doubleword", "jprime", "gemini"])
        purpose = rng.choice(["generate", "visual_verify", "classify", "other"])
        route = rng.choice(["", "immediate", "standard", "background", "speculative"])
        env = rng.choice([{}, {m.GENERATE_ENV: "false"}])
        cap, request = rng.choice([m.MAX_FILE_BYTES, 40]), rng.choice([30000000, 100])
        pol = small_policy(max_file_bytes=cap, request_media_bytes=dict.fromkeys(m.PROVIDER_KINDS, request))
        open_ = (purpose in m.PURPOSES_ALLOWED and not (purpose == "generate" and env)
                 and route not in ("background", "speculative") and kind != "gemini")
        want = _model_count(atts, kind, cap, request) if open_ else 0
        assert len(m.serialize(atts, provider_kind=kind, purpose=purpose, route=route, env=env,
                               policy=pol)) == want


# ----------------------------------------------------------------------------- oracle

def _outcome(fn):
    """What a from_file call did: the record, or the exception's type -- and, for the authority's
    refusals (whose words the operation's record carries), what it said."""
    try:
        a = fn()
        return ("admitted", a.mime_type, a.hash8, a.image_path, repr(a))
    except (ValueError, OSError) as e:
        said = str(e) if type(e).__name__.startswith("Attachment") else ""
        return (type(e).__name__, said)


def _real_modules():
    oc = pytest.importorskip("backend.core.ouroboros.governance.op_context")
    aa = pytest.importorskip("backend.core.ouroboros.governance.attachment_admission")
    te = pytest.importorskip("backend.core.ouroboros.governance.tool_executor")
    return oc, aa, te


@pytest.mark.oracle
def test_attachment_agrees_with_op_context(files, tmp_path):
    oc, aa, te = _real_modules()
    assert m.VALID_KINDS == oc._VALID_ATTACHMENT_KINDS and m.VALID_MIMES == oc._VALID_ATTACHMENT_MIMES
    assert m.EXT_TO_MIME == oc._ATTACHMENT_EXT_TO_MIME
    assert (m.MAX_IMAGE_BYTES, m.MAX_PATH_LEN, m.MAX_APP_ID_LEN, m.MAX_PER_CTX) == (
        oc._ATTACHMENT_MAX_IMAGE_BYTES_DEFAULT, oc._ATTACHMENT_MAX_PATH_LEN,
        oc._ATTACHMENT_MAX_APP_ID_LEN, oc._ATTACHMENT_MAX_PER_CTX)
    assert set(m.PROTECTED_SUBSTRINGS) <= set(te._PROTECTED_PATH_SUBSTRINGS)   # the stand-in is a subset
    _post_init_agrees(oc)
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "key.png").write_bytes(signed("image/png"))
    (tmp_path / "bug.png").symlink_to(tmp_path / ".ssh" / "key.png")
    names = [*files.values(), str(tmp_path / "bug.png"), str(tmp_path / ".ssh" / "key.png"),
             "relative/shot.png", "", files["shot.png"] + ".missing.png", str(tmp_path)]
    for path in names:
        for kind in ("user_provided", "screenshot"):
            mine = _outcome(lambda: m.Attachment.from_file(path, kind=kind, ts=1.0,
                                                           is_protected=te._is_protected_path))
            real = _outcome(lambda: oc.Attachment.from_file(path, kind=kind, ts=1.0))
            assert mine == real, (path, kind)


def _post_init_agrees(oc):
    """Random field sets: the record, or the exception's type, is the same on both sides."""
    rng = random.Random(1551)
    choices = {
        "kind": ["pre_apply", "user_provided", "post_apply", "frame", ""],
        "image_path": ["/tmp/a.png", "a.png", "", "/" + "q" * 511, "/" + "q" * 512],
        "mime_type": ["image/png", "application/pdf", "image/gif"],
        "hash8": ["0a1b2c3d", "0A1B2C3D", "0a1b2c3", None],
        "ts": [0, 2.5, -1, True],
        "app_id": [None, "", "com.x", "z" * 257],
    }
    for _ in range(400):
        f = {k: rng.choice(v) for k, v in choices.items()}
        def outcome(cls):
            try:
                return repr(cls(**f))
            except (ValueError, TypeError) as e:
                return type(e).__name__
        assert outcome(m.Attachment) == outcome(oc.Attachment), f


def _paired_policies(aa, real):
    """A small policy (low caps, so the bounds are hit) for both sides, built from the solution's."""
    request = {"claude": 120, "doubleword": 90, "jprime": 200}
    mine = small_policy(max_file_bytes=48, request_media_bytes=request)
    theirs = aa.Policy(max_file_bytes=48, max_operation_bytes=real.max_operation_bytes,
                       request_media_bytes=request, provider_types=dict(m.POLICY.provider_types),
                       signatures=dict(m.POLICY.signatures), said_ops_max=real.said_ops_max)
    return mine, theirs


def _random_file(rng):
    """(extension, bytes): mostly files both sides admit, some each side must refuse."""
    mime = rng.choice(ALL_TYPES)
    tail = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 30)))
    mode = rng.choice(["good", "good", "good", "unnamed", "renamed", "unknown", "big"])
    if mode == "unnamed":
        return rng.choice([".bin", ""]), signed(mime, tail)
    if mode == "renamed":
        return EXT_OF[rng.choice([t for t in ALL_TYPES if t != mime])], signed(mime, tail)
    if mode == "unknown":
        return EXT_OF[mime], b"\x00" + tail
    if mode == "big":
        return EXT_OF[mime], signed(mime, tail + b"#" * 48)
    return rng.choice([EXT_OF[mime], EXT_OF[mime].upper(), ".jpeg" if mime == "image/jpeg" else ""]), \
        signed(mime, tail)


def _random_files(tmp_path, rng):
    """Twenty files; every fourth lies in ``own/``, which stands for JARVIS's own folders."""
    paths = []
    (tmp_path / "own").mkdir()
    for i in range(20):
        ext, data = _random_file(rng)
        p = (tmp_path / "own" if i % 4 == 3 else tmp_path) / f"g{i}{ext}"
        p.write_bytes(data)
        paths.append(str(p))
    return paths


def _admit_both(oc, te, paths, mine_pol, kind_of=lambda i: "user_provided"):
    real_atts, mine_atts = [], []
    for i, p in enumerate(paths):
        kind = kind_of(i)
        want = _outcome(lambda: oc.Attachment.from_file(p, kind=kind, ts=0.0))
        got = _outcome(lambda: m.Attachment.from_file(p, kind=kind, ts=0.0, policy=mine_pol,
                                                      is_protected=te._is_protected_path))
        assert got == want, p
        if want[0] == "admitted":
            real_atts.append(oc.Attachment.from_file(p, kind=kind, ts=0.0))
            mine_atts.append(m.Attachment.from_file(p, kind=kind, ts=0.0, policy=mine_pol))
    return real_atts, mine_atts


def _spoil(tmp_path, oc, real_atts, mine_atts):
    """Add records the send-time checks must catch: a forged type, a changed file, a removed one."""
    jpeg = tmp_path / "forged.jpg"
    jpeg.write_bytes(signed("image/jpeg", b"pixels"))
    fields = dict(kind="user_provided", image_path=os.path.realpath(jpeg), mime_type="image/png",
                  hash8=hashlib.sha256(jpeg.read_bytes()).hexdigest()[:8], ts=0.0)
    real_atts.append(oc.Attachment(**fields))
    mine_atts.append(m.Attachment(**fields))
    Path(real_atts[0].image_path).write_bytes(signed("image/png", b"changed after admission"))
    os.unlink(real_atts[1].image_path)


def _pinned_to_the_policy(aa, pr):
    """Every value the serializer compares is the real one: gates, caps, types, bounds, signatures."""
    assert m.PURPOSES_ALLOWED == pr._ATTACHMENT_PURPOSES_ALLOWED
    assert m.STRIPPED_ROUTES == pr._ATTACHMENT_STRIPPED_ROUTES and m.PROVIDER_KINDS == pr._ATTACHMENT_PROVIDER_KINDS
    real = aa.policy()
    assert m.POLICY.max_file_bytes == real.max_file_bytes
    assert dict(m.POLICY.request_media_bytes) == dict(real.request_media_bytes)
    assert dict(m.POLICY.provider_types) == dict(real.provider_types)
    assert dict(m.POLICY.signatures) == dict(real.signatures)
    for k in m.PROVIDER_KINDS:
        mine, theirs = m.send_rules(k), aa.send_rules(k)
        assert (mine.types, mine.request_bytes, mine.max_file_bytes) == (
            theirs.types, theirs.request_bytes, theirs.max_file_bytes)
    return real


def _screen_refusal(data):
    """A stand-in screen gate: some captures are refused, by a fact of their bytes."""
    return "window_unproven" if hashlib.sha256(data).digest()[0] % 2 else ""


def _paired_approval(tmp_path, monkeypatch, pr):
    """The real approval step with one own folder and the stand-in gate; and the solution's, the same."""
    image_egress = pytest.importorskip("backend.core.image_egress")
    frame_gate = pytest.importorskip("backend.core.frame_gate")
    assert m.SCREEN_KINDS == pr._SCREEN_KINDS
    own = Path(os.path.realpath(tmp_path / "own"))
    monkeypatch.setattr(image_egress, "_roots", lambda own_roots: [own])   # pytest's folder is a temp folder

    def gate(caller, facts):
        why = _screen_refusal(facts.images[0])
        return SimpleNamespace(allowed=not why, reason=SimpleNamespace(value=why))
    monkeypatch.setattr(frame_gate, "evaluate_frame_egress", gate)
    return lambda att, data: m.approve_picture(
        att, data, is_own_file=lambda p: own in Path(os.path.realpath(p)).parents, screen_refusal=_screen_refusal)


def test_a_picture_needs_an_approval(files):
    """The operator's file goes unless JARVIS owns it; O+V's own capture goes only past the screen gate."""
    said = []

    def approve(att, data, own=False, why=""):
        said.append(data)
        m.approve_picture(att, data, is_own_file=lambda p: own, screen_refusal=lambda d: why)
    png = m.Attachment.from_file(files["shot.png"], kind="user_provided")
    pdf = m.Attachment.from_file(files["doc.pdf"], kind="user_provided")
    shot = m.Attachment.from_file(files["shot.png"], kind="post_apply")
    send = lambda atts, **kw: len(m.serialize(atts, provider_kind="claude",
                                              approve=lambda a, d: approve(a, d, **kw)))
    assert send((png, pdf, shot)) == 3
    assert said[0] == raw("shot.png")                     # asked about the bytes that were read
    assert send((png, pdf, shot), own=True) == 2          # a capture is not judged by its folder
    assert send((png, pdf, shot), why="denied") == 2      # nor the operator's file by the screen gate
    assert send((pdf,), own=True, why="denied") == 1      # a document is not a picture
    pol = small_policy(request_media_bytes={"claude": b64len(len(raw("shot.png")))})
    out = m.serialize((shot, png), provider_kind="claude", policy=pol,
                      approve=lambda a, d: approve(a, d, why="denied"))
    assert len(out) == 1                                  # a refused picture spends none of the bound


@pytest.mark.oracle
def test_serializer_agrees_with_providers(tmp_path, monkeypatch):
    oc, aa, te = _real_modules()
    pr = pytest.importorskip("backend.core.ouroboros.governance.providers")
    real = _pinned_to_the_policy(aa, pr)
    mine_pol, real_pol = _paired_policies(aa, real)
    monkeypatch.setattr(aa, "policy", lambda: real_pol)
    rng = random.Random(1552)
    real_atts, mine_atts = _admit_both(oc, te, _random_files(tmp_path, rng), mine_pol,
                                       kind_of=lambda i: ("user_provided", "post_apply", "pre_apply")[i % 3])
    approve = _paired_approval(tmp_path, monkeypatch, pr)
    sent = 0
    assert len(real_atts) >= 4, "too few admitted files to compare the serializer"
    _spoil(tmp_path, oc, real_atts, mine_atts)
    for _ in range(300):
        picks = rng.sample(range(len(real_atts)), rng.randrange(0, 5))
        kind = rng.choice(["claude", " Claude", "doubleword", "JPRIME", "gemini", ""])
        purpose = rng.choice(["generate", "visual_verify", "classify", "x"])
        route = rng.choice(["", None, "IMMEDIATE", "background", " speculative ", "complex"])
        raw_env = rng.choice([None, "false", "On", " no "])
        if raw_env is None:
            monkeypatch.delenv(m.GENERATE_ENV, raising=False)
        else:
            monkeypatch.setenv(m.GENERATE_ENV, raw_env)
        ctx = SimpleNamespace(attachments=tuple(real_atts[i] for i in picks), provider_route=route, op_id="ex155")
        want = pr._serialize_attachments(ctx, provider_kind=kind, purpose=purpose)
        got = m.serialize(tuple(mine_atts[i] for i in picks), provider_kind=kind, purpose=purpose, route=route,
                          env={} if raw_env is None else {m.GENERATE_ENV: raw_env}, policy=mine_pol, approve=approve)
        assert got == want, (kind, purpose, route, raw_env, picks)
        sent += len(want)
    assert sent > 20, "almost nothing was sent: the comparison would pass on two empty lists"


def _load_vision_server():
    prime = os.environ.get("OV_EX_PRIME_REPO")
    candidates = [Path(prime)] if prime else []
    candidates += [Path(p) for p in sys.path if p.endswith("jarvis-prime")]
    for c in candidates:
        f = c / "vision_server.py"
        if f.is_file():
            pytest.importorskip("fastapi")
            spec = importlib.util.spec_from_file_location("ovex_jprime_vision_server", f)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    pytest.skip("jarvis-prime/vision_server.py not found")


@pytest.mark.oracle
def test_jprime_conversion_agrees_with_the_vision_server(tmp_path):
    vsrv = _load_vision_server()
    png = tmp_path / "s.png"
    png.write_bytes(signed("image/png", b"data"))
    att = m.Attachment.from_file(str(png), kind="user_provided")
    dw_blocks = m.serialize((att,), provider_kind="jprime")
    claude_blocks = m.serialize((att,), provider_kind="claude")
    for content in (m.dw_user_content(dw_blocks, "what broke?"),
                    m.claude_user_content(claude_blocks, "what broke?"),
                    [{"type": "text", "text": ""}, *dw_blocks], "plain prompt"):
        msg = vsrv.VisionMessage(role="user", content=content)
        real = vsrv._convert_messages([msg])[0]["content"]
        assert m.jprime_convert(content) == real

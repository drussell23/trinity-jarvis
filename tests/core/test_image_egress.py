"""Every picture that leaves for a model leaves through one check (gaps G2, G3, G7).

The screen gate's allowed verdict, or O+V reading a file the operator
attached, issues an approval for a picture's exact bytes
(``image_egress``). Every exit -- the paid seam, the Mind's vision client,
the J-Prime client -- refuses any picture without a current approval for
this caller, records each send before it leaves and settles it after, and
counts it on the "sending" badge.

No screen, network or model is touched: pictures are made here, the
ledger is a test file, and each exit's transport is a stand-in.
"""
from __future__ import annotations

import asyncio
import base64
import io
import sqlite3
import types
from pathlib import Path

import pytest

from backend.core import frame_gate as fg
from backend.core import image_egress as ie
from backend.core import leases
from backend.core import policy_file
from backend.core import sight_indicator
from backend.core import spend_ledger as sl
from backend.core import voice_brain_lane as lane
from tests.support.painted_stand_in import recorded

OUTSIDE = "/Users/someone/Pictures/holiday-secret-name.png"     # not under any of JARVIS's own folders


def png(seed: int = 0, size=(4, 3)) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", size, (seed % 256, 7, 9)).save(out, format="PNG")
    return recorded(out.getvalue())                          # painted first: the gate asks


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def claude_block(data: bytes) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64(data)}}


def openai_part(data: bytes) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64(data)}}


def asked(*parts) -> list:
    return [{"role": "user", "content": [*parts, {"type": "text", "text": "my bank pin is 4815"}]}]


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    from backend.core import tainted_fields
    ie.reset_for_tests()
    leases.SIGHT.reset_for_tests()
    tainted_fields.reset_for_tests()
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    yield path
    run(sl.close_ledger())
    ie.reset_for_tests()
    leases.SIGHT.reset_for_tests()


@pytest.fixture
def badge():
    seen = []
    remove = sight_indicator.get().watch(seen.append)
    yield seen
    remove()


def rows():
    return run(sl.image_sends(50))


def refused(images, *, caller, destination=ie.CLOUD):
    with pytest.raises(ie.ImageRefused) as caught:
        ie.verify(images, caller=caller, destination=destination)
    return caught.value.reason


# ------------------------------------------------------------------ the walk
def test_every_place_a_picture_can_ride_is_found_and_words_that_only_name_the_scheme_are_not():
    a, b, c, d, e = (png(i) for i in range(5))
    payload = {
        "system": 'url = "data:image/jpeg;base64," + _b64(p)   # code that names the scheme',
        "messages": [
            {"role": "user", "content": [claude_block(a), openai_part(b),
                                         {"type": "input_image", "image_url": "data:image/png;base64," + b64(c)}]},
            {"role": "user", "content": [{"type": "tool_result", "content": [claude_block(d)]}]},
            {"role": "user", "content": f"look: data:image/png;base64,{b64(e)} please"},
            {"role": "user", "content": [{"type": "image", "source": {"type": "url", "url": "https://x/y.png"}}]},
        ],
        "images": [b64(a), "not a picture"],
    }
    found = ie.pictures(payload)
    assert found[:4] == [b64(a), "data:image/png;base64," + b64(b), "data:image/png;base64," + b64(c), b64(d)]
    assert found[4] == "data:image/png;base64," + b64(e)
    assert found[5] is None                                   # a URL: its bytes cannot be checked
    assert found[6:] == [b64(a)]                              # Ollama's list: only what opens as a picture
    assert ie.pictures([{"role": "user", "content": "no pictures here"}]) == []


# ------------------------------------------------------------------ G2: approvals
def test_a_screen_picture_leaves_only_as_the_gate_cleared_its_exact_bytes():
    picture = png(1)
    payload = asked(claude_block(picture))
    assert refused(ie.pictures(payload), caller="computer_use") is ie.Refusal.NO_APPROVAL
    assert fg.require_payload_egress("computer_use", payload) is payload        # handed over as cleared
    who, approvals = ie.verify(ie.pictures(payload), caller="computer_use", destination=ie.CLOUD)
    assert who.provenance == ie.SCREEN and approvals[0].gate_profile == "sent"
    tampered = bytearray(picture)
    tampered[-5] ^= 1                                          # one byte changed after it was cleared
    assert refused([b64(bytes(tampered))], caller="computer_use") is ie.Refusal.NO_APPROVAL


def test_a_refused_verdict_issues_nothing(monkeypatch):
    from backend.core import secret_vault
    monkeypatch.setattr(secret_vault, "frames_leave_unmasked", lambda images: "a secret field is on screen")
    payload = asked(claude_block(png(2)))
    with pytest.raises(fg.PicturesWithheld):
        fg.require_payload_egress("computer_use", payload)
    assert refused(ie.pictures(payload), caller="computer_use") is ie.Refusal.NO_APPROVAL


def test_an_approval_expires(monkeypatch):
    clock = [10**12]
    monkeypatch.setattr(ie, "time", types.SimpleNamespace(monotonic_ns=lambda: clock[0], time=lambda: 1.0))
    payload = asked(claude_block(png(3)))
    assert fg.evaluate_payload_egress("computer_use", payload).allowed
    ttl = ie.policy().approval_ttl_ns
    clock[0] += ttl
    ie.verify(ie.pictures(payload), caller="computer_use", destination=ie.CLOUD)       # at its last moment
    clock[0] += 1
    assert refused(ie.pictures(payload), caller="computer_use") is ie.Refusal.EXPIRED


def test_stop_looking_ends_every_screen_approval_and_none_is_issued_while_stopped():
    payload = asked(claude_block(png(4)))
    assert fg.evaluate_payload_egress("computer_use", payload).allowed
    leases.SIGHT.latch("the operator's hotkey")
    assert refused(ie.pictures(payload), caller="computer_use") is ie.Refusal.SIGHT_PAUSED
    assert ie.seal_screen("computer_use", "tainted_fields", ("tainted_fields",), [png(5)]) == ()
    leases.SIGHT.resume()
    assert refused(ie.pictures(payload), caller="computer_use") is ie.Refusal.STALE_EPOCH   # cleared before the stop
    assert fg.evaluate_payload_egress("computer_use", payload).allowed                      # asked again: it may go
    ie.verify(ie.pictures(payload), caller="computer_use", destination=ie.CLOUD)


def test_one_callers_approval_is_never_anothers():
    payload = asked(claude_block(png(6)))
    assert fg.evaluate_payload_egress("computer_use", payload).allowed
    assert refused(ie.pictures(payload), caller="sight_bench") is ie.Refusal.CALLER


def test_a_crop_cleared_by_fewer_checks_than_its_callers_profile_now_runs_is_refused(monkeypatch):
    real = policy_file.section
    shipped = dict(real("vision_egress"))
    looser = {**shipped, "mask_gate": {**shipped["mask_gate"],
                                       "callers": {**shipped["mask_gate"]["callers"], "sight_understand": "tainted_fields"}}}
    monkeypatch.setattr(policy_file, "section", lambda name: looser if name == "vision_egress" else real(name))
    payload = asked(claude_block(png(7)))
    assert fg.evaluate_payload_egress("sight_understand", payload).allowed       # cleared under a looser profile
    monkeypatch.setattr(policy_file, "section", real)                            # the shipped strict profile again
    assert refused(ie.pictures(payload), caller="sight_understand") is ie.Refusal.PROFILE


def test_who_may_send_where_is_the_policys():
    payload = asked(claude_block(png(8)))
    assert refused(ie.pictures(payload), caller="nobody_named") is ie.Refusal.UNREGISTERED
    assert refused(ie.pictures(payload), caller="sight_understand",                    # crops for a cloud model:
                   destination=ie.LOCAL) is ie.Refusal.DESTINATION                     # never sent elsewhere
    assert refused([None], caller="computer_use") is ie.Refusal.UNVERIFIABLE


def test_an_unreadable_policy_lets_no_picture_leave_and_issues_none(monkeypatch):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: {} if name == "image_egress" else real(name))
    payload = asked(claude_block(png(9)))
    assert ie.seal_screen("computer_use", "tainted_fields", ("tainted_fields",), ie.pictures(payload)) == ()
    assert refused(ie.pictures(payload), caller="computer_use") is ie.Refusal.POLICY
    assert ie.caller_for_job("computer_use") is None


def test_a_caller_is_found_by_its_paid_calls_job():
    assert ie.caller_for_job("hands_vision") == "computer_use"
    assert ie.caller_for_job("sight_bench:haiku") == "sight_bench"
    assert ie.caller_for_job("ouroboros:generate") == "ov_attachments"
    assert ie.caller_for_job("voice_fast:turn") is None


# ------------------------------------------------------------------ operator files
def test_only_the_operators_own_file_is_approved_and_only_for_an_operator_caller(tmp_path):
    data = png(10)
    with pytest.raises(ie.ImageRefused) as own:
        ie.seal_operator("ov_attachments", tmp_path / "shot.png", data)          # under the temp folder
    assert own.value.reason is ie.Refusal.OWN_FILE
    with pytest.raises(ie.ImageRefused) as screen:
        ie.seal_operator("mind", OUTSIDE, data)
    assert screen.value.reason is ie.Refusal.PROVENANCE
    assert ie.seal_screen("ov_attachments", "strict", tuple(fg.CHECKS), [data]) == ()   # no screen approval for it
    approval = ie.seal_operator("ov_attachments", OUTSIDE, data)
    assert approval.crop.screen_rect is None and approval.crop.width_px == 4
    ie.verify([b64(data)], caller="ov_attachments", destination=ie.LOCAL)
    assert refused([b64(data)], caller="mind", destination=ie.LOCAL) is ie.Refusal.CALLER


def test_o_and_vs_attachment_boundary_issues_the_approval_or_withholds(monkeypatch):
    from backend.core.ouroboros.governance import providers
    data = png(11)
    mine = types.SimpleNamespace(kind="user_provided", image_path=OUTSIDE, mime_type="image/png")
    providers._operator_approval(mine, data)
    ie.verify([b64(data)], caller=providers.ATTACHMENT_CALLER, destination=ie.CLOUD)
    with pytest.raises(ValueError, match="neither the operator's file nor a screen capture"):
        providers._operator_approval(types.SimpleNamespace(kind="a_kind_nobody_named", image_path=OUTSIDE,
                                                           mime_type="image/png"), png(12))
    providers._operator_approval(types.SimpleNamespace(kind="post_apply", image_path=OUTSIDE,
                                                       mime_type="application/pdf"), b"%PDF")   # not a picture


# ------------------------------------------------------------------ G3 + G7: the send
def send(caller="computer_use", destination=ie.CLOUD, hold=""):
    return ie.Send(caller, destination, "claude", "claude-haiku-5-5", hold)


def test_words_alone_pass_untouched(badge):
    async def go():
        async with ie.sending(asked(), send()) as attempt:
            return attempt
    assert run(go()) is None
    assert rows() == [] and not any(s.sending for s in badge)


def test_a_send_is_written_before_it_leaves_counted_while_it_does_and_settled_after(badge):
    payload = asked(claude_block(png(13)))
    assert fg.evaluate_payload_egress("computer_use", payload).allowed
    during = {}

    async def go():
        async with ie.sending(payload, send()) as attempt:
            during["rows"] = await sl.image_sends(5)
            during["badge"] = sight_indicator.get().snapshot()
            return attempt
    attempt = run(go())
    assert [(r["id"], r["outcome"]) for r in during["rows"]] == [(attempt, "dispatched")]
    assert during["badge"].sending and during["badge"].active_sends == (
        ("computer_use", ie.CLOUD, ie.SCREEN, 1),)
    [row] = rows()
    assert row["outcome"] == "completed" and row["settled_at"] is not None and row["cost_micros"] == 0
    assert row["caller"] == "computer_use" and row["gate_profile"] == "sent" and row["crop_count"] == 1
    assert row["crops"][0]["width_px"] == 4 and row["crops"][0]["byte_len"] == len(png(13))
    assert row["filter_epoch"] == leases.SIGHT.epoch and row["bytes_sent"] == len(png(13))


@pytest.mark.parametrize("ending, outcome", [(asyncio.CancelledError, "cancelled"), (RuntimeError, "failed")])
def test_a_send_cut_short_is_settled_as_it_ended(ending, outcome):
    payload = asked(claude_block(png(14)))
    assert fg.evaluate_payload_egress("computer_use", payload).allowed

    async def go():
        async with ie.sending(payload, send()):
            raise ending("cut")
    with pytest.raises(ending):
        run(go())
    assert [r["outcome"] for r in rows()] == [outcome]


def test_a_refusal_is_written_as_refused_and_never_lights_the_badge(badge):
    payload = asked(claude_block(png(15)))

    async def go():
        async with ie.sending(payload, send()):
            pytest.fail("a refused picture must not be sent")
    with pytest.raises(ie.ImageRefused):
        run(go())
    [row] = rows()
    assert (row["outcome"], row["refusal_reason"], row["bytes_sent"]) == ("refused", "no_approval", 0)
    assert not any(s.sending for s in badge)


def test_a_send_whose_record_cannot_be_written_does_not_leave(monkeypatch, badge):
    payload = asked(claude_block(png(16)))
    assert fg.evaluate_payload_egress("computer_use", payload).allowed

    async def broken(row):
        if row["outcome"] == "dispatched":
            raise OSError("disk full")
    monkeypatch.setattr(sl, "image_write", broken)

    async def go():
        async with ie.sending(payload, send()):
            pytest.fail("an unrecorded picture must not be sent")
    with pytest.raises(ie.ImageRefused) as caught:
        run(go())
    assert caught.value.reason is ie.Refusal.AUDIT and not any(s.sending for s in badge)


def test_the_record_holds_structure_only(fresh):
    data = png(17)
    ie.seal_operator("ov_attachments", OUTSIDE, data)
    payload = asked(openai_part(data))

    async def go():
        async with ie.sending(payload, send("ov_attachments", ie.LOCAL)):
            pass
        async with ie.sending(asked(claude_block(png(18))), send()):
            pass
    with pytest.raises(ie.ImageRefused):
        run(go())
    run(sl.close_ledger())
    written = b"".join(p.read_bytes() for p in fresh.parent.glob("ledger.db*"))
    for secret in (b64(data), b64(png(18)), "holiday-secret-name", "Pictures", "4815", "data:image"):
        assert secret.encode() not in written, secret
    assert [r["outcome"] for r in rows()] == ["refused", "completed"]


def test_a_sends_cost_is_its_holds_never_a_second_figure(fresh):
    async def go():
        hold = await sl.reserve("claude", "claude-haiku-5-5", job="computer_use", usd=0.01)
        payload = asked(claude_block(png(19)))
        assert fg.evaluate_payload_egress("computer_use", payload).allowed
        async with ie.sending(payload, send(hold=hold.id)):
            pass
        unsettled = (await sl.image_sends(1))[0]["cost_micros"]
        await sl.settle(hold, 0.0025)
        return unsettled, (await sl.image_sends(1))[0]["cost_micros"]
    assert run(go()) == (None, 2500)


# ------------------------------------------------------------------ the exits
def test_the_paid_seam_refuses_an_unapproved_picture_before_anything_is_sent(fresh):
    async def go(payload):
        async with lane.paid_call("claude", "claude-haiku-5-5", job="hands_vision", payload=payload,
                                  max_output_tokens=10, decision=lane.LaneDecision(True, "test")) as call:
            return call
    with pytest.raises(lane.BrainFault) as caught:
        run(go(asked(claude_block(png(20)))))
    assert caught.value.kind == "image_refused" and "no_approval" in caught.value.detail
    db = sqlite3.connect(str(fresh))
    assert db.execute("SELECT state FROM holds").fetchall() == [("released",)]            # nothing was spent
    db.close()
    payload = asked(claude_block(png(21)))
    assert fg.evaluate_payload_egress("computer_use", payload).allowed
    assert run(go(payload)).job == "hands_vision"
    assert [r["outcome"] for r in rows()] == ["completed", "refused"]


def test_the_minds_client_sends_no_picture_its_gate_did_not_clear(monkeypatch):
    import aiohttp

    from backend.vision.local_vision_client import LocalVisionClient
    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: pytest.fail("a refused picture reached the wire"))
    payload = {"model": "m", "messages": [{"role": "user", "content": [openai_part(png(22))]}]}
    with pytest.raises(ie.ImageRefused) as caught:
        run(LocalVisionClient(base_url="http://127.0.0.1:9", model="m")._post(payload, {}))
    assert caught.value.reason is ie.Refusal.NO_APPROVAL
    assert [(r["caller"], r["destination"], r["outcome"]) for r in rows()] == [("mind", ie.LOCAL, "refused")]


def test_the_j_prime_client_checks_each_post_as_its_named_caller():
    from backend.core.prime_client import PrimeClient
    posted = []

    async def _posted(session, url, payload, headers):
        posted.append(payload)
        return {}, {}
    me = types.SimpleNamespace(_posted=_posted)
    data = png(23)
    payload = {"model": "m", "messages": [{"role": "user", "content": [openai_part(data)]}]}
    with pytest.raises(ie.ImageRefused) as caught:
        run(PrimeClient._post_inference(me, None, "u", payload, {}, ""))          # no caller named
    assert caught.value.reason is ie.Refusal.UNREGISTERED and posted == []
    ie.seal_operator("ov_attachments", OUTSIDE, data)
    run(PrimeClient._post_inference(me, None, "u", payload, {}, "ov_attachments"))
    assert posted == [payload]
    assert [r["outcome"] for r in rows()] == ["completed", "refused"]


# ------------------------------------------------------------------ the edges
def shipped_with(monkeypatch, **changes):
    real = policy_file.section
    changed = {**real("image_egress"), **changes}
    monkeypatch.setattr(policy_file, "section", lambda name: changed if name == "image_egress" else real(name))
    return changed


@pytest.mark.parametrize("changes", [
    {"approval_ttl_ms": 0}, {"approval_ttl_ms": True}, {"approval_ttl_ms": float("inf")}, {"max_live_approvals": -1},
    {"callers": {"a": {"provenance": "screen_capture", "destinations": ["cloud_paid"], "jobs": ["x"]},
                 "b": {"provenance": "screen_capture", "destinations": ["cloud_paid"], "jobs": ["x"]}}},
    {"callers": {"a": {"provenance": "the moon", "destinations": ["cloud_paid"]}}},
    {"callers": {"a": {"provenance": "screen_capture", "destinations": ["somewhere_else"]}}},
    {"callers": {"a": {"provenance": "screen_capture", "destinations": []}}},
    {"callers": {}}, {"own_roots": "/tmp"},
])
def test_a_malformed_policy_is_unreadable_and_no_picture_leaves(monkeypatch, changes):
    shipped_with(monkeypatch, **changes)
    with pytest.raises(ie.PolicyUnreadable):
        ie.policy()
    assert refused([b64(png(30))], caller="computer_use") is ie.Refusal.POLICY


def test_the_oldest_approval_leaves_first_past_the_limit(monkeypatch):
    shipped_with(monkeypatch, max_live_approvals=2)
    first, second, third = (asked(claude_block(png(40 + i))) for i in range(3))
    for payload in (first, second, third):
        assert fg.evaluate_payload_egress("computer_use", payload).allowed
    assert refused(ie.pictures(first), caller="computer_use") is ie.Refusal.NO_APPROVAL
    ie.verify(ie.pictures(second) + ie.pictures(third), caller="computer_use", destination=ie.CLOUD)


def test_an_expired_approval_is_dropped_when_others_are_issued(monkeypatch):
    clock = [10**12]
    monkeypatch.setattr(ie, "time", types.SimpleNamespace(monotonic_ns=lambda: clock[0], time=lambda: 1.0))
    old = asked(claude_block(png(43)))
    assert fg.evaluate_payload_egress("computer_use", old).allowed
    clock[0] += ie.policy().approval_ttl_ns + 1
    assert fg.evaluate_payload_egress("computer_use", asked(claude_block(png(44)))).allowed
    assert ie._REGISTRY.held(ie._digest(png(43))) == ()


def test_only_exact_base64_opens_and_a_data_uri_must_say_base64():
    data = png(45)
    assert ie._decoded(b64(data)) == data and ie._decoded("data:image/png;base64," + b64(data)) == data
    assert ie._decoded(b64(data)[:8] + "!!" + b64(data)[8:]) is None             # not base64: nothing to check
    assert ie._decoded("data:image/png," + b64(data)) is None
    assert refused(["data:image/png," + b64(data)], caller="computer_use") is ie.Refusal.UNVERIFIABLE


def test_where_a_crop_was_cut_is_kept_only_when_it_is_a_real_rectangle():
    pics = [png(50 + i) for i in range(6)]
    regions = [(10.4, 20.6, 30, 40), (0, 0, 0, 5), (0, 0, float("nan"), 5), (True, 0, 4, 5), (1, 2, 3), None]
    made = ie.seal_screen("computer_use", "tainted_fields", ("tainted_fields",), pics, regions)
    assert [a.crop.screen_rect for a in made] == [(10, 21, 30, 40), None, None, None, None, None]
    assert all(a.crop.width_px == 4 and a.crop.height_px == 3 for a in made)


def test_an_approval_whose_callers_provenance_changed_since_is_refused(monkeypatch):
    payload = asked(claude_block(png(56)))
    assert fg.evaluate_payload_egress("computer_use", payload).allowed
    callers = dict(policy_file.section("image_egress")["callers"])
    callers["computer_use"] = {**callers["computer_use"], "provenance": "operator_supplied"}
    shipped_with(monkeypatch, callers=callers)
    assert refused(ie.pictures(payload), caller="computer_use") is ie.Refusal.PROVENANCE


def test_a_claude_block_by_address_and_an_image_url_by_address_cannot_be_checked():
    by_address = [{"type": "image", "source": {"type": "url", "url": "https://x/y.png", "data": b64(png(57))}},
                  {"type": "image_url", "image_url": {"url": "https://x/y.png"}}]
    assert ie.pictures(by_address) == [None, None]


def test_the_record_keeps_a_short_digest_and_a_released_holds_cost_is_nothing(fresh):
    async def go():
        hold = await sl.reserve("claude", "claude-haiku-5-5", job="computer_use", usd=0.01)
        payload = asked(claude_block(png(58)))
        assert fg.evaluate_payload_egress("computer_use", payload).allowed
        async with ie.sending(payload, send(hold=hold.id)):
            pass
        await sl.release(hold, "not sent")
        return (await sl.image_sends(1))[0]
    row = run(go())
    assert len(row["crops"][0]["sha256_prefix"]) == 16 and row["cost_micros"] == 0


def test_a_settled_send_is_never_settled_again(fresh):
    payload = asked(claude_block(png(59)))
    assert fg.evaluate_payload_egress("computer_use", payload).allowed

    async def go():
        async with ie.sending(payload, send()) as attempt:
            pass
        return attempt, await sl.image_settle(attempt, "failed")
    attempt, again = run(go())
    assert again is False and rows()[0]["outcome"] == "completed"


def test_a_file_in_any_of_jarvis_s_own_folders_is_never_the_operators(monkeypatch):
    from backend.core import state_dirs
    home = "/Users/someone/jarvis-state"
    dirs = types.SimpleNamespace(root=None, path=lambda role: Path(home) / role)
    monkeypatch.setattr(state_dirs, "get", lambda: dirs)
    for role in state_dirs.ROLES:
        with pytest.raises(ie.ImageRefused) as own:
            ie.seal_operator("ov_attachments", f"{home}/{role}/shot.png", png(60))
        assert own.value.reason is ie.Refusal.OWN_FILE, role
    ie.seal_operator("ov_attachments", "/Users/someone/jarvis-statement.png", png(60))    # a name alike is not inside


def test_o_and_vs_own_screen_captures_are_cleared_by_the_screen_gate_and_leave_as_visual_verify(monkeypatch):
    from backend.core import secret_vault
    from backend.core.ouroboros.governance import providers
    capture = png(61)
    shot = types.SimpleNamespace(kind="post_apply", image_path="/anywhere/post.png", mime_type="image/png")
    providers._operator_approval(shot, capture)
    assert ie.caller_for_job("ouroboros:visual_verify") == providers.CAPTURE_CALLER          # its purpose's caller
    _who, [approval] = ie.verify([b64(capture)], caller="visual_verify", destination=ie.CLOUD)
    assert approval.provenance == ie.SCREEN
    assert refused([b64(capture)], caller="ov_attachments") is ie.Refusal.CALLER             # never as the operator's
    monkeypatch.setattr(secret_vault, "frames_leave_unmasked", lambda images: "a secret field is on screen")
    with pytest.raises(ValueError, match="screen gate withheld"):
        providers._operator_approval(shot, png(62))


def test_this_processs_own_temp_folder_is_jarvis_s_wherever_it_is(monkeypatch):
    import tempfile
    shipped_with(monkeypatch, own_roots=["/nowhere-else"])                 # no system temp folder named
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/Users/someone/run-tmp")
    with pytest.raises(ie.ImageRefused) as own:
        ie.seal_operator("ov_attachments", "/Users/someone/run-tmp/capture.png", png(63))
    assert own.value.reason is ie.Refusal.OWN_FILE


def test_a_data_uri_whose_bytes_are_not_a_picture_is_only_words():
    words = "here is base64 of ABC: data:image/png;base64,QUJD and nothing else"
    assert ie.pictures([{"role": "user", "content": words}]) == []

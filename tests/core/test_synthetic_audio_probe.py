"""D-4.1: audio leaves only as JARVIS's own sealed synthetic probe, and a
model's hearing is learned from ground truth, never from a 200.

The seam (``voice_brain_lane.outbound``) refuses every audio part that is not
an intact ``SyntheticAudioProbe`` -- microphone PCM in ``data`` (an opaque key
the scrub never read), an audio data URI, a forged or subclassed probe, a
probe whose bytes or numbers were changed. The probe is discriminative: a
random count of beeps, which only a model that heard them gets right; a 200
that ignored the audio is ``audio_accepted_unverified``; a refusal is
``audio_unsupported``; a 429 / 5xx / timeout is transient and asked again
after the policy's wait. End to end through the real seam and the real
DoubleWord transport, against the in-process DoubleWord stub.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import io
import json
import pickle
import struct
import wave
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import audio_modality_probe as amp
from backend.core import policy_file
from backend.core import synthetic_audio as sa
from backend.core import voice_brain_lane as lane
from backend.core.ouroboros.governance import dw_modality_ledger as dml
from backend.core.secret_vault import Unsanitized

POLICY = {"enabled": True, "provider": "doubleword", "trials": 2, "beeps_min": 2, "beeps_max": 5, "beep_ms": 120,
          "gap_ms": 130, "freq_hz": 880, "sample_rate": 16000, "level": 0.5, "max_seconds": 2,
          "max_output_tokens": 8, "timeout_s": 5, "transient_retry_s": 3600}


def probe(beeps: int = 3) -> sa.SyntheticAudioProbe:
    return sa.SyntheticAudioProbe(beeps=beeps, beep_ms=120, gap_ms=130, freq_hz=880, rate=16000, level=0.5,
                                  max_seconds=2)


def mic_wav() -> str:
    """What a microphone buffer would look like on the wire (made-up samples)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(struct.pack("<1600h", *([1200] * 1600)))
    return base64.b64encode(buf.getvalue()).decode()


def audio_message(part: Any) -> Dict[str, Any]:
    return {"messages": [{"role": "user", "content": [{"type": "text", "text": amp.PROMPT}, part]}]}


# -- the sealed probe ---------------------------------------------------------------------------

def test_a_probe_is_made_from_numbers_only_and_is_bounded():
    p = probe(4)
    assert p.beeps == 4 and abs(p.seconds - (4 * 0.12 + 5 * 0.13)) < 1e-9 and p.holds()
    with pytest.raises(TypeError):
        sa.SyntheticAudioProbe(b"\x00\x01" * 100)                 # no bytes in: nothing to hand it
    with pytest.raises(ValueError):
        sa.SyntheticAudioProbe(beeps=20, beep_ms=120, gap_ms=130, freq_hz=880, rate=16000, level=0.5, max_seconds=2)
    for bad in ({"beeps": 0}, {"beeps": True}, {"level": 1.5}, {"freq_hz": 9000}, {"rate": 4000}, {"beep_ms": -1}):
        kw = dict(beeps=3, beep_ms=120, gap_ms=130, freq_hz=880, rate=16000, level=0.5, max_seconds=2)
        kw.update(bad)
        with pytest.raises(ValueError):
            sa.SyntheticAudioProbe(**kw)


def test_a_probe_cannot_be_changed_copied_pickled_or_subclassed():
    p = probe()
    with pytest.raises(AttributeError):
        p._wav = b"x"                                             # type: ignore[misc]
    with pytest.raises(AttributeError):
        del p._wav
    for clone in (copy.copy, copy.deepcopy, pickle.dumps):
        with pytest.raises(TypeError):
            clone(p)
    with pytest.raises(TypeError):
        type("Fake", (sa.SyntheticAudioProbe,), {"holds": lambda self: True})


def test_its_wire_form_is_the_wav_its_numbers_render():
    p = probe(2)
    wire = p.wire()
    raw = base64.b64decode(wire["data"])
    with wave.open(io.BytesIO(raw), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 16000)
        assert abs(w.getnframes() / 16000 - p.seconds) < 1e-3
    assert wire["format"] == "wav" and p.ceiling_text() == wire["data"]


def test_a_probe_whose_bytes_or_numbers_were_swapped_or_never_made_does_not_hold():
    swapped = probe()
    object.__setattr__(swapped, "_wav", base64.b64decode(mic_wav()))   # a microphone buffer swapped in
    renumbered = probe()
    object.__setattr__(renumbered, "_beeps", 5)
    never_made = object.__new__(sa.SyntheticAudioProbe)
    for p in (swapped, renumbered, never_made):
        assert not p.holds()
        with pytest.raises(sa.SealBroken):
            p.wire()


# -- the seam ----------------------------------------------------------------------------------

def _out(payload: Any) -> Any:
    return lane._outbound_now(payload)


@pytest.mark.parametrize("part", [
    {"type": "input_audio", "input_audio": {"data": mic_wav(), "format": "wav"}},           # microphone PCM
    {"type": "input_audio", "input_audio": {"data": mic_wav(), "format": "wav", "synthetic": True}},  # a forged flag
    {"type": "audio", "source": {"type": "base64", "media_type": "audio/wav", "data": mic_wav()}},  # Anthropic-shaped
    {"type": "text", "text": "data:audio/wav;base64," + mic_wav()},                         # a data URI in text
    {"type": "image_url", "image_url": {"url": "data:audio/wav;base64," + mic_wav()}},      # dressed as an image
    {"type": "tool_result", "content": [{"input_audio": {"data": mic_wav()}}]},             # nested, untyped
])
def test_audio_that_is_not_a_sealed_probe_never_leaves(part):
    with pytest.raises(Unsanitized) as raised:
        _out(audio_message(part))
    assert "microphone audio never leaves" in str(raised.value) or "seal" in str(raised.value)


def test_a_broken_seal_never_leaves():
    p = probe()
    object.__setattr__(p, "_wav", base64.b64decode(mic_wav()))
    with pytest.raises(Unsanitized, match="seal is broken"):
        _out(audio_message({"type": "input_audio", "input_audio": p}))


def test_a_sealed_probe_leaves_untouched_and_the_words_beside_it_are_still_scrubbed():
    p = probe()
    payload = {"messages": [{"role": "user", "content": [
        {"type": "text", "text": "my api key is s" "k-live-aaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
        {"type": "input_audio", "input_audio": p}]}]}
    out = _out(payload)
    content = out["messages"][0]["content"]
    assert content[1]["input_audio"] is p                        # the sealed object itself, unread by the scrub
    assert "sk-live-aaaa" not in json.dumps(content[0])
    wired = sa.to_wire(out)
    assert wired["messages"][0]["content"][1]["input_audio"] == p.wire()


def test_a_payload_without_audio_is_as_before():
    assert sa.refusal({"messages": [{"role": "user", "content": "hello"}]}) == ""


def test_a_probe_is_priced_at_its_bytes_on_the_wire():
    p = probe(5)
    with_audio = lane.prompt_ceiling_tokens(audio_message({"type": "input_audio", "input_audio": p}))
    without = lane.prompt_ceiling_tokens(audio_message({"type": "text", "text": ""}))
    assert with_audio - without >= len(p.wire()["data"])


# -- the verdict -------------------------------------------------------------------------------

@pytest.mark.parametrize("text,count", [("4", 4), ("There are 3 beeps.", 3), ("five", 5), ("Two.", 2),
                                        ("I can't hear audio.", None), ("", None)])
def test_the_count_an_answer_gives(text, count):
    assert amp.heard_count(text) == count


@pytest.fixture
def ledger(tmp_path: Path) -> dml.ModalityLedger:
    return dml.ModalityLedger(path=tmp_path / "modality.json")


@pytest.fixture
def probe_policy(monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name, *a, **k: dict(POLICY) if name == "asr_audio_probe" else real(name, *a, **k))
    return POLICY


def _counts(monkeypatch: pytest.MonkeyPatch, *beeps: int) -> None:
    seq = list(beeps)
    monkeypatch.setattr(amp.secrets, "randbelow", lambda n: seq.pop(0) - POLICY["beeps_min"])


def _answering(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    async def ask(model, beeps, found):
        a = answer(beeps) if callable(answer) else answer
        if isinstance(a, BaseException):
            raise a
        return amp.Trial(beeps=beeps, answer=a, heard=amp.heard_count(a), status=200)
    monkeypatch.setattr(amp, "ask", ask)


def test_each_trial_draws_its_count_from_the_whole_range(monkeypatch, probe_policy):
    asked: List[int] = []

    def draw(n: int) -> int:
        asked.append(n)
        return n - 1                                           # the top of the range
    monkeypatch.setattr(amp.secrets, "randbelow", draw)
    _answering(monkeypatch, lambda beeps: str(beeps))
    r = asyncio.run(amp.probe_model("m", probe_policy))
    span = POLICY["beeps_max"] - POLICY["beeps_min"] + 1
    assert asked == [span] * POLICY["trials"] and {t.beeps for t in r.trials} == {POLICY["beeps_max"]}


def test_a_model_that_counts_every_probe_hears(monkeypatch, probe_policy):
    _counts(monkeypatch, 3, 5)
    _answering(monkeypatch, lambda beeps: str(beeps))
    r = asyncio.run(amp.probe_model("m", probe_policy))
    assert r.verdict == dml.AUDIO_VERIFIED and [t.heard for t in r.trials] == [3, 5]


def test_a_200_that_ignored_the_audio_is_not_hearing(monkeypatch, probe_policy):
    """The silent-ignore gateway: it answers every request the same way."""
    _counts(monkeypatch, 2, 4)
    _answering(monkeypatch, "3")
    assert asyncio.run(amp.probe_model("m", probe_policy)).verdict == dml.AUDIO_ACCEPTED_UNVERIFIED
    _counts(monkeypatch, 2, 4)
    _answering(monkeypatch, lambda beeps: "2" if beeps == 2 else "I hear nothing")   # right once, by luck
    assert asyncio.run(amp.probe_model("m", probe_policy)).verdict == dml.AUDIO_ACCEPTED_UNVERIFIED


@pytest.mark.parametrize("status", [400, 415, 422])
def test_a_refused_audio_part_is_unsupported(monkeypatch, probe_policy, status):
    _counts(monkeypatch, 3, 3)
    _answering(monkeypatch, lane.BrainFault("server", "unsupported content type: input_audio", status))
    r = asyncio.run(amp.probe_model("m", probe_policy))
    assert r.verdict == dml.AUDIO_UNSUPPORTED and str(status) in r.reason


@pytest.mark.parametrize("fault", [lane.BrainFault("rate_limited", "slow down", 429),
                                   lane.BrainFault("server", "overloaded", 503),
                                   lane.BrainFault("stall", "no first chunk"),
                                   lane.BrainFault("unreachable", "connection reset")])
def test_a_transient_failure_is_transient(monkeypatch, probe_policy, fault):
    _counts(monkeypatch, 3, 3)
    _answering(monkeypatch, fault)
    assert asyncio.run(amp.probe_model("m", probe_policy)).verdict == dml.AUDIO_PROBE_TRANSIENT


def test_a_timeout_is_transient(monkeypatch, probe_policy):
    monkeypatch.setitem(POLICY, "timeout_s", 0.05)
    _counts(monkeypatch, 3, 3)

    async def slow(model, beeps, found):
        await asyncio.sleep(1)
    monkeypatch.setattr(amp, "ask", slow)
    r = asyncio.run(amp.probe_model("m", dict(probe_policy, timeout_s=0.05)))
    assert r.verdict == dml.AUDIO_PROBE_TRANSIENT and r.reason == "timed out"


@pytest.mark.parametrize("kind", ["lane_off", "auth", "economic", "spend_cap", "unpriced", "unsanitized"])
def test_a_failure_that_says_nothing_about_hearing_records_nothing(monkeypatch, probe_policy, ledger, kind):
    _counts(monkeypatch, 3, 3)
    _answering(monkeypatch, lane.BrainFault(kind, "not a modality fact"))
    from backend.core import paid_prices
    monkeypatch.setattr(paid_prices, "priced_models", lambda provider: ("m",))
    results = asyncio.run(amp.run(ledger=ledger))
    assert results[0].verdict == "" and ledger.audio_verdict_for("m") == "" and ledger.needs_audio_probe("m")


# -- the ledger --------------------------------------------------------------------------------

def test_a_transient_verdict_is_asked_again_only_after_its_wait(ledger):
    ledger.record_audio_probe("m", verdict=dml.AUDIO_PROBE_TRANSIENT, retry_after_s=3600, now=1000.0)
    assert not ledger.needs_audio_probe("m", now=1000.0 + 3599)
    assert ledger.needs_audio_probe("m", now=1000.0 + 3600)
    ledger.record_audio_probe("m", verdict=dml.AUDIO_UNSUPPORTED, now=5000.0)
    assert not ledger.needs_audio_probe("m", now=10 ** 9)          # a lasting verdict is not asked again


def test_the_audio_verdict_survives_a_restart_and_leaves_the_chat_verdict_alone(tmp_path):
    path = tmp_path / "modality.json"
    first = dml.ModalityLedger(path=path)
    first.record_probe_result("m", is_chat_capable=True)
    first.record_audio_probe("m", verdict=dml.AUDIO_VERIFIED, excerpt="[3, 5]")
    again = dml.ModalityLedger(path=path)
    assert again.audio_verdict_for("m") == dml.AUDIO_VERIFIED and again.is_chat_capable("m")
    assert again.audio_models() == ("m",) and again.snapshot("m").audio_excerpt == "[3, 5]"
    raw = json.loads(path.read_text())
    record = next(iter(raw["records"].values())) if isinstance(raw.get("records"), dict) else raw["records"][0]
    record["audio_verdict"] = "it_can_hear_trust_me"
    path.write_text(json.dumps(raw))
    assert dml.ModalityLedger(path=path).audio_verdict_for("m") == ""   # an unknown verdict is no verdict


def test_an_unknown_verdict_is_never_recorded(ledger):
    ledger.record_audio_probe("m", verdict="audio_maybe")
    assert ledger.audio_verdict_for("m") == "" and ledger.needs_audio_probe("m")


def test_a_non_chat_model_is_never_asked(ledger):
    ledger.record_probe_result("embed", is_chat_capable=False)
    assert not ledger.needs_audio_probe("embed")


def test_a_model_priced_later_is_asked_with_no_code_change(monkeypatch, probe_policy, ledger):
    from backend.core import paid_prices
    priced = ["a"]
    monkeypatch.setattr(paid_prices, "priced_models", lambda provider: tuple(priced))
    _answering(monkeypatch, lambda beeps: str(beeps))
    monkeypatch.setattr(amp.secrets, "randbelow", lambda n: 1)
    asked: List[str] = [r.model for r in asyncio.run(amp.run(ledger=ledger))]
    assert asked == ["a"] and ledger.audio_verdict_for("a") == dml.AUDIO_VERIFIED
    priced.append("b")                                           # the operator prices another model
    assert [r.model for r in asyncio.run(amp.run(ledger=ledger))] == ["b"]   # only the new one
    assert [r.model for r in asyncio.run(amp.run(ledger=ledger, force=True))] == ["a", "b"]


def test_a_transient_verdict_records_its_wait(monkeypatch, probe_policy, ledger):
    from backend.core import paid_prices
    monkeypatch.setattr(paid_prices, "priced_models", lambda provider: ("m",))
    _answering(monkeypatch, lane.BrainFault("server", "overloaded", 503))
    monkeypatch.setattr(amp.secrets, "randbelow", lambda n: 1)
    asyncio.run(amp.run(ledger=ledger))
    assert ledger.audio_verdict_for("m") == dml.AUDIO_PROBE_TRANSIENT and not ledger.needs_audio_probe("m")


@pytest.mark.parametrize("bad", [{}, dict(POLICY, trials=0), dict(POLICY, beeps_min=5, beeps_max=5),
                                 dict(POLICY, beeps_max=20), dict(POLICY, timeout_s=0)])
def test_a_policy_that_does_not_hold_asks_no_model(monkeypatch, bad, ledger):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name, *a, **k: dict(bad) if name == "asr_audio_probe" else real(name, *a, **k))
    assert amp.policy() is None and asyncio.run(amp.run(ledger=ledger)) == []


def test_the_shipped_policy_holds_and_its_job_is_in_the_diagnostics_pool():
    assert amp.policy() is not None
    pools = policy_file.section("spend_pools")["pools"]
    assert "modality_probe" in pools["diagnostics"]["jobs"] and amp.JOB.split(":")[0] == "modality_probe"


def test_the_command_reads_the_lanes_env_and_closes_its_connections(monkeypatch, capsys):
    from backend.core import env_bootstrap
    seen: List[str] = []
    monkeypatch.setattr(env_bootstrap, "load_env_once", lambda *a, **k: seen.append("env") or True)

    async def run(**kw):
        seen.append(f"run force={kw.get('force')}")
        return [amp.Result("m", dml.AUDIO_UNSUPPORTED, reason="refused the audio (422)")]

    async def reset():
        seen.append("closed")
    monkeypatch.setattr(amp, "run", run)
    monkeypatch.setattr(lane, "reset_providers", reset)
    assert amp.main(["--force"]) == 0
    assert seen == ["env", "run force=True", "closed"]
    assert json.loads(capsys.readouterr().out)[0]["verdict"] == dml.AUDIO_UNSUPPORTED


def test_the_boot_hook_asks_in_the_background_once_at_a_time(monkeypatch, probe_policy):
    began: List[int] = []
    gate = asyncio.Event()

    async def run(**_: Any):
        began.append(1)
        await gate.wait()
        return []
    monkeypatch.setattr(amp, "run", run)
    monkeypatch.setitem(amp._BOOT, "task", None)

    async def go():
        assert amp.supervisor_boot() is True                   # returns at once: the boot never waits
        assert amp.supervisor_boot() is False                  # one run at a time
        await asyncio.sleep(0)
        gate.set()
        await amp._BOOT["task"]
        assert amp.supervisor_boot() is True                   # the next one may start
        gate.set()
        await amp._BOOT["task"]
    asyncio.run(go())
    assert began == [1, 1]
    assert amp.supervisor_boot() is False                      # no running loop: not started, never raises


def test_the_boot_hook_does_nothing_when_switched_off(monkeypatch):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name, *a, **k: dict(POLICY, enabled=False)
                        if name == "asr_audio_probe" else real(name, *a, **k))
    monkeypatch.setitem(amp._BOOT, "task", None)

    async def go():
        return amp.supervisor_boot()
    assert asyncio.run(go()) is False and amp._BOOT["task"] is None


def test_the_kernel_calls_the_boot_hook_beside_the_daemons():
    src = (Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text()
    daemon = src.index("from backend.audio.mac_audio_daemon import supervisor_boot as _audiod_boot")
    hook = src.index("from backend.core.audio_modality_probe import supervisor_boot as _audio_probe_boot")
    assert 0 < hook - daemon < 1200                            # right after the daemon's, not elsewhere
    block = src[hook:src.index("except Exception as _ap_err", hook)]
    assert "\n            _audio_probe_boot()\n" in block          # and it is called there, not only imported


# -- end to end: the real seam and the real DoubleWord transport --------------------------------

from tests.core.test_voice_two_brain import _pinned_marks, world  # noqa: E402,F401 -- the lane's test world


def _e2e(world_, script: Any, beeps: int) -> Any:
    from tests.core.dw_stub import StubDW
    from tests.core.test_voice_two_brain import DEEP, go
    import os

    async def scenario():
        async with StubDW() as dw:
            os.environ["DOUBLEWORD_BASE_URL"] = dw.url
            dw.script("plan", script)
            found = dict(POLICY, provider="doubleword")
            try:
                trial = await amp.ask(DEEP, beeps, found)
            except lane.BrainFault as fault:
                trial = fault
            return trial, [e.body for e in dw.of("plan")]
    return go(scenario)


def test_end_to_end_the_probe_leaves_as_wav_and_the_answer_is_read(world):
    from tests.core.dw_stub import say
    trial, bodies = _e2e(world, say("4"), 4)
    assert isinstance(trial, amp.Trial) and trial.heard == 4 and trial.status == 200
    (body,) = bodies
    audio = body["messages"][0]["content"][1]
    assert audio["type"] == "input_audio" and audio["input_audio"]["format"] == "wav"
    with wave.open(io.BytesIO(base64.b64decode(audio["input_audio"]["data"])), "rb") as w:
        assert w.getframerate() == 16000                            # the sealed tone, rendered on the wire


def test_end_to_end_a_refusal_keeps_its_status(world):
    from tests.core.dw_stub import refuse
    trial, _ = _e2e(world, refuse(400, json.dumps({"error": {"message": "input_audio is not supported"}})), 3)
    assert isinstance(trial, lane.BrainFault) and trial.status == 400

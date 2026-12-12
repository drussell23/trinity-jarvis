"""
enroll_voiceprint - the operator's command for the voiceprint: enroll through the
Mac audio daemon's raw tap, see what the template has learned, roll it back.

    python -m backend.voice_unlock.enroll_voiceprint enroll [--speaker NAME]
    python -m backend.voice_unlock.enroll_voiceprint status
    python -m backend.voice_unlock.enroll_voiceprint history [--limit N]
    python -m backend.voice_unlock.enroll_voiceprint rollback [--channel C] [--reason TEXT]
    python -m backend.voice_unlock.enroll_voiceprint impostors [--channel C] [--phrase P ...]
                                                     [--voice V ...] [--wav FILE ...]
    python -m backend.voice_unlock.enroll_voiceprint anchor [show|adopt]
    python -m backend.voice_unlock.enroll_voiceprint adversarial capture --kind genuine|replay|human
                                                     [--source WHAT] [--person LABEL] [--note TEXT]
    python -m backend.voice_unlock.enroll_voiceprint adversarial ingest DIR
    python -m backend.voice_unlock.enroll_voiceprint adversarial status

``adversarial`` gathers the AdversarialEvaluator's evidence
(``adversarial_capture``): ``capture`` takes the next turns through the
microphone as labelled samples -- the owner live (``genuine``), recordings
of the owner played into the microphone (``replay``, naming the speaker
that plays them), or another person (``human``, by a label) -- and on Ctrl-C
asks whether to keep them (one anchored ledger record) or discard them.
``ingest`` queues recordings: ``DIR/human/<person>/*`` and
``DIR/noise/<condition>/*`` (rooms with nobody talking, mixed in at the SNRs
of the owner's live captures). No audio is kept: each clip's embedding and
signal measures are.

``anchor`` shows the ledger's hardware-anchored head (``voiceprint_anchor``:
signed in the Secure Enclave, kept in the Keychain) and the verdict on the
file against it; ``anchor adopt`` -- at a terminal, after reading the records
it lists -- makes the chain-verified end of the ledger the anchored head. A
ledger written before anchoring existed is held (nothing used) until adopted.

``impostors`` asks JARVIS to score the Mac's installed system voices
(``jarvis-audiod voices --json --all``) saying the owner's enrollment
phrases: the audio daemon renders them IN MEMORY and streams them to the
backend, which embeds each clip and keeps only the embedding -- no
system-voice audio is ever written to a file (the macOS SLA forbids
recording system voices) or played. ``--wav`` adds recordings of other
people (the operator's own files). The thresholds are re-derived
(``voiceprint_calibration``). Synthetic voices are a weak impostor model;
``status`` says so beside every figure.

Run it at the Mac, as the logged-in user, while JARVIS is running: being that
person at that keyboard is the authorisation (``raw_tap_enrollment``). It
needs a terminal for ``enroll`` and ``rollback``.

``enroll`` writes the grant and shows progress; JARVIS (which owns the
microphone through the daemon) takes the next turns as samples. Ctrl-C
withdraws the grant and keeps nothing.

Every command first checks that this tool runs the code the live kernel
runs (``kernel_runtime_identity.check_kernel_code_parity``: the commit and
the voice preparation). A command that only shows -- ``status``,
``history``, ``anchor show``, ``adversarial status`` -- says when they
differ; every other command refuses, changing nothing, unless
``--allow-skew`` is given: a print enrolled or calibrated by other code
than the kernel's would be judged by rules the kernel does not apply.

Exit codes: 0 enrolled / done, 1 refused or stopped, 2 usage, 3 timed out
waiting for JARVIS to hear you, 4 this tool's code is not the kernel's.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.core.kernel_runtime_identity import READ, WRITE, check_kernel_code_parity


def _poll_s() -> float:
    from backend.voice_unlock.adversarial_capture import session_poll_s

    return session_poll_s()


def _channel() -> str:
    from backend.audio.mac_voice_loop import CLIENT

    return CLIENT


def _need_tty(what: str) -> Optional[int]:
    if not sys.stdin.isatty():
        print(f"{what} must be run by the operator in a terminal at the Mac.", file=sys.stderr)
        return 2
    return None


def cmd_enroll(args: argparse.Namespace) -> int:
    from backend.voice_unlock import raw_tap_enrollment as rte

    refused = _need_tty("Enrollment")
    if refused is not None:
        return refused
    channel = args.channel or _channel()
    g = rte.issue_grant(channel=channel, speaker=args.speaker or "", tty=rte.controlling_tty(),
                        labels={rte.LABEL_FRESH: "1"} if args.fresh else None)
    from backend.voice.voiceprint_enrollment import idle_seconds
    print(f"Enrollment open on {channel}; it stays open while you talk and closes after "
          f"{idle_seconds():.0f} s with nothing heard.")
    print("JARVIS is listening for your voice now: speak naturally, a sentence or two at a time,")
    print("with a pause between them. It will not run commands until this finishes. Ctrl-C to stop.")
    print("An unfinished enrollment is kept: running this again carries on (--fresh starts over).\n")
    offset, heard = 0, False
    try:
        while True:
            records, offset = rte.read_progress(g.nonce, offset)
            for rec in records:
                heard = True
                pct = rec.get("progress")
                lead = f"[{pct:4.0%}] " if isinstance(pct, (int, float)) else ""
                said = f"  (heard: {rec['transcript']!r})" if rec.get("transcript") else ""
                print(f"{lead}{rec.get('text', '')}{said}")
                if rec.get("event") in ("enrolled", "stopped", "failed"):
                    return 0 if rec.get("event") == "enrolled" else 1
            if records:
                # Each turn heard is activity: the window slides from it (the
                # grant on disk is what the backend honours).
                renewed = rte.renew_grant(g)
                if renewed is None:
                    print("\nThe enrollment ended without a voiceprint (its grant was withdrawn).")
                    return 1
                g = renewed
            if g.expired():
                rte.revoke_grant(g.nonce)
                print("\nNo sample arrived in time: is JARVIS running and the audio daemon attached?"
                      if not heard else "\nThe enrollment timed out. The samples it accepted are kept: "
                                        "running this again carries on (--fresh starts over).")
                return 3
            time.sleep(_poll_s())
    except KeyboardInterrupt:
        rte.revoke_grant(g.nonce)
        print("\nStopped. The samples it accepted are kept: running this again carries on "
              "(--fresh starts over).")
        return 1


def _fmt_t(t: Optional[float]) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else "-"


def cmd_status(args: argparse.Namespace) -> int:
    from backend.voice_unlock.voiceprint_ledger import get_voiceprint_ledger

    book = get_voiceprint_ledger()
    print(f"ledger: {book.path}")
    _print_anchor(book)
    if book.broken_at() is not None:
        print(f"  INTEGRITY: record {book.broken_at()} on is not used and nothing is appended")
    states = book.channels(args.speaker or None)
    if not states:
        print("  no channel has an operator-enrolled voiceprint yet")
    for st in states:
        prov = st.anchor.provenance
        print(f"  {st.speaker} on {st.channel}:")
        print(f"    anchor   v{st.anchor.seq} enrolled {_fmt_t(st.anchor.at)} "
              f"({st.anchor.stats.get('samples', '?')} samples, device {prov.get('device', '?')}, "
              f"model {(prov.get('model') or {}).get('model_source', '?')})")
        print(f"    template v{st.active.seq} ({st.active.event}), {st.updates_since_anchor} update(s), "
              f"last {_fmt_t(st.last_update_at)}, drift from anchor {st.drift:.4f}")
        _print_calibration(book, st)
        _print_adversarial(st.speaker, st.channel, exact=True)
    for sp in sorted({s.speaker for s in states} | ({args.speaker} if args.speaker else set())):
        snap = book.legacy_snapshot(sp)
        if snap is not None:
            print(f"  {sp}: speaker_profiles print backed up as v{snap.seq} at {_fmt_t(snap.at)}")
    return 0


def _print_anchor(book: Any) -> None:
    v = book.anchor_verdict()
    if v is None:
        return
    head = v.state.head if v.state is not None else None
    where = (f"head record {head.seq} ({'confirmed' if v.state.confirmed else 'written'}), "
             f"generation {v.state.generation}, {v.state.backend}") if head is not None else "no anchored head"
    print(f"  anchor: {v.kind.upper()} -- {v.reason} [{where}]")


def cmd_anchor(args: argparse.Namespace) -> int:
    """Show the anchor's verdict; ``adopt`` makes the ledger's chain-verified
    end the anchored head, after the operator has read what that covers."""
    from backend.voice_unlock import voiceprint_anchor as va
    from backend.voice_unlock.voiceprint_ledger import get_voiceprint_ledger

    book = get_voiceprint_ledger()
    print(f"ledger: {book.path}")
    _print_anchor(book)
    recs = book.chain_records()
    print(f"  the hash chain verifies {len(recs)} record(s)")
    for r in recs[-args.show:]:
        print(f"    {r['seq']:>4}  {_fmt_t(r.get('at'))}  {r['event']:<16} {r.get('speaker', '')}/{r.get('channel', '')}")
    if args.op != "adopt":
        return 0
    refused = _need_tty("Adopting the ledger's head")
    if refused is not None:
        return refused
    head = book.chain_head()
    if head is None:
        print("Nothing to adopt: the chain verifies no record.", file=sys.stderr)
        return 1
    seq, digest = head
    v = book.anchor_verdict()
    if v is not None and v.state is not None and v.state.head.seq > seq:
        print(f"WARNING: the anchored head is record {v.state.head.seq}; adopting moves it BACK to {seq}. "
              f"Records {seq + 1}..{v.state.head.seq} were signed and are not in this file.")
    print(f"This anchors the {seq} record(s) above as the voiceprint ledger's history, signed by this Mac's "
          f"Secure Enclave. Type `adopt {seq}` to confirm:")
    if input("> ").strip() != f"adopt {seq}":
        print("Not adopted.")
        return 1
    try:
        st = va.adopt(va.ledger_id(book.path), seq, digest)
    except (va.AnchorUnavailable, va.AnchorRefused) as exc:
        print(f"Not adopted: {exc}", file=sys.stderr)
        return 1
    # Followers (a running JARVIS) learn of it from the file beside the ledger:
    # the anchor is a Keychain item, and they watch files.
    from backend.voice_unlock.voiceprint_ledger import note_adoption
    note_adoption(book.path, st.head.seq)
    print(f"Adopted: head record {st.head.seq}, generation {st.generation} ({st.backend}).")
    return 0


def _adversarial_target(args: argparse.Namespace) -> Tuple[Optional[str], str, Optional[int]]:
    """(speaker, channel, refusal exit code) for an adversarial command."""
    from backend.voice_unlock.adversarial_capture import CaptureRefused, capture_target

    channel = args.channel or _channel()
    try:
        speaker, channel = capture_target(channel, args.speaker or "")
    except CaptureRefused as exc:
        print(f"Not possible: {exc}.", file=sys.stderr)
        return None, channel, 1
    return speaker, channel, None


def cmd_adversarial(args: argparse.Namespace) -> int:
    from backend.voice_unlock import adversarial_capture as ac

    if args.op == "status":
        speaker, channel, refused = _adversarial_target(args)
        if refused is not None:
            return refused
        _print_adversarial(speaker, channel)
        return 0
    if args.op == "ingest":
        if not args.dir:
            print("ingest needs DIR (with human/<person>/ and optionally noise/<condition>/).", file=sys.stderr)
            return 2
        speaker, channel, refused = _adversarial_target(args)
        if refused is not None:
            return refused
        try:
            batch, n = ac.queue_files(Path(args.dir).expanduser(), channel=channel, speaker=str(speaker))
        except ValueError as exc:
            print(f"Not queued: {exc}", file=sys.stderr)
            return 1
        print(f"{n} file(s) copied for JARVIS to embed ({batch.name}); your originals are untouched. "
              f"See `enroll_voiceprint adversarial status`.")
        return 0
    return _capture(args, ac)


def _capture(args: argparse.Namespace, ac: Any) -> int:
    from backend.voice_unlock import raw_tap_enrollment as rte

    refused = _need_tty("Adversarial capture")
    if refused is not None:
        return refused
    try:
        session = ac.CaptureSession.open(kind=args.kind or "", channel=args.channel or _channel(),
                                         speaker=args.speaker or "", tty=rte.controlling_tty(),
                                         source=args.source or "", person=args.person or "", note=args.note or "")
    except ac.CaptureLabelsInvalid as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except ac.CaptureRefused as exc:
        print(f"Not started: {exc}.", file=sys.stderr)
        return 1
    print(f"Capturing {session.labels['kind']} evidence for {session.speaker}'s voiceprint on {session.channel}: "
          f"{ac.describe_labels(session.labels)}.")
    print("Each turn is a sample, not a command. Ctrl-C when done; you will be asked whether to keep them.\n")
    try:
        while True:
            for rec in session.progress():
                said = f"  (heard: {rec['transcript']!r})" if rec.get("transcript") else ""
                print(f"{rec.get('text', '')}{said}")
                if rec.get("event") == "failed":
                    session.close()
                    return 1
            # Renewed while the command runs: the session ends one idle
            # period after it stops, however it stops.
            if not session.renew():
                print("\nThe session's grant was withdrawn; nothing was kept.")
                session.discard()
                return 1
            time.sleep(ac.session_poll_s())
    except KeyboardInterrupt:
        pass
    finally:
        session.close()
    rows = session.rows()
    if not rows:
        session.discard()
        print("\nNo sample was taken; nothing to keep.")
        return 1
    try:
        answer = input(f"\nKeep the {len(rows)} sample(s) as {session.labels['kind']} evidence? [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer not in ("y", "yes"):
        session.discard()
        print("Discarded; nothing was kept.")
        return 1
    try:
        rec = session.keep()
    except Exception as exc:  # noqa: BLE001 -- the session file stays for another try
        print(f"Not kept: {exc}", file=sys.stderr)
        return 1
    print(f"Kept: {len(rows)} sample(s), ledger record {rec['seq']}.")
    _print_adversarial(session.speaker, session.channel)
    return 0


def _where(st: Any) -> str:
    """A channel as the operator knows it: the microphone it was enrolled
    through, then the channel itself."""
    prov = getattr(getattr(st, "anchor", None), "provenance", None) or {}
    name = str(prov.get("device") or "")
    return f"{name} ({st.channel})" if name else str(st.channel)


def _print_adversarial(speaker: str, channel: str, *, exact: bool = False) -> None:
    """The evidence on *channel* -- every microphone of it, when it is a bare
    client, unless *exact* (``status`` prints each print's own, once). Each
    print is shown the evidence prepared as it was (``voice_preparation``):
    the only evidence its thresholds and readiness may use."""
    from backend.core.command_identity import channel_selects
    from backend.voice_unlock.adversarial_capture import evidence_lines
    from backend.voice_unlock import biometric_readiness as br
    from backend.voice_unlock import voice_preparation as vp
    from backend.voice_unlock.voiceprint_ledger import get_voiceprint_ledger

    states = [s for s in get_voiceprint_ledger().channels(speaker)
              if (s.channel == channel if exact else channel_selects(channel, s.channel))]
    for st in states or [None]:
        ch = st.channel if st is not None else channel
        prep = vp.of_provenance(st.anchor.provenance) if st is not None else None
        for line in evidence_lines(speaker, ch, preparation=prep):
            print(f"  {line}")
        for line in br.render(br.current(speaker, ch)):
            print(f"  {line}")


def _print_calibration(book: Any, st: Any) -> None:
    from backend.voice_unlock.voiceprint_calibration import marks_for
    from backend.voice_unlock.voiceprint_ledger import VoiceprintProjection

    view = VoiceprintProjection(book)
    view.refresh()
    m = marks_for(st.speaker, st.channel, view=view)
    c = m.calibration
    print(f"    calibration [{m.state}] v{c.get('seq', '-')} on template v{c.get('template_seq', '-')}: "
          f"{c.get('n_genuine', 0)} genuine, {c.get('n_impostor', 0)} impostor score(s); "
          f"EER {c.get('eer', '-')} at {c.get('eer_threshold', '-')}")
    for level, lv in (c.get("levels") or {}).items():
        if lv.get("threshold") is None:
            print(f"      {level:<4} UNCALIBRATED (target FAR {lv.get('target_far')}): {lv.get('reason')}")
        else:
            print(f"      {level:<4} threshold {lv['threshold']:.4f}  FAR {lv['far']:.4f} "
                  f"(95% upper {lv['far_upper95']:.4f}, target {lv['target_far']})  FRR {lv['frr']:.4f}")
    if not c:
        print(f"      UNCALIBRATED: {m.reason('read')}")
    for key, val in m.overrides.items():
        print(f"      OPERATOR OVERRIDE {key}: {val}")
    if c.get("impostor_basis"):
        print(f"      impostors: {', '.join(c['impostor_basis'])}")
    if c.get("limitation"):
        print(f"      LIMITATION: {c['limitation']}")
    _print_identity(c.get("identity"))
    _print_liveness(c.get("liveness"))


def _print_liveness(live: Any) -> None:
    """The AdversarialEvaluator's liveness evaluation, per device and basis:
    the physical-replay models commands are judged with, then the synthetic
    bootstrap ACE may learn on."""
    if not live:
        print("    liveness: no live or replay evidence yet -- every acting command's liveness is unconfirmed")
        return
    print("    liveness evaluation (live vs PHYSICAL replay, per device and basis) -- what commands are judged with:")
    if not live.get("models"):
        print("      none: no physical replay captured (adversarial capture --kind replay --source ...)")
    _print_liveness_models(live.get("models") or {})
    boot = (live.get("bootstrap") or {}).get("models") or {}
    if boot:
        print("    learning bootstrap (live vs SYNTHETIC replay) -- ACE only, where no physical model exists:")
        _print_liveness_models(boot)
    if live.get("assumes"):
        print(f"      assumes: {live['assumes']}")


def _print_liveness_models(models: Dict[str, Any]) -> None:
    for _key, d in sorted(models.items()):
        src = f" from {', '.join(d['sources'])}" if d["sources"] else ""
        print(f"      {d['device']} [{d['basis']}]: {d['live']} live, {d['replay']} replay capture(s){src}")
        if not d.get("derivable"):
            print(f"        not derivable -- {d.get('why')}")
            continue
        disc = d["discriminant"]
        lo, hi = disc["snr_range_db"]
        sel = d.get("selection") or {}
        chosen = f"{d.get('measure_set', '-')} measures" + (
            f" ({sel['why']})" if sel.get("why") else
            " (chosen by the hold-out: " + ", ".join(
                f"{n} {'-' if c['breaches'] is None else c['breaches']} breach(es), FRR "
                f"{'-' if c['frr'] is None else format(c['frr'], '.1%')}"
                for n, c in (sel.get("candidates") or {}).items()) + ")")
        print(f"        {chosen}: {', '.join(disc['features'])}; covers SNR {lo:.1f}..{hi:.1f} dB "
              f"(shrinkage {disc['shrinkage']:.2f})")
        for level, lv in sorted(d["levels"].items()):
            pts = [p["threshold"] for p in lv["curve"] if p["threshold"] is not None]
            span = f"LLR threshold {min(pts):+.2f}..{max(pts):+.2f}" if pts else "no threshold in range"
            frr = "-" if lv["frr"] is None else f"{lv['frr']:.1%}"
            acc = "-" if lv["apcer_in_sample"] is None else f"{lv['apcer_in_sample']:.1%}"
            print(f"        {level:<4} {span} (set by {lv['hardest_source']}, z {lv['z']:.2f}, {lv['tail']} tail); "
                  f"owner refused {frr}, replays accepted {acc} (target {lv['target_far']})")
        locs = d.get("replay_sources") or {}
        if locs:
            print("        replay sources (LLR location at SNR 0, upper bound): "
                  + ", ".join(f"{k} {v['location']:+.2f} ({v['location_upper']:+.2f})" for k, v in locs.items()))
        h = d.get("source_holdout") or {}
        if not h.get("checked"):
            print(f"        hold-out: not run -- {h.get('why')}")
        elif h.get("breaches"):
            print(f"        hold-out: {len(h['breaches'])} REPLAY(S) FROM AN UNSEEN SOURCE GET IN: "
                  + ", ".join(sorted({b['source'] for b in h['breaches']})))
        else:
            print(f"        hold-out: no replay from a held-out source passes"
                  + (f" ({h['uncovered']} outside the held-out model's SNR range)" if h.get("uncovered") else ""))


def _print_identity(ident: Any) -> None:
    """The AdversarialEvaluator's identity evaluation, per device."""
    if not ident:
        return
    print("    identity evaluation (per device, mapped onto the root template):")
    for _key, d in sorted((ident.get("devices") or {}).items()):
        dev = d["device"]
        role = "root" if dev["root"] else ("mapped" if dev["mapped"] else "UNMAPPED")
        print(f"      {dev['name']} [{role}; {dev['owner_samples']} owner capture(s)]: {d['genuine']} genuine, "
              f"{d['human_impostors']} human impostor clip(s) from {len(d['people'])} people, "
              f"{d['synthetic']} synthetic")
        if d.get("needs"):
            print(f"        needs {d['needs']}")
        for level, lv in sorted(d["levels"].items()):
            pts = [p for p in lv["curve"] if p["threshold"] is not None]
            span = (f"threshold {min(p['threshold'] for p in pts):.3f}..{max(p['threshold'] for p in pts):.3f} over "
                    f"SNR {pts[0]['snr_db']}..{pts[-1]['snr_db']} dB, FRR max "
                    f"{max((p['frr'] or 0) for p in pts):.1%}") if pts else (
                    f"threshold {lv['synthetic_threshold']}, FRR {lv['frr_unconditional']}")
            breach = f"; {len(lv['human_breaches'])} HUMAN CLIP(S) AT OR ABOVE IT" if lv["human_breaches"] else ""
            print(f"        {level:<4} [{lv['basis']}] {span}{breach}")
            c = lv.get("cascade")
            if c is not None and not c.get("derivable", True):
                print(f"             cascade: not derivable -- {c['why']}")
            elif c is not None:
                if c["active"]:
                    print(f"             cascade: accept from +{c['strict_margin']:.3f}, challenge from "
                          f"{c['grey_margin']:+.3f}, pair mean from {c['pair_margin']:+.3f}; FAR {c['far']:.4f} "
                          f"({c['impostor_pairs']} same-voice pairs, {c['impostor_identities']} voices); FRR "
                          f"{c['frr']:.1%} (left-out {c['frr_leave_one_out'] if c['frr_leave_one_out'] is None else format(c['frr_leave_one_out'], '.1%')}) "
                          f"vs {c['frr_single_cut']:.1%} single cut; challenged {c['challenge_rate']:.1%}")
                else:
                    print(f"             cascade: not needed -- the single cut refuses the owner "
                          f"{c['frr_single_cut']:.1%} and a grey zone recovers nothing")
                if c.get("human_breaches"):
                    print(f"             cascade: {len(c['human_breaches'])} PERSON(S) GET IN THROUGH IT: "
                          + ", ".join(b["person"] for b in c["human_breaches"]))
    if ident.get("assumes"):
        print(f"      assumes: {ident['assumes']}")


def cmd_impostors(args: argparse.Namespace) -> int:
    import tempfile
    from pathlib import Path

    from backend.voice_unlock import voiceprint_calibration as cal
    from backend.voice_unlock.voiceprint_ledger import get_voiceprint_ledger

    channel = args.channel or _channel()
    phrases = list(args.phrase or [])
    if not phrases:
        from backend.core.command_identity import channel_selects
        for st in get_voiceprint_ledger().channels():
            if channel_selects(channel, st.channel):
                phrases.extend(st.anchor.provenance.get("phrases") or [])
    queued = 0
    if not args.no_synthetic:
        if not phrases:
            print(f"No enrollment phrases on {channel}: enroll first, or pass --phrase.", file=sys.stderr)
            return 1
        installed = cal.installed_voices()
        want = set(args.voice or [])
        voices = [v["identifier"] for v in installed
                  if not want or v["identifier"] in want or v.get("name") in want]
        if not voices:
            print("No matching installed system voices (jarvis-audiod voices --json --all).", file=sys.stderr)
            return 1
        batch = cal.queue_request(channel=channel, voices=voices, phrases=phrases)
        queued += len(voices) * len(phrases)
        print(f"Requested {len(voices)} voice(s) x {len(phrases)} phrase(s) ({batch.name}): JARVIS has "
              f"the audio daemon render them in memory and keeps only their embeddings.")
    if args.wav:
        work = Path(tempfile.mkdtemp(prefix="vp-recorded-"))
        items, files = [], {}
        import subprocess

        for i, src in enumerate(args.wav):
            name = f"r{i:03d}.wav"
            subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(src),
                            str(work / name)], check=True, capture_output=True)
            items.append({"file": name, "source": Path(src).name})
            files[name] = work / name
        batch = cal.queue_batch(channel=channel, items=items, files=files,
                                basis="recorded: other people, supplied by the operator")
        queued += len(items)
        print(f"Queued {len(items)} recording(s) in {batch.name}.")
    print(f"{queued} clip(s) queued. JARVIS scores them through the raw-tap path and re-derives the "
          f"thresholds; see `status`.")
    return 0 if queued else 1


def cmd_history(args: argparse.Namespace) -> int:
    from backend.voice_unlock.voiceprint_ledger import get_voiceprint_ledger

    for rec in get_voiceprint_ledger().records()[-args.limit:]:
        st = rec.get("stats") or {}
        extra = ", ".join(f"{k}={st[k]}" for k in ("score", "sample_cos_anchor", "drift", "samples")
                          if k in st)
        print(f"v{rec['seq']:<4} {_fmt_t(rec['at'])} {rec['event']:<15} {rec['speaker']} / "
              f"{rec['channel']} parent={rec.get('parent')} {extra}")
    return 0


def cmd_rollback(args: argparse.Namespace) -> int:
    from backend.voice_unlock.voiceprint_ledger import get_voiceprint_ledger

    refused = _need_tty("Rollback")
    if refused is not None:
        return refused
    book = get_voiceprint_ledger()
    from backend.core.command_identity import channel_selects

    channel = args.channel or _channel()
    states = [s for s in book.channels(args.speaker or None) if channel_selects(channel, s.channel)]
    if not states:
        print(f"No operator-enrolled voiceprint on {channel}.", file=sys.stderr)
        return 1
    for st in states:
        where = _where(st)
        if st.active.seq == st.anchor.seq or st.active.digest == st.anchor.digest:
            print(f"{st.speaker} on {where} is already at its anchor (v{st.anchor.seq}).")
            continue
        from backend.voice_unlock.adaptive_enrollment import rollback

        v = rollback(st.speaker, st.channel, reason=args.reason, by=f"operator uid {os.getuid()}")
        print(f"{st.speaker} on {where}: template restored to anchor v{st.anchor.seq} "
              f"(drift was {st.drift:.4f}); recorded as v{v.seq}.")
    return 0


def cmd_recalibrate(args: argparse.Namespace) -> int:
    """Re-derive the thresholds of every print the channel names from the
    evidence already recorded (no voice is rendered, nothing is captured):
    what to run when a print reads "uncalibrated" although impostor evidence
    for it exists."""
    from backend.core.command_identity import channel_selects
    from backend.voice_unlock import voiceprint_calibration as cal
    from backend.voice_unlock.voiceprint_ledger import get_voiceprint_ledger

    refused = _need_tty("Recalibration")
    if refused is not None:
        return refused
    channel = args.channel or _channel()
    book = get_voiceprint_ledger()
    if not [s for s in book.channels() if channel_selects(channel, s.channel)]:
        print(f"No operator-enrolled voiceprint on {channel}.", file=sys.stderr)
        return 1
    done = cal.recalibrate_channel(channel)
    book = get_voiceprint_ledger()
    for st in book.channels():
        if st.channel not in done:
            continue
        rec = book.calibration(st.speaker, st.channel) or {}
        stats = rec.get("stats") or {}
        levels = stats.get("levels") or {}
        marks = ", ".join(f"{k} {v['threshold']:.4f}" for k, v in sorted(levels.items())
                          if isinstance(v, dict) and isinstance(v.get("threshold"), (int, float)))
        print(f"{st.speaker} on {_where(st)}: {stats.get('state', 'unknown')} "
              f"({stats.get('n_genuine', 0)} genuine, {stats.get('n_impostor', 0)} impostor)"
              + (f"; {marks}" if marks else ""))
    return 0


#: What each command does to state, for the code-parity check
#: (``kernel_runtime_identity.check_kernel_code_parity``): a command that
#: writes prints, thresholds, evidence or the ledger refuses when this tool's
#: code is not the running kernel's; one that only shows warns.
_SHOWS_ONLY = {"status": None, "history": None, "anchor": "show", "adversarial": "status"}


def _changes_state(args: argparse.Namespace) -> bool:
    if args.cmd not in _SHOWS_ONLY:
        return True
    op = _SHOWS_ONLY[args.cmd]
    return op is not None and getattr(args, "op", None) != op


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="enroll_voiceprint", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--allow-skew", action="store_true",
                        help="change state even when this tool's code is not the running kernel's")
    e = sub.add_parser("enroll", parents=[common], help="enroll through the daemon's raw tap")
    e.add_argument("--speaker", default="", help="profile name (default: the enrolled owner)")
    e.add_argument("--channel", default="", help="capture channel (default: the audio daemon)")
    e.add_argument("--fresh", action="store_true",
                   help="start the print over, discarding what an unfinished run kept")
    s = sub.add_parser("status", parents=[common], help="anchors, templates and drift")
    s.add_argument("--speaker", default="")
    h = sub.add_parser("history", parents=[common], help="the ledger, newest last")
    h.add_argument("--limit", type=int, default=20)
    r = sub.add_parser("rollback", parents=[common], help="restore a channel's template to its anchor")
    r.add_argument("--speaker", default="")
    r.add_argument("--channel", default="")
    r.add_argument("--reason", default="operator rollback")
    rc = sub.add_parser("recalibrate", parents=[common], help="re-derive the thresholds from the evidence already recorded")
    rc.add_argument("--channel", default="", help="a microphone's channel, or the client for all of them")
    i = sub.add_parser("impostors", parents=[common], help="score other voices to calibrate the thresholds")
    i.add_argument("--channel", default="")
    i.add_argument("--phrase", action="append", help="a phrase to render (default: the enrollment's)")
    i.add_argument("--voice", action="append",
                   help="a system voice, by identifier or name (default: every installed one)")
    i.add_argument("--wav", action="append", help="a recording of someone other than the owner")
    i.add_argument("--no-synthetic", action="store_true", help="only the --wav recordings")
    adv = sub.add_parser("adversarial", parents=[common], help="the AdversarialEvaluator's evidence: capture, ingest, status")
    adv.add_argument("op", choices=("capture", "ingest", "status"))
    adv.add_argument("dir", nargs="?", default="", help="ingest: DIR with human/<person>/ and noise/<condition>/")
    adv.add_argument("--kind", choices=("genuine", "replay", "human"), help="capture: what the turns are")
    adv.add_argument("--source", default="", help="capture --kind replay: what plays the recordings")
    adv.add_argument("--person", default="", help="capture --kind human: a label for the person, not a name")
    adv.add_argument("--note", default="", help="capture: the conditions (room, noise, distance)")
    adv.add_argument("--speaker", default="")
    adv.add_argument("--channel", default="")
    a = sub.add_parser("anchor", parents=[common], help="the ledger's hardware-anchored head: show it, or adopt the ledger")
    a.add_argument("op", nargs="?", choices=("show", "adopt"), default="show")
    a.add_argument("--show", type=int, default=10, help="records to list (newest last)")
    args = p.parse_args(argv)
    parity = check_kernel_code_parity(WRITE if _changes_state(args) else READ, allow_skew=args.allow_skew)
    if parity.said:
        print(parity.said, file=sys.stderr)
    if not parity.ok:
        return 4
    return {"enroll": cmd_enroll, "status": cmd_status, "history": cmd_history,
            "rollback": cmd_rollback, "recalibrate": cmd_recalibrate, "impostors": cmd_impostors, "anchor": cmd_anchor,
            "adversarial": cmd_adversarial}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())

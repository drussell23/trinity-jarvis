//  jarvis-audiod — the Mac-side audio daemon.
//
//  jarvis-audiod run [--offline]   serve the channel; own the mic and Daniel
//                                  (--offline: simulated room, stub models,
//                                  nothing reaches a speaker or a microphone)
//  jarvis-audiod devices --json    audio devices (the supervisor's evidence)
//  jarvis-audiod voices --json     installed Daniel variants, best first
//                                  (--all: also every installed system voice)
//  jarvis-audiod render-voices     reads {"voices":[identifier…],"phrases":[…]}
//                                  on stdin; renders each voice saying each
//                                  phrase IN MEMORY and streams 16 kHz Float32
//                                  clips on stdout (VoiceStream.swift). Never a
//                                  file, never a speaker: the backend embeds each
//                                  clip for voiceprint calibration and keeps only
//                                  the embedding (the SLA forbids recording them)
//  jarvis-audiod anchor read|intend|confirm|adopt --ledger ID [--seq N --hash H]
//                                  the voiceprint ledger's head, signed by a
//                                  Secure Enclave key and kept in the Keychain
//                                  (LedgerAnchor.swift); JSON on stdout, exit 3
//                                  on any refusal. JARVIS_VOICEPRINT_ANCHOR_FILE
//                                  (tests only) keeps it in a file with a
//                                  software key instead
//  jarvis-audiod check-models      verify the model store; exit 0 if complete
//  jarvis-audiod probe-split-tap [--seconds N]
//                                  OPERATOR-RUN: opens the microphone and
//                                  measures what the two taps deliver
//  jarvis-audiod probe-echo [--rounds N]
//                                  OPERATOR-RUN: plays Daniel, measures echo
//                                  contamination silent vs speaking, appends
//                                  to the calibration ledger
//  jarvis-audiod bench-models      OPERATOR-RUN (needs weights): model latency
//  jarvis-audiod bench-bias --phrase P [--phrase P…] [--weights a,b,…] [--record]
//                          [--device NAME] FILE[=EXPECTED TEXT]…
//                                  OPERATOR-RUN (needs weights, never the mic):
//                                  measures contextual biasing on recordings of
//                                  the operator's voice; --record appends the
//                                  recommended weight to the calibration ledger
//
//  Exit codes follow the repo's conventions (ov_link / audio_plane_host):
//  64 usage, 69 unavailable, 75 another daemon already serves the socket,
//  78 configuration (models missing).

import AppKit
import CryptoKit
@preconcurrency import AVFoundation
import Foundation
import JARVISAudio
import JARVISKit

let EX_USAGE: Int32 = 64, EX_UNAVAILABLE: Int32 = 69, EX_TEMPFAIL: Int32 = 75, EX_CONFIG: Int32 = 78

func log(_ s: String) {
    FileHandle.standardError.write(Data("[jarvis-audiod] \(s)\n".utf8))
}

func printJSON(_ o: Any) {
    if let d = try? JSONSerialization.data(withJSONObject: o, options: [.sortedKeys, .prettyPrinted]) {
        FileHandle.standardOutput.write(d)
        FileHandle.standardOutput.write(Data("\n".utf8))
    }
}

let args = Array(CommandLine.arguments.dropFirst())
let verb = args.first ?? "run"

switch verb {
case "devices":
    let all = AudioDevices.all()
    let din = AudioDevices.defaultDevice(input: true).map { AudioDevices.name(of: $0) }
    let dout = AudioDevices.defaultDevice(input: false).map { AudioDevices.name(of: $0) }
    printJSON([
        "inputs": all.filter { $0.inputChannels > 0 }.map {
            ["name": $0.name, "channels": $0.inputChannels, "uid": $0.uid, "transport": $0.transport] },
        "outputs": all.filter { $0.outputChannels > 0 }.map {
            ["name": $0.name, "channels": $0.outputChannels, "uid": $0.uid, "transport": $0.transport] },
        "default_input": din.map { $0 as Any } ?? NSNull(), "default_output": dout.map { $0 as Any } ?? NSNull(),
    ])
    exit(0)

case "voices":
    let cfg = AudioDaemonConfig.load()
    let cat = VoiceCatalog.discover(name: cfg.voiceName, language: cfg.voiceLanguage)
    var report: [String: Any] = ["voice": cfg.voiceName, "language": cfg.voiceLanguage,
               "installed": cat.variants.map { ["identifier": $0.identifier, "quality": $0.quality] },
               "best": cat.best.map { $0.identifier as Any } ?? NSNull(), "install_help": VoiceCatalog.installHelp]
    if args.contains("--all") {
        report["all"] = SystemVoices.installed().map {
            ["identifier": $0.identifier, "name": $0.name, "language": $0.language, "quality": $0.quality]
        }
    }
    printJSON(report)
    exit(cat.best == nil ? EX_UNAVAILABLE : 0)

case "render-voices":
    // In memory only (VoiceStream.swift): the request on stdin, the clips on stdout.
    let input = FileHandle.standardInput.readDataToEndOfFile()
    guard let req = (try? JSONSerialization.jsonObject(with: input)) as? [String: Any],
          let ids = req["voices"] as? [String], let phrases = req["phrases"] as? [String],
          !ids.isEmpty, !phrases.isEmpty else {
        FileHandle.standardError.write(Data("usage: echo '{\"voices\":[ID…],\"phrases\":[TEXT…]}' | jarvis-audiod render-voices\n".utf8))
        exit(EX_USAGE)
    }
    let installed = SystemVoices.installed()
    let wanted = ids.compactMap { id in installed.first { $0.identifier == id } }
    signal(SIGPIPE, SIG_IGN)
    Task { @MainActor in
        let out = FileHandle.standardOutput
        let clips = await VoiceStream.run(voices: wanted, phrases: phrases) { out.write($0) }
        exit(clips > 0 ? 0 : EX_UNAVAILABLE)
    }
    RunLoop.main.run()

case "check-models":
    let cfg = AudioDaemonConfig.load()
    do {
        let store = try ModelStore.open(cfg.modelsDirectory)
        _ = try store.verified(role: "vad")
        _ = try store.verified(role: "stt") { $0.contract["chunk_ms"]?.double == Double(cfg.sttChunkMs) }
        _ = try store.verified(role: "turn")
        printJSON(["ok": true, "dir": cfg.modelsDirectory.path, "verified_at": store.lock.verifiedAt.map { $0 as Any } ?? NSNull()])
        exit(0)
    } catch {
        log("\(error)")
        exit(EX_CONFIG)
    }

case "probe-split-tap":
    let seconds = args.firstIndex(of: "--seconds").flatMap { i in i + 1 < args.count ? Double(args[i + 1]) : nil } ?? 10
    let cfg = AudioDaemonConfig.load()
    Task {
        let report = await SplitTapProbe.run(config: cfg, seconds: seconds)
        printJSON(report)
        exit(0)
    }
    RunLoop.main.run()

case "probe-echo":
    // OPERATOR-RUN: Daniel plays through the speakers; stay silent while it runs.
    let rounds = args.firstIndex(of: "--rounds").flatMap { i in i + 1 < args.count ? Int(args[i + 1]) : nil } ?? 4
    let cfg = AudioDaemonConfig.load()
    let text = "This is a calibration of the echo canceller. Please stay silent while I speak these sentences, sir."
    Task { @MainActor in
        let report = await EchoCalibrationProbe.run(config: cfg, rounds: rounds, text: text)
        printJSON(report)
        exit(report["error"] == nil ? 0 : EX_UNAVAILABLE)
    }
    RunLoop.main.run()

case "bench-models":
    let cfg = AudioDaemonConfig.load()
    Task {
        do {
            let models = try await ModelSet.load(config: cfg)
            printJSON(await ModelBench.run(models))
            exit(0)
        } catch {
            log("\(error)")
            exit(EX_CONFIG)
        }
    }
    RunLoop.main.run()

case "bench-bias":
    let cfg = AudioDaemonConfig.load()
    var phrases: [String] = [], samples: [BiasBench.Sample] = [], weights: [Double]?, record = false
    var profile: String?
    var targets: [String] = []
    var device = AudioDevices.defaultDevice(input: true).map { AudioDevices.name(of: $0) } ?? ""
    var i = 1
    while i < args.count {
        let a = args[i]
        switch a {
        case "--phrase" where i + 1 < args.count: phrases.append(args[i + 1]); i += 1
        case "--weights" where i + 1 < args.count:
            weights = args[i + 1].split(separator: ",").compactMap { Double($0.trimmingCharacters(in: .whitespaces)) }
            i += 1
        case "--device" where i + 1 < args.count: device = args[i + 1]; i += 1
        case "--profile" where i + 1 < args.count: profile = args[i + 1]; i += 1
        case "--target" where i + 1 < args.count: targets.append(args[i + 1]); i += 1
        case "--record": record = true
        default:
            let parts = a.split(separator: "=", maxSplits: 1).map(String.init)
            samples.append(BiasBench.Sample(path: parts[0], expected: parts.count > 1 ? parts[1] : nil))
        }
        i += 1
    }
    guard !phrases.isEmpty, !samples.isEmpty else {
        FileHandle.standardError.write(Data("usage: jarvis-audiod bench-bias --phrase P [--phrase P…] [--weights a,b,…] [--record] [--device NAME] [--profile KEY] [--target T…] FILE[=EXPECTED TEXT]…\n".utf8))
        exit(EX_USAGE)
    }
    let (ph, sm, ws, rec, dev, prof, tg) = (phrases, samples, weights, record, device, profile, targets)
    Task {
        do {
            printJSON(try await BiasBench.run(config: cfg, phrases: ph, samples: sm, weights: ws,
                                              record: rec, device: dev, profile: prof,
                                              targets: tg.isEmpty ? nil : tg))
            exit(0)
        } catch {
            log("\(error)")
            exit(EX_CONFIG)
        }
    }
    RunLoop.main.run()

case "auth":
    // What the Mac's own authentication can do now (screen_unlock delegates
    // to it). Read-only: no prompt, no authorization rule, no lock screen.
    let op = args.count > 1 ? args[1] : ""
    guard op == "state" else {
        printJSON(["ok": false, "kind": "usage", "error": "usage: jarvis-audiod auth state"])
        exit(EX_USAGE)
    }
    let st = NativeAuth.state()
    if let d = try? JSONEncoder().encode(st), let o = try? JSONSerialization.jsonObject(with: d) {
        printJSON(["ok": true, "state": o])
        exit(0)
    }
    printJSON(["ok": false, "kind": "error", "error": "state could not be encoded"])
    exit(3)

case "anchor":
    func opt(_ name: String) -> String? {
        guard let i = args.firstIndex(of: name), i + 1 < args.count else { return nil }
        return args[i + 1]
    }
    func refuse(_ e: Error) -> Never {
        let kind: String
        switch e as? AnchorError {
        case .unavailable?: kind = "unavailable"
        case .invalidSignature?: kind = "invalid_signature"
        case .foreignKey?: kind = "foreign_key"
        case .regression?: kind = "regression"
        case .corrupt?: kind = "corrupt"
        case nil: kind = "error"
        }
        printJSON(["ok": false, "kind": kind, "error": String(describing: e)])
        exit(3)
    }
    func encode(_ s: AnchorState?) -> Any {
        guard let s, let d = try? JSONEncoder().encode(s), let o = try? JSONSerialization.jsonObject(with: d) else { return NSNull() }
        return o
    }
    let op = args.count > 1 ? args[1] : ""
    guard let ledger = opt("--ledger"), !ledger.isEmpty else { refuse(AnchorError.corrupt("--ledger is required")) }
    let anchor: LedgerAnchor = {
        if let f = ProcessInfo.processInfo.environment["JARVIS_VOICEPRINT_ANCHOR_FILE"], !f.isEmpty {
            return LedgerAnchor(vault: FileVault(url: URL(fileURLWithPath: f)), signer: SoftwareSigner())
        }
        return LedgerAnchor(vault: KeychainVault(), signer: SecureEnclaveSigner())
    }()
    do {
        let state: AnchorState?
        switch op {
        case "read":
            state = try anchor.read(ledger: ledger)
        case "intend", "confirm", "adopt":
            guard let seqS = opt("--seq"), let seq = Int(seqS), seq >= 0, let hash = opt("--hash"), !hash.isEmpty else {
                throw AnchorError.corrupt("\(op) needs --seq N --hash H")
            }
            state = op == "intend" ? try anchor.intend(ledger: ledger, seq: seq, hash: hash)
                : op == "confirm" ? try anchor.confirm(ledger: ledger, seq: seq, hash: hash)
                : try anchor.adopt(ledger: ledger, seq: seq, hash: hash)
        default:
            throw AnchorError.corrupt("unknown anchor operation \(op.isEmpty ? "(none)" : op)")
        }
        printJSON(["ok": true, "state": encode(state)])
        exit(0)
    } catch {
        refuse(error)
    }

case "run":
    let offline = args.contains("--offline")
    var cfg = AudioDaemonConfig.load()
    for r in cfg.rejected { log("invalid setting ignored: \(r)") }
    // Started by hand, not told its folders, with no record from a running
    // JARVIS: say where it is listening, since the backend will not look there.
    if ProcessInfo.processInfo.environment["JARVIS_AUDIOD_RUNTIME_DIR"] == nil,
       StateFolders.folder(.data).source == .temporary {
        log("JARVIS's folders are not known here (not told, nothing published at "
            + "\(StateFolders.publishedRecord().path)); listening in \(cfg.runtimeDirectory.path) "
            + "for this run only")
    }
    // JARVIS_PARENT_PID: the convention brainstem/parent_watch.py uses. A
    // supervisor that spawns us declares itself; when it dies we stop, so a
    // SIGKILLed supervisor does not leave the microphone held by an orphan.
    // Tied before the models load and the daemon starts: whatever hangs there,
    // this does not.
    Lifecycle.tie(toParent: ProcessInfo.processInfo.environment["JARVIS_PARENT_PID"].flatMap { Int32($0) },
                  deadlineSeconds: cfg.parentExitDeadlineMs / 1000)
    signal(SIGPIPE, SIG_IGN)
    Task { @MainActor in
        let key: SymmetricKey
        do { key = try ChannelKey.loadOrCreate(at: cfg.keyURL) } catch {
            log("\(error)"); exit(EX_CONFIG)
        }
        let models: ModelSet
        if offline {
            models = ModelSet.stubs()
        } else {
            do { models = try await ModelSet.load(config: cfg) } catch {
                log("\(error)"); exit(EX_CONFIG)
            }
        }
        cfg = AudioDaemonConfig.load()
        let daemon = await AudioDaemon(config: cfg, mode: offline ? .offline : .live, models: models, key: key)
        Lifecycle.installSignals(for: daemon)
        do { try await daemon.start() } catch let e as ControlServerError {
            log("\(e)")
            if case .alreadyServed = e { exit(EX_TEMPFAIL) }
            exit(EX_UNAVAILABLE)
        } catch {
            log("\(error)"); exit(EX_UNAVAILABLE)
        }
        log("serving \(cfg.socketURL.path) (\(offline ? "offline" : "live"))")
        Lifecycle.watchPower(for: daemon)
    }
    RunLoop.main.run()

default:
    FileHandle.standardError.write(Data("usage: jarvis-audiod run [--offline] | devices --json | voices --json [--all] | render-voices | check-models | probe-split-tap [--seconds N] | probe-echo [--rounds N] | bench-models | bench-bias --phrase P FILE[=TEXT]… | auth state | anchor read|intend|confirm|adopt --ledger ID\n".utf8))
    exit(EX_USAGE)
}

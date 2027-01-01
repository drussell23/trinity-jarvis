//  AudioGraph.swift
//  JARVISAudio
//
//  The capture graph: one microphone, two taps on it, and Daniel's player on
//  the engine whose input is voice-processed.
//
//      ┌──────────── engine P (voice processing on) ─────────────┐
//      │  mic ─▶ VPIO input node ─▶ AVAudioSinkNode ─▶ ring P   │  processed: AEC + NS
//      │                     ▲ reference (what VPIO renders)     │  → VAD, Smart Turn, STT,
//      │  Daniel ─▶ player ─▶ main mixer ─▶ VPIO output ─▶ 🔈    │    barge-in fast match
//      └─────────────────────────────────────────────────────────┘
//      ┌──────────── engine R (plain HAL input) ─────────────────┐
//      │  same mic ─▶ AUHAL input node ─▶ AVAudioSinkNode ─▶ ring R │ raw: unprocessed
//      └─────────────────────────────────────────────────────────┘   → voiceprint + liveness
//
//  WHY TWO ENGINES
//  ---------------
//  The voice-processing I/O unit has no output that carries the microphone
//  before processing: `isVoiceProcessingBypassed` swaps the WHOLE unit to
//  pass-through (no AEC for STT while it is set) and cannot be toggled per
//  consumer, and VP cannot be toggled while the engine runs. A second HAL
//  client on the same input device is the way to read the raw signal while
//  VPIO cleans the other copy. Both clients sit on one device, so they share
//  its hardware clock; each sink callback records the device timestamp's HOST
//  TIME into its ring (`CaptureRing`), and ranges are matched across taps by
//  host time. What that delivers on a given Mac — the constant offset between
//  the taps (VPIO's processing delay), drift between them, whether the second
//  client is truly unprocessed — is MEASURED by `jarvis-audiod probe-split-tap`
//  (an operator-run command; it opens the microphone, so no test does).
//
//  REAL-TIME PATH
//  --------------
//  The sink blocks are the only code on the render thread: each copies the
//  first channel into its ring (`CaptureRing.write`: two memcpys and a release
//  store). No allocation, lock, Objective-C message or Swift concurrency.
//
//  CHANGES
//  -------
//  `AVAudioEngineConfigurationChange` (AirPods in, default device switched,
//  sample-rate change), the engine stopping underneath us (sleep, another app
//  taking the device), and a lost microphone permission all end in the same
//  place: `onInterruption` is called, the owner tears the graph down and
//  rebuilds it from the NEW hardware format with backoff. Rings are sized from
//  that format, never from the old one.

@preconcurrency import AVFoundation
import CoreAudio
import Foundation

/// Writes ONE channel of each render quantum into a ring. RT-safe.
///
/// One physical channel, never a mix: on the MacBook Pro the raw input is a
/// 3-microphone array (it reports 3 channels). Summing (or the converter's
/// default down-mix) adds signals that reached mics centimetres apart at
/// different times — a comb filter whose notches move with the talker's
/// position, written into exactly the spectral envelope and vocal-tract cues
/// ECAPA and the physics (PAVA) checks read. A single transducer is the
/// physically faithful signal. `JARVIS_AUDIOD_RAW_CHANNEL` picks it.
public final class CaptureSink: @unchecked Sendable {
    public let ring: CaptureRing
    public let channel: Int
    public init(ring: CaptureRing, channel: Int = 0) { self.ring = ring; self.channel = max(0, channel) }

    /// The render-thread entry point (also driven directly by tests).
    @inline(__always)
    public func ingest(_ abl: UnsafePointer<AudioBufferList>, frames: UInt32, hostTime: UInt64, sampleTime: Double = .nan) {
        let list = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: abl))
        guard list.count > 0 else { return }
        let n = Int(frames)
        ring.noteDelivery(frames: n)
        ring.noteClock(frames: n, sampleTime: sampleTime, hostTime: hostTime, arrived: HostClock.now)
        if list.count > 1 {
            // Deinterleaved: one buffer per channel.
            let b = list[min(channel, list.count - 1)]
            guard let data = b.mData else { return }
            ring.write(data.assumingMemoryBound(to: Float.self), count: n, hostTime: hostTime)
            return
        }
        guard let data = list[0].mData else { return }
        let channels = Int(list[0].mNumberChannels)
        if channels <= 1 {
            ring.write(data.assumingMemoryBound(to: Float.self), count: n, hostTime: hostTime)
        } else {
            // Interleaved: the chosen channel, gathered without allocating
            // through a fixed stack scratch.
            let p = data.assumingMemoryBound(to: Float.self)
            let ch = min(channel, channels - 1)
            withUnsafeTemporaryAllocation(of: Float.self, capacity: 256) { scratch in
                var done = 0
                while done < n {
                    let k = min(256, n - done)
                    for i in 0..<k { scratch[i] = p[(done + i) * channels + ch] }
                    ring.write(scratch.baseAddress!, count: k,
                               hostTime: HostClock.add(seconds: Double(done) / ring.sampleRate, to: hostTime))
                    done += k
                }
            }
        }
    }
}

/// The hardware facts a graph was built for.
public struct GraphFormat: Sendable, Equatable, Codable {
    public var processedRate: Double
    public var rawRate: Double
    public var inputChannels: Int
    /// The raw input channel the voiceprint is taken from.
    public var rawChannel: Int = 0
    public var maxFramesPerCallback: Int
    public var inputDevice: String
    public var outputDevice: String
    /// The input device's Core Audio UID: stable across reboots and renames,
    /// unlike its name (a Bluetooth device names itself). What a voiceprint's
    /// evidence is keyed by.
    public var inputDeviceUID: String = ""
    /// How it is attached (`AudioDevices.transport`): the acoustic domain
    /// (a Bluetooth headset's hands-free link is narrowband, a built-in
    /// array is not).
    public var inputTransport: String = ""
    /// The output device's UID and transport: the voice-processing unit is one
    /// duplex unit, so its delay is the ROUTE's, not the microphone's alone.
    public var outputDeviceUID: String = ""
    public var outputTransport: String = ""
    /// Each tap's input presentation latency as Core Audio reports it
    /// (device + stream + safety offset, seconds): the tap alignment's prior.
    public var processedInputLatency: Double = 0
    public var rawInputLatency: Double = 0

    /// The route a tap alignment belongs to: input and output (UID, else
    /// name, and transport) and both taps' rates.
    public var routeKey: String {
        [inputDeviceUID.isEmpty ? inputDevice : inputDeviceUID, inputTransport,
         outputDeviceUID.isEmpty ? outputDevice : outputDeviceUID, outputTransport,
         String(Int(processedRate.rounded())), String(Int(rawRate.rounded()))].joined(separator: "|")
    }

    enum CodingKeys: String, CodingKey {
        case processedRate = "processed_rate", rawRate = "raw_rate", inputChannels = "input_channels", rawChannel = "raw_channel"
        case maxFramesPerCallback = "max_frames_per_callback"
        case inputDevice = "input_device", outputDevice = "output_device"
        case inputDeviceUID = "input_device_uid", inputTransport = "input_transport"
        case outputDeviceUID = "output_device_uid", outputTransport = "output_transport"
        case processedInputLatency = "processed_input_latency_s", rawInputLatency = "raw_input_latency_s"
    }
}

public enum AudioGraphError: Error, CustomStringConvertible {
    case permissionDenied
    case noInputDevice
    case noOutputDevice
    case hardwareNotReady
    case voiceProcessing(String)
    case start(String)

    public var description: String {
        switch self {
        case .permissionDenied: return "microphone permission denied (System Settings → Privacy & Security → Microphone)"
        case .noInputDevice: return "no audio input device"
        case .noOutputDevice: return "no audio output device"
        case .hardwareNotReady: return "audio hardware reports sample rate 0 (warming up or in transition)"
        case .voiceProcessing(let s): return "voice processing could not be enabled: \(s)"
        case .start(let s): return "engine failed to start: \(s)"
        }
    }
}

/// The realtime graph. Built and torn down on the audio-control queue.
public final class AudioGraph: @unchecked Sendable {
    // @unchecked: every member is touched only on the audio-control queue,
    // except the sinks' rings, which are RT-safe by construction.

    public let processedEngine = AVAudioEngine()
    /// Replaced by a warm restart of the raw tap (`restartRaw`): a starved
    /// second HAL client is not reused.
    public private(set) var rawEngine = AVAudioEngine()
    public let playback: EnginePlaybackSurface
    public private(set) var processed: CaptureSink?
    public private(set) var raw: CaptureSink?
    public private(set) var format: GraphFormat?
    private var observers: [NSObjectProtocol] = []
    private var rawObserver: NSObjectProtocol?
    /// What the raw tap's ring is sized from, kept for a warm restart.
    private var ringSeconds: Double = 0
    private var quantum: Int = 1
    public var onInterruption: (@Sendable (String) -> Void)?
    /// Core Audio missed a real-time I/O deadline on one of the graph's
    /// devices (`kAudioDeviceProcessorOverload`): what the listener hears as a
    /// crackle or a drop-out. Called with "input" or "output" (or both, for one
    /// device that is both), off the render thread.
    public var onOverload: (@Sendable (String) -> Void)?
    private var overloadListeners: [(AudioObjectID, AudioObjectPropertyListenerBlock)] = []
    private let overloadQueue = DispatchQueue(label: "jarvis.audiod.overload")

    public init() {
        playback = EnginePlaybackSurface(engine: processedEngine)
    }

    /// Microphone permission, asked once (a CLI's prompt is attributed to the
    /// binary through its embedded Info.plist).
    public static func microphoneAuthorized() async -> Bool {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: return true
        case .notDetermined: return await AVCaptureDevice.requestAccess(for: .audio)
        default: return false
        }
    }

    /// Build both engines for the CURRENT hardware and start them.
    public func build(config: AudioDaemonConfig) throws -> GraphFormat {
        guard AVCaptureDevice.authorizationStatus(for: .audio) == .authorized else { throw AudioGraphError.permissionDenied }
        guard let inDev = AudioDevices.defaultDevice(input: true) else { throw AudioGraphError.noInputDevice }
        guard let outDev = AudioDevices.defaultDevice(input: false) else { throw AudioGraphError.noOutputDevice }

        // --- processed: VPIO input + Daniel on the same engine
        let input = processedEngine.inputNode
        do { try input.setVoiceProcessingEnabled(true) } catch {
            throw AudioGraphError.voiceProcessing(String(describing: error))
        }
        input.isVoiceProcessingAGCEnabled = config.voiceProcessingAGC
        if #available(macOS 14.0, *) {
            let level: AVAudioVoiceProcessingOtherAudioDuckingConfiguration.Level = {
                switch config.otherAudioDucking {
                case "max": return .max
                case "mid": return .mid
                default: return .min
                }
            }()
            input.voiceProcessingOtherAudioDuckingConfiguration =
                AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: false, duckingLevel: level)
        }
        let pFmt = input.outputFormat(forBus: 0)
        guard pFmt.sampleRate > 0 else { throw AudioGraphError.hardwareNotReady }
        let quantum = Int(processedEngine.outputNode.auAudioUnit.maximumFramesToRender)
        let seconds = config.maxUtteranceSeconds + config.preRollCeilingMs / 1000 + 2
        let pSink = CaptureSink(ring: CaptureRing(seconds: seconds, sampleRate: pFmt.sampleRate, maxCallbackFrames: max(1, quantum)))
        let pNode = AVAudioSinkNode { ts, frames, abl in
            pSink.ingest(abl, frames: frames, hostTime: ts.pointee.mHostTime, sampleTime: ts.pointee.mSampleTime)
            return noErr
        }
        processedEngine.attach(pNode)
        let pMono = AVAudioFormat(standardFormatWithSampleRate: pFmt.sampleRate, channels: 1) ?? pFmt
        processedEngine.connect(input, to: pNode, format: pMono)
        try Self.connectMixerToOutput(processedEngine)    // Daniel's path: player → mixer → VPIO output

        ringSeconds = seconds
        self.quantum = max(1, quantum)
        let (rSink, rFmt) = try connectRaw(rawEngine, config: config)

        processedEngine.prepare()
        rawEngine.prepare()
        do {
            pSink.ring.arm()
            try processedEngine.start()
            rSink.ring.arm()
            try rawEngine.start()
        } catch {
            teardown()
            throw AudioGraphError.start(String(describing: error))
        }
        processed = pSink
        raw = rSink
        let f = GraphFormat(processedRate: pFmt.sampleRate, rawRate: rFmt.sampleRate,
                            inputChannels: Int(rFmt.channelCount), rawChannel: rSink.channel, maxFramesPerCallback: quantum,
                            inputDevice: AudioDevices.name(of: inDev), outputDevice: AudioDevices.name(of: outDev),
                            inputDeviceUID: AudioDevices.uid(of: inDev), inputTransport: AudioDevices.transport(of: inDev),
                            outputDeviceUID: AudioDevices.uid(of: outDev), outputTransport: AudioDevices.transport(of: outDev),
                            processedInputLatency: processedEngine.inputNode.presentationLatency,
                            rawInputLatency: rawEngine.inputNode.presentationLatency)
        format = f
        observe()
        listenForOverloads(input: inDev, output: outDev)
        return f
    }

    private static let overloadAddress = AudioObjectPropertyAddress(
        mSelector: kAudioDeviceProcessorOverload, mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)

    /// Listen for Core Audio's own report of a missed I/O deadline on each device.
    private func listenForOverloads(input: AudioDeviceID, output: AudioDeviceID) {
        let sides: [(AudioDeviceID, String)] = input == output ? [(input, "input+output")]
            : [(input, "input"), (output, "output")]
        for (device, side) in sides {
            var addr = Self.overloadAddress
            let block: AudioObjectPropertyListenerBlock = { [weak self] _, _ in self?.onOverload?(side) }
            if AudioObjectAddPropertyListenerBlock(device, &addr, overloadQueue, block) == noErr {
                overloadListeners.append((device, block))
            }
        }
    }

    private func stopListeningForOverloads() {
        for (device, block) in overloadListeners {
            var addr = Self.overloadAddress
            AudioObjectRemovePropertyListenerBlock(device, &addr, overloadQueue, block)
        }
        overloadListeners.removeAll()
    }

    /// The raw tap: a second HAL client on the CURRENT input device, no
    /// processing, in the device's own format (no engine conversion between
    /// the microphone and the ring; the sink keeps one physical channel, see
    /// CaptureSink). One builder for the first build and every warm restart.
    private func connectRaw(_ engine: AVAudioEngine, config: AudioDaemonConfig) throws -> (CaptureSink, AVAudioFormat) {
        let rInput = engine.inputNode
        let rFmt = rInput.outputFormat(forBus: 0)
        guard rFmt.sampleRate > 0 else { throw AudioGraphError.hardwareNotReady }
        let rSink = CaptureSink(ring: CaptureRing(seconds: ringSeconds, sampleRate: rFmt.sampleRate, maxCallbackFrames: quantum),
                                channel: min(config.rawChannel, Int(rFmt.channelCount) - 1))
        let rNode = AVAudioSinkNode { ts, frames, abl in
            rSink.ingest(abl, frames: frames, hostTime: ts.pointee.mHostTime, sampleTime: ts.pointee.mSampleTime)
            return noErr
        }
        engine.attach(rNode)
        engine.connect(rInput, to: rNode, format: rFmt)
        return (rSink, rFmt)
    }

    /// Warm restart of a starved raw tap (`EarEvent.rawTapStalled`): a fresh
    /// engine on the current input device, a new ring sized from ITS format,
    /// started; the processed tap and Daniel's output are untouched. On
    /// failure the old engine is already gone and the raw tap is absent until
    /// the caller retries. Audio-control queue only.
    public func restartRaw(config: AudioDaemonConfig) throws -> CaptureSink {
        if let o = rawObserver { NotificationCenter.default.removeObserver(o) }
        rawObserver = nil
        rawEngine.stop()
        raw = nil
        let engine = AVAudioEngine()
        rawEngine = engine
        let (sink, rFmt) = try connectRaw(engine, config: config)
        engine.prepare()
        do {
            sink.ring.arm()
            try engine.start()
        } catch {
            engine.stop()
            throw AudioGraphError.start(String(describing: error))
        }
        raw = sink
        if var f = format {
            f.rawRate = rFmt.sampleRate
            f.inputChannels = Int(rFmt.channelCount)
            f.rawChannel = sink.channel
            format = f
        }
        observeRaw()
        return sink
    }

    private func observe() {
        let nc = NotificationCenter.default
        observers.append(nc.addObserver(forName: .AVAudioEngineConfigurationChange, object: processedEngine, queue: nil) { [weak self] _ in
            self?.onInterruption?("configuration_change")
        })
        observeRaw()
    }

    private func observeRaw() {
        rawObserver = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange,
                                                             object: rawEngine, queue: nil) { [weak self] _ in
            self?.onInterruption?("configuration_change")
        }
    }

    /// The format the main mixer feeds the output node with: built FRESH from
    /// the hardware's rate and channel count, never the object the output
    /// node reports.
    ///
    /// MEASURED on the operator's Mac (macOS 26.6.2, MacBook Pro mic and
    /// speakers, 48 kHz): with voice processing on, an engine whose main mixer
    /// is connected to the output node with the IMPLICIT format — the one
    /// `mainMixerNode` creates on first access, which is
    /// `outputNode.inputFormat(forBus: 0)` (2 ch 48 kHz Float32 deinterleaved)
    /// — fails `start()` with -10875 (`PerformCommand(*outputNode,
    /// kAUInitialize)`). Passing that same reported object explicitly fails
    /// too; a format constructed with `standardFormatWithSampleRate:channels:`
    /// from the same numbers starts. The reported object carries something
    /// the VPIO output unit rejects (most likely its channel layout), so the
    /// connection is always made with a fresh one, derived at run time from
    /// whatever device is current — including after every configuration
    /// change, since each rebuild calls this again.
    ///
    /// `standardFormatWithSampleRate:channels:` exists only for 1 and 2
    /// channels; a multichannel output (an interface with more outputs) gets a
    /// fresh DISCRETE layout of the same count — still built here, never the
    /// reported one.
    public static func mixerToOutputFormat(hardware hw: AVAudioFormat) -> AVAudioFormat? {
        guard hw.sampleRate > 0, hw.channelCount > 0 else { return nil }
        if hw.channelCount <= 2 {
            return AVAudioFormat(standardFormatWithSampleRate: hw.sampleRate, channels: hw.channelCount)
        }
        guard let layout = AVAudioChannelLayout(layoutTag: kAudioChannelLayoutTag_DiscreteInOrder | hw.channelCount) else {
            return nil
        }
        return AVAudioFormat(standardFormatWithSampleRate: hw.sampleRate, channelLayout: layout)
    }

    /// Connect `engine.mainMixerNode → engine.outputNode` explicitly with
    /// `mixerToOutputFormat` (see there for why the implicit link fails).
    public static func connectMixerToOutput(_ engine: AVAudioEngine) throws {
        let hw = engine.outputNode.outputFormat(forBus: 0)
        guard let fmt = mixerToOutputFormat(hardware: hw) else {
            throw hw.sampleRate > 0 ? AudioGraphError.noOutputDevice : AudioGraphError.hardwareNotReady
        }
        engine.connect(engine.mainMixerNode, to: engine.outputNode, format: fmt)
    }

    public var isRunning: Bool { processedEngine.isRunning && rawEngine.isRunning }

    /// Stop both engines and give both audio units back, so that nothing of
    /// this graph keeps the microphone running; the engines themselves go with
    /// the last reference to it. Voice processing is switched off first: that
    /// unit is what shares the device. Audio-control queue only.
    public func dispose() {
        let built = format != nil
        teardown()
        guard built else { return }                    // asking an engine for its input would open the device
        try? processedEngine.inputNode.setVoiceProcessingEnabled(false)
        processedEngine.reset()
        rawEngine.reset()
    }

    public func teardown() {
        for o in observers { NotificationCenter.default.removeObserver(o) }
        observers.removeAll()
        if let o = rawObserver { NotificationCenter.default.removeObserver(o) }
        rawObserver = nil
        stopListeningForOverloads()
        processedEngine.stop()
        rawEngine.stop()
        playback.player.stop()
        processed = nil
        raw = nil
        format = nil
    }
}

/// Core Audio device facts (default devices, names, presence).
public enum AudioDevices {
    public struct Device: Codable, Sendable, Equatable {
        public var id: UInt32
        public var name: String
        public var inputChannels: Int
        public var outputChannels: Int
        public var uid: String = ""
        public var transport: String = ""
        enum CodingKeys: String, CodingKey {
            case id, name, uid, transport, inputChannels = "input_channels", outputChannels = "output_channels"
        }
    }

    public static func defaultDevice(input: Bool) -> AudioDeviceID? {
        var id = AudioDeviceID(0)
        var size = UInt32(MemoryLayout<AudioDeviceID>.size)
        var addr = AudioObjectPropertyAddress(
            mSelector: input ? kAudioHardwarePropertyDefaultInputDevice : kAudioHardwarePropertyDefaultOutputDevice,
            mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        let st = AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &id)
        guard st == noErr, id != kAudioObjectUnknown else { return nil }
        return channels(of: id, input: input) > 0 ? id : nil
    }

    public static func name(of id: AudioDeviceID) -> String {
        var name: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        var addr = AudioObjectPropertyAddress(mSelector: kAudioObjectPropertyName,
                                              mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &name) == noErr, let n = name else { return "?" }
        return n.takeRetainedValue() as String
    }

    /// Whether any process has the device running; nil when it does not say.
    public static func inUse(_ id: AudioDeviceID) -> Bool? {
        var running: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        var addr = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyDeviceIsRunningSomewhere,
                                              mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &running) == noErr else { return nil }
        return running != 0
    }

    /// The device's persistent UID (`kAudioDevicePropertyDeviceUID`), "" if unreadable.
    public static func uid(of id: AudioDeviceID) -> String {
        var uid: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        var addr = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyDeviceUID,
                                              mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &uid) == noErr, let u = uid else { return "" }
        return u.takeRetainedValue() as String
    }

    /// How the device is attached, named from Core Audio's transport type.
    public static func transport(of id: AudioDeviceID) -> String {
        var t: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        var addr = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyTransportType,
                                              mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &t) == noErr else { return "unknown" }
        return transportName(t)
    }

    /// Core Audio's transport four-character codes, by name.
    public static func transportName(_ t: UInt32) -> String {
        switch t {
        case kAudioDeviceTransportTypeBuiltIn: return "built_in"
        case kAudioDeviceTransportTypeBluetooth: return "bluetooth"
        case kAudioDeviceTransportTypeBluetoothLE: return "bluetooth_le"
        case kAudioDeviceTransportTypeUSB: return "usb"
        case kAudioDeviceTransportTypeAggregate: return "aggregate"
        case kAudioDeviceTransportTypeVirtual: return "virtual"
        case kAudioDeviceTransportTypeAirPlay: return "airplay"
        case kAudioDeviceTransportTypeContinuityCaptureWired, kAudioDeviceTransportTypeContinuityCaptureWireless:
            return "continuity"
        case kAudioDeviceTransportTypeHDMI: return "hdmi"
        case kAudioDeviceTransportTypeDisplayPort: return "displayport"
        case kAudioDeviceTransportTypeThunderbolt: return "thunderbolt"
        case kAudioDeviceTransportTypeFireWire: return "firewire"
        case kAudioDeviceTransportTypePCI: return "pci"
        case 0: return "unknown"
        default: return "other"
        }
    }

    public static func channels(of id: AudioDeviceID, input: Bool) -> Int {
        var addr = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreamConfiguration,
                                              mScope: input ? kAudioDevicePropertyScopeInput : kAudioDevicePropertyScopeOutput,
                                              mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(id, &addr, 0, nil, &size) == noErr, size > 0 else { return 0 }
        let raw = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: MemoryLayout<AudioBufferList>.alignment)
        defer { raw.deallocate() }
        guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, raw) == noErr else { return 0 }
        let list = UnsafeMutableAudioBufferListPointer(raw.assumingMemoryBound(to: AudioBufferList.self))
        return list.reduce(0) { $0 + Int($1.mNumberChannels) }
    }

    /// Every device, for `jarvis-audiod devices --json` (the supervisor's
    /// evidence of whether this Mac has a microphone and a speaker at all).
    public static func all() -> [Device] {
        var addr = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDevices,
                                              mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size) == noErr else { return [] }
        var ids = [AudioDeviceID](repeating: 0, count: Int(size) / MemoryLayout<AudioDeviceID>.size)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &ids) == noErr else { return [] }
        return ids.map { Device(id: $0, name: name(of: $0), inputChannels: channels(of: $0, input: true),
                                outputChannels: channels(of: $0, input: false), uid: uid(of: $0),
                                transport: transport(of: $0)) }
    }
}

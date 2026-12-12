//  StopFade.swift
//  JARVISAudio
//
//  The gain stage between Daniel's player and the mixer -- the voice's
//  envelope. When he is stopped or paused his voice fades to silence over a
//  few milliseconds instead of being cut at whatever sample the render had
//  reached (a step from the signal's value to zero, heard as a pop); when he
//  goes on after a pause it fades back in.
//
//  WHY A UNIT OF OUR OWN
//  ---------------------
//  `AVAudioPlayerNode.stop()` drops the schedule at the next render quantum;
//  nothing that is scheduled can be replaced without it. A fade therefore has
//  to be applied to the samples as they are rendered, by something in the
//  render path whose gain this daemon controls to the frame. A mixer's volume
//  is not that (what it does with a change inside a quantum is Core Audio's
//  own business). So the player renders through `StopFadeUnit`: an effect
//  that passes audio through untouched until it is armed, then applies
//  `jarvis_stop_fade` (JARVISAudioRT: the raised cosine, the end on a zero
//  crossing) across the quanta that follow, and says exactly where it began
//  and when it reached silence -- which is what lets the mouth keep Daniel's
//  echo reference true to what left the speaker.
//
//  A PAUSE IS HELD HERE, NOT IN THE PLAYER
//  ---------------------------------------
//  `AVAudioPlayerNode.pause()` takes effect at a quantum the control thread
//  cannot choose: faded out first, the player would run on past the silence
//  until it was paused, and on resume those frames would be missing -- a
//  clipped syllable. So the unit holds the playhead itself, to the frame: once
//  the voice is silent it stops pulling the player, keeps the frames it had
//  pulled and not played, and pulls with a clock of its own (the output's
//  sample time less the frames held). The player never sees the pause; on
//  resume the voice goes on with the exact frame after the last one played
//  (measured: with the output's own clock it skips as many frames as were
//  held; with the unit's it skips none). `jarvis_stop_fade` (JARVISAudioRT)
//  decides all of it; this file moves the samples.
//
//  The render block touches only memory allocated before rendering starts and
//  C atomics: no allocation, no lock, no object of the Swift runtime.

@preconcurrency import AVFoundation
import AudioToolbox
import Foundation
import JARVISAudioRT

/// What the render block reads: allocated with the render resources, never
/// while rendering.
private struct StopFadeResources {
    var channels: Int = 0
    var capacity: Int = 0
    /// One block of `capacity` frames per channel, and the list handed upstream.
    var storage: UnsafeMutablePointer<Float>? = nil
    var list: UnsafeMutablePointer<AudioBufferList>? = nil
    var gains: UnsafeMutablePointer<Float>? = nil
    /// Frames pulled and not played, per channel: what a pause holds.
    var kept: UnsafeMutablePointer<Float>? = nil
    /// The quantum as it was before the envelope, per channel (while a pause may begin in it).
    var before: UnsafeMutablePointer<Float>? = nil
    /// Host-clock ticks one frame lasts: a pull whose frames are played after
    /// held ones carries the host time at which THEY are played.
    var ticksPerFrame: Double = 0
}

public final class StopFadeUnit: AUAudioUnit, @unchecked Sendable {
    // @unchecked: its buses and resources change only while it is not
    // rendering (the audio-control queue); the render thread and the control
    // thread share `fade` alone, through its atomics.

    public static let componentDescription = AudioComponentDescription(
        componentType: kAudioUnitType_Effect,
        componentSubType: 0x6A73_6664,           // 'jsfd'
        componentManufacturer: 0x4A52_5653,      // 'JRVS'
        componentFlags: 0, componentFlagsMask: 0)

    private static let registration: Void = {
        AUAudioUnit.registerSubclass(StopFadeUnit.self, as: componentDescription,
                                     name: "JARVIS: Stop Fade", version: 1)
    }()

    /// Make the unit instantiable in this process (idempotent).
    public static func register() { _ = registration }

    /// The formats it renders: deinterleaved 32-bit float, as the engine connects its nodes.
    public static func supports(_ f: AVAudioFormat) -> Bool {
        f.commonFormat == .pcmFormatFloat32 && !f.isInterleaved && f.channelCount >= 1 && f.sampleRate > 0
    }

    let fade: UnsafeMutablePointer<jarvis_stop_fade>
    private let resources: UnsafeMutablePointer<StopFadeResources>
    private let inputBus: AUAudioUnitBus
    private let outputBus: AUAudioUnitBus
    private var inputArray: AUAudioUnitBusArray!
    private var outputArray: AUAudioUnitBusArray!

    public override init(componentDescription: AudioComponentDescription,
                         options: AudioComponentInstantiationOptions = []) throws {
        fade = .allocate(capacity: 1)
        jarvis_stop_fade_init(fade)
        resources = .allocate(capacity: 1)
        resources.initialize(to: StopFadeResources())
        // The engine sets the real format when it connects the unit.
        let placeholder = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!
        inputBus = try AUAudioUnitBus(format: placeholder)
        outputBus = try AUAudioUnitBus(format: placeholder)
        try super.init(componentDescription: componentDescription, options: options)
        inputArray = AUAudioUnitBusArray(audioUnit: self, busType: .input, busses: [inputBus])
        outputArray = AUAudioUnitBusArray(audioUnit: self, busType: .output, busses: [outputBus])
    }

    deinit {
        Self.free(resources)
        resources.deinitialize(count: 1)
        resources.deallocate()
        fade.deallocate()
    }

    public override var inputBusses: AUAudioUnitBusArray { inputArray }
    public override var outputBusses: AUAudioUnitBusArray { outputArray }

    private static func free(_ r: UnsafeMutablePointer<StopFadeResources>) {
        r.pointee.storage?.deallocate()
        r.pointee.gains?.deallocate()
        r.pointee.kept?.deallocate()
        r.pointee.before?.deallocate()
        if let list = r.pointee.list { Darwin.free(list) }
        r.pointee = StopFadeResources()
    }

    public override func allocateRenderResources() throws {
        let f = inputBus.format
        guard Self.supports(f), outputBus.format.sampleRate == f.sampleRate,
              outputBus.format.channelCount == f.channelCount, Self.supports(outputBus.format) else {
            throw NSError(domain: NSOSStatusErrorDomain, code: Int(kAudioUnitErr_FormatNotSupported))
        }
        Self.free(resources)
        let channels = Int(f.channelCount), capacity = Int(maximumFramesToRender)
        let storage = UnsafeMutablePointer<Float>.allocate(capacity: channels * capacity)
        storage.initialize(repeating: 0, count: channels * capacity)
        let gains = UnsafeMutablePointer<Float>.allocate(capacity: capacity)
        gains.initialize(repeating: 1, count: capacity)
        let kept = UnsafeMutablePointer<Float>.allocate(capacity: channels * capacity)
        kept.initialize(repeating: 0, count: channels * capacity)
        let before = UnsafeMutablePointer<Float>.allocate(capacity: channels * capacity)
        before.initialize(repeating: 0, count: channels * capacity)
        // Whatever was held belonged to the connection that is being replaced.
        jarvis_stop_fade_release(fade)
        let bytes = MemoryLayout<AudioBufferList>.size + max(0, channels - 1) * MemoryLayout<AudioBuffer>.size
        let list = malloc(bytes)!.bindMemory(to: AudioBufferList.self, capacity: 1)
        list.pointee.mNumberBuffers = UInt32(channels)
        resources.pointee = StopFadeResources(channels: channels, capacity: capacity, storage: storage,
                                              list: list, gains: gains, kept: kept, before: before,
                                              ticksPerFrame: Double(HostClock.ticks(ofSeconds: 1000)) / 1000 / f.sampleRate)
        try super.allocateRenderResources()
    }

    public override func deallocateRenderResources() {
        super.deallocateRenderResources()
        Self.free(resources)
    }

    public override var internalRenderBlock: AUInternalRenderBlock {
        let fade = self.fade, resources = self.resources
        return { actionFlags, timestamp, frameCount, _, outputData, _, pullInputBlock in
            let r = resources.pointee
            guard let pull = pullInputBlock else { return kAudioUnitErr_NoConnection }
            guard let storage = r.storage, let list = r.list, let gains = r.gains, let kept = r.kept,
                  let before = r.before, r.channels > 0 else {
                return kAudioUnitErr_Uninitialized
            }
            let n = Int(frameCount)
            guard n <= r.capacity else { return kAudioUnitErr_TooManyFramesToProcess }
            let size = MemoryLayout<Float>.size
            let bytes = n * size
            // What this quantum is made of: frames the unit holds from a
            // pause, then frames pulled from the player -- or nothing pulled
            // at all, while it is holding.
            let plan = jarvis_stop_fade_plan(fade, Int64(n))
            let held = Int(plan.kept), fromHeld = Int(plan.carry), pulled = Int(plan.pull)
            guard held <= r.capacity, fromHeld + pulled <= n else { return kAudioUnitErr_TooManyFramesToProcess }
            // The quantum is assembled in this unit's own blocks, silent
            // before anything is put there: a player that is paused, or has
            // nothing scheduled, may answer "silence" (or an error) WITHOUT
            // writing a sample, and what was in the block from the last
            // quantum must not be played again as if it were his voice.
            var silent = true
            let input = UnsafeMutableAudioBufferListPointer(list)
            for c in 0..<r.channels {
                let own = UnsafeMutableRawPointer(storage + c * r.capacity)
                memset(own, 0, bytes)
                if fromHeld > 0 {
                    let line = UnsafeMutableRawPointer(kept + c * r.capacity)
                    memcpy(own, line, fromHeld * size)
                    memmove(line, line + fromHeld * size, (held - fromHeld) * size)
                }
                input[c] = AudioBuffer(mNumberChannels: 1, mDataByteSize: UInt32(pulled * size),
                                       mData: own + fromHeld * size)
            }
            if fromHeld > 0 { silent = false }
            let outputSample = Int64(timestamp.pointee.mSampleTime.rounded())
            if pulled > 0 {
                // The player is pulled with the unit's own clock: it does not
                // see the frames a pause held, and goes on with the next one.
                var at = timestamp.pointee
                at.mSampleTime = Double(outputSample - plan.offset)
                if fromHeld > 0 { at.mHostTime = at.mHostTime &+ UInt64(Double(fromHeld) * r.ticksPerFrame) }
                var flags = AudioUnitRenderActionFlags()
                let status = pull(&flags, &at, AUAudioFrameCount(pulled), 0, list)
                if status == noErr && !flags.contains(.unitRenderAction_OutputIsSilence) {
                    silent = false
                    // An upstream node may answer with blocks of its own: the
                    // audio is read from where the list points afterwards.
                    for c in 0..<r.channels {
                        let own = UnsafeMutableRawPointer(storage + c * r.capacity) + fromHeld * size
                        if let source = input[c].mData, source != own { memmove(own, source, pulled * size) }
                    }
                }
            }
            if plan.keep != 0 {
                for c in 0..<r.channels { memcpy(before + c * r.capacity, storage + c * r.capacity, bytes) }
            }
            let output = UnsafeMutableAudioBufferListPointer(outputData)
            var applied: Int32 = 0
            var keptFrom: Int64 = -1
            for c in 0..<min(r.channels, output.count) {
                let own = UnsafeMutableRawPointer(storage + c * r.capacity)
                // Where this channel's result goes: the host's block when it
                // gave one, else this unit's own. Never an upstream block: the
                // audio is changed here, and only memory that is this unit's
                // (or the host's for this render) may be written.
                let destination = output[c].mData ?? own
                if silent {
                    memset(destination, 0, bytes)
                } else if destination != own {
                    memmove(destination, own, bytes)
                }
                output[c].mData = destination
                output[c].mDataByteSize = UInt32(bytes)
                let samples = destination.assumingMemoryBound(to: Float.self)
                // The envelope runs on silence too: its frames pass all the same.
                if c == 0 {
                    applied = jarvis_stop_fade_render(fade, samples, Int64(n), outputSample - plan.offset - plan.kept,
                                                      timestamp.pointee.mHostTime, gains, &keptFrom)
                } else if applied != 0 {
                    jarvis_fade_scale(samples, gains, Int64(n))
                }
            }
            if keptFrom >= 0 {
                // A pause began inside this quantum: its frames from there on
                // were not played. They are held, in front of what was still held.
                let fresh = n - Int(keptFrom), still = held - fromHeld
                if fresh + still <= r.capacity {
                    for c in 0..<r.channels {
                        let line = UnsafeMutableRawPointer(kept + c * r.capacity)
                        memmove(line + fresh * size, line, still * size)
                        memcpy(line, UnsafeMutableRawPointer(before + c * r.capacity) + Int(keptFrom) * size, fresh * size)
                    }
                }
            }
            if silent { actionFlags.pointee.insert(.unitRenderAction_OutputIsSilence) }
            // A player with nothing to give is silence, not a failure of this unit.
            return noErr
        }
    }
}

/// The unit as the playback surface holds it: a node for the engine, and the
/// control thread's side of the fade. Audio-control queue only.
final class StopFadeStage {
    let node: AVAudioUnitEffect
    private let unit: StopFadeUnit

    /// nil when this process cannot make the unit (the surface then stops as it always did).
    init?() {
        StopFadeUnit.register()
        let node = AVAudioUnitEffect(audioComponentDescription: StopFadeUnit.componentDescription)
        guard let unit = node.auAudioUnit as? StopFadeUnit else { return nil }
        self.node = node
        self.unit = unit
    }

    /// Fade to silence from the next rendered frame, over `frames` (ending
    /// early on a zero crossing inside the last `snap`) -- a stop: the player
    /// goes on being pulled until it is stopped.
    func arm(frames: Int, snap: Int) { jarvis_stop_fade_arm(unit.fade, Int64(max(0, frames)), Int64(max(0, snap))) }

    /// The same fade, then HOLD: the player is not pulled again until `resume`,
    /// and goes on from the frame after the last one played -- a pause.
    func hold(frames: Int, snap: Int) { jarvis_stop_fade_hold(unit.fade, Int64(max(0, frames)), Int64(max(0, snap))) }

    /// Go on from the held frame, fading in over `frames`.
    func resume(frames: Int) { jarvis_stop_fade_resume(unit.fade, Int64(max(0, frames))) }

    /// Pass audio through again; what was held is dropped (its player was stopped).
    func release() { jarvis_stop_fade_release(unit.fade) }

    /// The fade to silence: where it began (the player's node sample time of
    /// its first frame), the level it began from, and how many frames were
    /// played before silence -- nil until it has reached silence.
    var outcome: (startSample: Int64, hostTime: UInt64, carried: Int, from: Float)? {
        let carried = jarvis_atomic_load_acquire(&unit.fade.pointee.carried)
        let start = jarvis_atomic_load_acquire(&unit.fade.pointee.start_sample)
        guard carried >= 0, start != Int64.min else { return nil }
        return (start, UInt64(bitPattern: jarvis_atomic_load_acquire(&unit.fade.pointee.start_host)), Int(carried),
                jarvis_bits_float(jarvis_atomic_load_acquire(&unit.fade.pointee.start_gain)))
    }

    /// The fade to silence as far as it is known while it runs: where it began
    /// and from what level -- nil until its first frame has been rendered.
    var begun: (startSample: Int64, from: Float)? {
        let start = jarvis_atomic_load_acquire(&unit.fade.pointee.start_sample)
        guard start != Int64.min else { return nil }
        return (start, jarvis_bits_float(jarvis_atomic_load_acquire(&unit.fade.pointee.start_gain)))
    }

    /// The fade back in: where it began (node sample time) and the level it
    /// began from -- nil until its first frame has been rendered.
    var resumed: (startSample: Int64, from: Float)? {
        let start = jarvis_atomic_load_acquire(&unit.fade.pointee.in_sample)
        guard start != Int64.min else { return nil }
        return (start, jarvis_bits_float(jarvis_atomic_load_acquire(&unit.fade.pointee.in_gain)))
    }
}

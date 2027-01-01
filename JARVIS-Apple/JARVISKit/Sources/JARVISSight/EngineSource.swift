//  EngineSource.swift
//  JARVISSight
//
//  The capture engine as the service's source. What waits for macOS runs on
//  this source's own queue, in order; the service's queue never waits.
//
//  `quarantine` cannot take its turn behind a change that is waiting: it goes
//  straight to the engine. The lock keeps the stream alive under it.

#if os(macOS)
import CSightCapture
import Foundation

public final class EngineSource: CaptureSource, @unchecked Sendable {
    /// What one stream's callbacks are given: they may outlive the call that made them.
    private final class Listener: Sendable {
        let report: @Sendable (SourceReport) -> Void
        let say: @Sendable (String) -> Void
        let watch: ChangeWatch?                        // nil: changes of the screen are not told

        init(_ plan: CapturePlan, report: @escaping @Sendable (SourceReport) -> Void, say: @escaping @Sendable (String) -> Void) {
            (self.report, self.say) = (report, say)
            watch = plan.events.map {
                ChangeWatch($0, framesPerSecond: plan.framesPerSecond, clock: { SightClock.nowNs },
                            after: { ms, work in
                                DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: .now() + ms / 1000, execute: work)
                            },
                            tell: { report(.drew($0)) }, ask: { report(.hiddenDue) })
            }
        }
    }

    private let work = DispatchQueue(label: "com.jarvis-sightd.capture", qos: .userInitiated)
    private let ending: DispatchGroup
    private let wakeDirectory: URL
    private let say: @Sendable (String) -> Void
    private let lock = NSLock()
    private var capture: OpaquePointer?                // guarded by `lock`; replaced and freed on `work`
    private var listener: Listener?                    // on `work` only
    private var changeTimeoutMs: UInt32 = 0            // on `work` only

    /// *ending*: entered until this source's stop is done, for a process about
    /// to end. *wakeDirectory*: where the ring's reader finds its wake channel.
    public init(ending: DispatchGroup, wakeDirectory: URL, say: @escaping @Sendable (String) -> Void) {
        self.ending = ending
        self.wakeDirectory = wakeDirectory
        self.say = say
    }

    public func open(_ plan: CapturePlan, report: @escaping @Sendable (SourceReport) -> Void) {
        work.async { [self] in
            let heard = Listener(plan, report: report, say: say)
            let made = plan.ring.withCString { ring in
                wakeDirectory.path.withCString { folder in
                    var native = sight_plan(ring: ring, wake_dir: folder, window: plan.window, display: plan.display,
                                            frames_per_second: Int32(plan.framesPerSecond),
                                            skip_idle_frames: plan.skipIdleFrames, list_timeout_ms: plan.listTimeoutMs)
                    return sight_capture_open(&native, Self.events(for: heard))
                }
            }
            listener = heard
            changeTimeoutMs = plan.changeTimeoutMs
            lock.withLock { capture = made }
        }
    }

    public func applications(_ told: @escaping @Sendable ([RunningApplication]?) -> Void) {
        work.async { [self] in
            guard let capture = running else { return told(nil) }
            var found: [RunningApplication] = []
            let said = withUnsafeMutablePointer(to: &found) { list in
                sight_capture_applications(capture, list) { context, bundle, pid in
                    context!.assumingMemoryBound(to: [RunningApplication].self).pointee
                        .append(RunningApplication(bundle: String(cString: bundle!), pid: pid))
                }
            }
            told(said ? found : nil)
        }
    }

    public func start(_ scope: CaptureScope) {
        change(scope) { sight_capture_start($0, $1, $2) }
    }

    public func rescope(_ scope: CaptureScope) {
        change(scope) { [self] in sight_capture_rescope($0, $1, changeTimeoutMs, $2) }
    }

    public func rate(_ framesPerSecond: Int, _ told: @escaping @Sendable (Bool) -> Void) {
        work.async { [self] in
            let taken = running.map { sight_capture_set_rate($0, Int32(framesPerSecond), changeTimeoutMs) } ?? false
            if taken { listener?.watch?.rate(framesPerSecond) }
            told(taken)
        }
    }

    private typealias Change = @Sendable (OpaquePointer, UnsafePointer<sight_scope>, UnsafeMutablePointer<UInt64>) -> sight_outcome

    /// A start or a change of the filter, and how it ended.
    private func change(_ scope: CaptureScope, _ make: @escaping Change) {
        work.async { [self] in
            guard let capture = running, let listener else { return }
            var epoch: UInt64 = 0
            let outcome = scope.withNative { make(capture, $0, &epoch) }
            listener.report(outcome.report(epoch))
        }
    }

    public func quarantine() {
        lock.withLock { if let capture { sight_capture_quarantine(capture) } }
    }

    public func hide(_ set: HiddenSet) { work.async { [self] in listener?.watch?.hide(set) } }

    public func takeNow() {
        work.async { [self] in if let capture = running { sight_capture_take_now(capture) } }
    }

    public func seed(_ epoch: UInt64) {
        work.async { [self] in if let capture = running { sight_capture_seed(capture, epoch) } }
    }

    public func stop() {
        work.async(group: ending) { [self] in
            let ended = lock.withLock { () -> OpaquePointer? in
                defer { capture = nil }
                return capture
            }
            if let ended { sight_capture_close(ended) }
            listener = nil                              // no event comes after the stop returned
        }
    }

    private var running: OpaquePointer? { lock.withLock { capture } }

    private static func events(for listener: Listener) -> sight_events {
        func heard(_ context: UnsafeMutableRawPointer?) -> Listener {
            Unmanaged<Listener>.fromOpaque(context!).takeUnretainedValue()
        }
        return sight_events(
            context: Unmanaged.passUnretained(listener).toOpaque(),
            kept: { heard($0).report(.frame($1)) },
            changed: { heard($0).watch?.drew($1!.pointee) },
            stopped: { heard($0).report(.failed(sight_outcome_of($1).reason)) },
            said: { heard($0).say(String(cString: $1!)) })
    }
}

extension ChangeWatch {
    /// A picture the engine tells of, hashed while its pixels are there.
    func drew(_ said: sight_change) {
        let boxes = (0..<said.box_count).map { i -> Box in
            let b = said.boxes[i]
            return Box(x: b.x, y: b.y, width: b.width, height: b.height)
        }
        let change = WindowChange(epoch: said.epoch, shownNs: said.shown_ns, boxes: boxes, whole: said.whole)
        drew(DrawnChange(change: change, width: said.width, height: said.height), EnginePicture(picture: said.picture))
    }
}

/// The engine's picture, there only while it tells of it.
private struct EnginePicture: Picture {
    let picture: OpaquePointer

    func hash(_ place: Box) -> UInt64? {
        let hash = sight_picture_hash(picture, place.native)
        return hash == 0 ? nil : hash
    }

    func isNoise(_ place: Box, levels: Int) -> Bool { sight_picture_is_noise(picture, place.native, Int32(levels)) }
    func keep(_ place: Box) { sight_picture_keep(picture, place.native) }
}

private extension Box {
    var native: sight_box { sight_box(x: x, y: y, width: width, height: height) }
}

extension sight_outcome {
    var reason: SightReason {
        switch self {
        case SIGHT_NOT_PERMITTED: return .permissionMissing
        case SIGHT_USER_STOPPED: return .userStopped
        case SIGHT_NOTHING_SHOWN: return .everythingExcluded
        default: return .streamError
        }
    }

    func report(_ epoch: UInt64) -> SourceReport { self == SIGHT_APPLIED ? .applied(epoch) : .failed(reason) }
}

extension CaptureScope {
    /// The scope as the engine takes it, for the length of *body*.
    func withNative<T>(_ body: (UnsafePointer<sight_scope>) -> T) -> T {
        let names = applications.sorted().map { strdup($0) }
        defer { names.forEach { free($0) } }
        return names.map { UnsafePointer($0) }.withUnsafeBufferPointer { applications in
            exceptWindows.sorted().withUnsafeBufferPointer { windows in
                var scope = sight_scope(applications: applications.baseAddress, application_count: applications.count,
                                        except_windows: windows.baseAddress, except_count: windows.count)
                return body(&scope)
            }
        }
    }
}
#endif

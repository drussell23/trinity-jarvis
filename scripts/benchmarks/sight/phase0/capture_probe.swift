// capture_probe -- a measuring helper of the sight benchmark (phase0 layouts, desktop, memory). Not
// production code. Built with probe_common.swift.
//
// It holds the screen in one of three ways, for as long as it is told, so the harness can read what
// that costs (this process's CPU and footprint, from outside):
//
//   mode ring          one stream at `scale` pixels per point; every complete frame is copied into
//                      a ring of `slots` buffers (what a frame ring does).
//   mode surface_crop  that same ring at `scale`, AND one stream at `surface_scale` of which only
//                      the newest surface is held (never copied); `crops_per_s` times a second a
//                      `crop_w` x `crop_h` point region of it is cut out on the GPU.
//   mode hold          one stream at `scale` of which the first `hold` surfaces are kept (never copied):
//                      whose memory grows then says who the shared pictures are charged to.
//
// What it looks at (`look_at`):
//
//   window             ONE window, of the app whose bundle id is given (the benchmark's own test
//                      window): any other window is refused.
//   display            the main display, and only when the harness was told so by the operator:
//                      `filter` allowlist shows the apps in `apps` and nothing else (today's scope),
//                      whole_desktop leaves nothing out (Tier 1 W1).
//
// No pixel is written to disk or leaves this process: what is said of a frame is that it came, and
// how much of it the capture source calls changed.
//
// It speaks JSON lines on stdout. ring / surface_crop: {"ready": ...} once it is capturing,
// {"done": ...} after "stop" arrives on stdin. hold: {"stage": ...} at each stage, going on at "go".
// It leaves when stdin closes.
import CoreImage
import CoreMedia
import CoreVideo
import Foundation
import IOSurface
import Metal
import ScreenCaptureKit

func facts(_ buffer: CMSampleBuffer) -> [SCStreamFrameInfo: Any] {
    let all = CMSampleBufferGetSampleAttachmentsArray(buffer, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]]
    return all?.first ?? [:]
}

func complete(_ buffer: CMSampleBuffer) -> Bool {
    guard let raw = facts(buffer)[.status] as? Int, let status = SCFrameStatus(rawValue: raw) else { return false }
    return status == .complete
}

/// The share of a frame of *pixels* its source calls changed (its rectangles added up, at most all of
/// it); nil when the source does not say.
func changedShare(_ buffer: CMSampleBuffer, of pixels: CVPixelBuffer) -> Double? {
    guard let rects = facts(buffer)[.dirtyRects] as? [CFDictionary] else { return nil }
    let whole = Double(CVPixelBufferGetWidth(pixels) * CVPixelBufferGetHeight(pixels))
    let changed = rects.compactMap { CGRect(dictionaryRepresentation: $0) }.reduce(0.0) { $0 + Double($1.width * $1.height) }
    return whole > 0 ? min(1.0, changed / whole) : nil
}

/// Copies every complete frame into the next of a ring of buffers.
final class RingKeeper: NSObject, SCStreamOutput {
    private var slots: [UnsafeMutableRawPointer?]
    private var slotBytes = 0
    private var next = 0
    private(set) var delivered = 0
    private(set) var copied = 0
    private(set) var said = 0                              // frames whose source said what changed
    private(set) var changed = 0.0                         // those frames' changed shares, added up

    init(slots count: Int) {
        slots = Array(repeating: nil, count: count)
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer buffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen else { return }
        delivered += 1
        guard complete(buffer), let pixels = buffer.imageBuffer else { return }
        if let share = changedShare(buffer, of: pixels) {
            said += 1
            changed += share
        }
        CVPixelBufferLockBaseAddress(pixels, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pixels, .readOnly) }
        let bytes = CVPixelBufferGetBytesPerRow(pixels) * CVPixelBufferGetHeight(pixels)
        guard let base = CVPixelBufferGetBaseAddress(pixels) else { return }
        if bytes != slotBytes {
            slots.indices.forEach { slots[$0]?.deallocate(); slots[$0] = nil }
            slotBytes = bytes
        }
        if slots[next] == nil {
            slots[next] = UnsafeMutableRawPointer.allocate(byteCount: bytes, alignment: 64)
        }
        memcpy(slots[next]!, base, bytes)
        next = (next + 1) % slots.count
        copied += 1
    }

    var bytesHeld: Int { slots.filter { $0 != nil }.count * slotBytes }
}

/// Keeps the first `most` different surfaces of a stream, and nothing after them.
final class SurfaceHolder: NSObject, SCStreamOutput, @unchecked Sendable {      // `kept` is behind `lock`
    private let lock = NSLock()
    private let most: Int
    private var kept: [CVPixelBuffer] = []
    let full = DispatchSemaphore(value: 0)

    init(most: Int) {
        self.most = most
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer buffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, complete(buffer), let pixels = buffer.imageBuffer,
              let surface = CVPixelBufferGetIOSurface(pixels)?.takeUnretainedValue() else { return }
        lock.lock()
        defer { lock.unlock() }
        let known = kept.contains { IOSurfaceGetID(CVPixelBufferGetIOSurface($0)!.takeUnretainedValue()) == IOSurfaceGetID(surface) }
        guard kept.count < most, !known else { return }
        kept.append(pixels)
        if kept.count == most { full.signal() }
    }

    func found() -> [String: Any] {
        lock.lock()
        defer { lock.unlock() }
        let bytes = kept.map { IOSurfaceGetAllocSize(CVPixelBufferGetIOSurface($0)!.takeUnretainedValue()) }
        return ["surfaces": kept.count, "surface_bytes": bytes.first ?? 0]
    }

    func release() {
        lock.lock()
        kept.removeAll()
        lock.unlock()
    }
}

/// Holds the newest surface of a stream, and cuts a region out of it on the GPU when asked.
final class SurfaceKeeper: NSObject, SCStreamOutput {
    private let lock = NSLock()
    private var newest: CVPixelBuffer?
    private let context: CIContext
    private var out: CVPixelBuffer?
    private(set) var delivered = 0
    private(set) var crops = 0

    init(cropPixels: CGSize) {
        guard let device = MTLCreateSystemDefaultDevice() else { refuse("this Mac has no Metal device") }
        context = CIContext(mtlDevice: device)
        let backed = [kCVPixelBufferIOSurfacePropertiesKey: [:] as CFDictionary] as CFDictionary
        CVPixelBufferCreate(nil, Int(cropPixels.width), Int(cropPixels.height), kCVPixelFormatType_32BGRA, backed, &out)
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer buffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen else { return }
        delivered += 1
        guard complete(buffer), let pixels = buffer.imageBuffer else { return }
        lock.lock()
        newest = pixels
        lock.unlock()
    }

    /// The centre of the newest surface, cut to the crop's size.
    func crop() {
        lock.lock()
        let source = newest
        lock.unlock()
        guard let source = source, let out = out else { return }
        let wide = CGFloat(CVPixelBufferGetWidth(out)), tall = CGFloat(CVPixelBufferGetHeight(out))
        let from = CGRect(x: (CGFloat(CVPixelBufferGetWidth(source)) - wide) / 2,
                          y: (CGFloat(CVPixelBufferGetHeight(source)) - tall) / 2, width: wide, height: tall)
        let cut = CIImage(cvPixelBuffer: source).cropped(to: from)
            .transformed(by: CGAffineTransform(translationX: -from.minX, y: -from.minY))
        context.render(cut, to: out)
        crops += 1
    }
}

/// What is looked at: its filter, and its size in points.
struct Looked {
    let filter: SCContentFilter
    let size: CGSize
    let apps: Int                                          // the running apps the filter names (whole_desktop: all of them)
}

func started(_ looked: Looked, scale: Double, asked: Asked, output: SCStreamOutput, label: String) async -> SCStream {
    let config = SCStreamConfiguration()
    config.width = Int((looked.size.width * scale).rounded())
    config.height = Int((looked.size.height * scale).rounded())
    config.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(asked.number("fps")))
    config.pixelFormat = kCVPixelFormatType_32BGRA
    config.queueDepth = Int(asked.number("queue_depth"))
    config.showsCursor = false
    let stream = SCStream(filter: looked.filter, configuration: config, delegate: nil)
    do {
        try stream.addStreamOutput(output, type: .screen, sampleHandlerQueue: DispatchQueue(label: label))
        try await stream.startCapture()
    } catch {
        refuse("the \(label) stream did not start: \(error.localizedDescription)")
    }
    return stream
}

func testWindow(_ asked: Asked, in content: SCShareableContent) -> Looked {
    let id = CGWindowID(asked.number("window_id"))
    guard let window = content.windows.first(where: { $0.windowID == id }) else { refuse("window \(id) is not on screen") }
    guard window.owningApplication?.bundleIdentifier == asked.text("bundle_id") else {
        refuse("window \(id) is not the test window's: only that window is ever looked at")
    }
    return Looked(filter: SCContentFilter(desktopIndependentWindow: window), size: window.frame.size, apps: 1)
}

func mainDisplay(_ asked: Asked, in content: SCShareableContent) -> Looked {
    guard let display = content.displays.first(where: { $0.displayID == CGMainDisplayID() }) else {
        refuse("the main display cannot be captured")
    }
    let size = CGSize(width: display.width, height: display.height)
    switch asked.text("filter") {
    case "allowlist":
        let named = Set(asked.list("apps").map { $0.lowercased() })
        let apps = content.applications.filter { named.contains($0.bundleIdentifier.lowercased()) }
        return Looked(filter: SCContentFilter(display: display, including: apps, exceptingWindows: []), size: size, apps: apps.count)
    case "whole_desktop":
        return Looked(filter: SCContentFilter(display: display, excludingWindows: []), size: size, apps: content.applications.count)
    default:
        refuse("--filter is allowlist or whole_desktop")
    }
}

func lookedAt(_ asked: Asked) async -> Looked {
    let content: SCShareableContent
    do {
        content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
    } catch {
        refuse("the screen's content could not be listed: \(error.localizedDescription)")
    }
    switch asked.text("look_at") {
    case "window": return testWindow(asked, in: content)
    case "display": return mainDisplay(asked, in: content)
    default: refuse("--look_at is window or display")
    }
}

/// mode hold: base (nothing captured yet), holding, released.
func holdSurfaces(_ asked: Asked, _ looked: Looked) async {
    let holder = SurfaceHolder(most: Int(asked.number("hold")))
    stage("base")
    let stream = await started(looked, scale: asked.number("scale"), asked: asked, output: holder, label: "hold")
    await withCheckedContinuation { (reached: CheckedContinuation<Void, Never>) in
        DispatchQueue.global().async { holder.full.wait(); reached.resume() }
    }
    stage("holding", holder.found())
    holder.release()
    try? await stream.stopCapture()
    stage("released", holder.found())
}

/// mode surface_crop: the second stream, and the timer that cuts crops out of its newest surface.
func croppedSurface(_ asked: Asked, _ looked: Looked) async -> (SCStream, SurfaceKeeper, DispatchSourceTimer) {
    let scale = asked.number("surface_scale")
    let keeper = SurfaceKeeper(cropPixels: CGSize(width: asked.number("crop_w") * scale, height: asked.number("crop_h") * scale))
    let stream = await started(looked, scale: scale, asked: asked, output: keeper, label: "surface")
    let timer = DispatchSource.makeTimerSource(queue: DispatchQueue(label: "crop"))
    timer.schedule(deadline: .now(), repeating: 1.0 / asked.number("crops_per_s"))
    timer.setEventHandler { keeper.crop() }
    timer.resume()
    return (stream, keeper, timer)
}

func keepRing(_ asked: Asked, _ looked: Looked, cropping: Bool) async {
    let ring = RingKeeper(slots: Int(asked.number("slots")))
    let first = await started(looked, scale: asked.number("scale"), asked: asked, output: ring, label: "ring")
    let second = cropping ? await croppedSurface(asked, looked) : nil
    say(["ready": ["points": [looked.size.width, looked.size.height], "apps": looked.apps]])
    _ = readLine()                                         // "stop"
    second?.2.cancel()
    try? await first.stopCapture()
    try? await second?.0.stopCapture()
    say(["done": ["ring_delivered": ring.delivered, "ring_copied": ring.copied, "ring_bytes": ring.bytesHeld,
                  "changes_said": ring.said, "changed_shares": ring.changed, "apps_in_filter": looked.apps,
                  "surface_delivered": second?.1.delivered ?? 0, "crops": second?.1.crops ?? 0]])
    while readLine() != nil {}                             // until stdin closes
}

/// The main thread is left serving its queue (`dispatchMain`): waiting on stdin is done off it.
@main
struct CaptureProbe {
    static func main() {
        Task.detached { await run() }
        dispatchMain()
    }

    static func run() async {
        let asked = Asked(CommandLine.arguments)
        let mode = asked.text("mode")
        guard ["ring", "surface_crop", "hold"].contains(mode) else { refuse("--mode is ring, surface_crop or hold") }
        let looked = await lookedAt(asked)
        if mode == "hold" {
            await holdSurfaces(asked, looked)
        } else {
            await keepRing(asked, looked, cropping: mode == "surface_crop")
        }
        exit(0)
    }
}

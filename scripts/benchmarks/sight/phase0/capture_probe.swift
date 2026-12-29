// capture_probe -- a measuring helper of the sight benchmark (phase0 layouts). Not production code.
//
// It holds ONE window of the screen in one of two ways, for as long as it is told, so the harness can
// read what that costs (this process's CPU and footprint, from outside):
//
//   mode ring          one stream at `scale` pixels per point; every complete frame is copied into
//                      a ring of `slots` buffers (what a frame ring does).
//   mode surface_crop  that same ring at `scale`, AND one stream at `surface_scale` of which only
//                      the newest surface is held (never copied); `crops_per_s` times a second a
//                      `crop_w` x `crop_h` point region of it is cut out on the GPU.
//
// The window must belong to the app whose bundle id is given (the benchmark's own test window):
// any other window is refused. No pixel is written to disk or leaves this process.
//
// It speaks JSON lines on stdout: {"ready": ...} once it is capturing, {"done": ...} after "stop"
// arrives on stdin; it leaves when stdin closes.
import CoreImage
import CoreMedia
import CoreVideo
import Foundation
import Metal
import ScreenCaptureKit

func say(_ line: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: line, options: [.sortedKeys]),
          let text = String(data: data, encoding: .utf8) else { return }
    print(text)
    fflush(stdout)
}

func refuse(_ why: String) -> Never {
    say(["refused": why])
    exit(3)
}

/// `--name value` pairs. Every value is the harness's (the policy's): none is defaulted here.
struct Asked {
    private var given: [String: String] = [:]

    init(_ arguments: [String]) {
        var index = 1
        while index + 1 < arguments.count {
            given[String(arguments[index].dropFirst(2))] = arguments[index + 1]
            index += 2
        }
    }

    func text(_ name: String) -> String {
        guard let value = given[name] else { refuse("--\(name) was not given") }
        return value
    }

    func number(_ name: String) -> Double {
        guard let value = Double(text(name)), value > 0 else { refuse("--\(name) must be a positive number") }
        return value
    }
}

func complete(_ buffer: CMSampleBuffer) -> Bool {
    guard let all = CMSampleBufferGetSampleAttachmentsArray(buffer, createIfNecessary: false)
            as? [[SCStreamFrameInfo: Any]],
          let raw = all.first?[.status] as? Int, let status = SCFrameStatus(rawValue: raw) else { return false }
    return status == .complete
}

/// Copies every complete frame into the next of a ring of buffers.
final class RingKeeper: NSObject, SCStreamOutput {
    private var slots: [UnsafeMutableRawPointer?]
    private var slotBytes = 0
    private var next = 0
    private(set) var delivered = 0
    private(set) var copied = 0

    init(slots count: Int) {
        slots = Array(repeating: nil, count: count)
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer buffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen else { return }
        delivered += 1
        guard complete(buffer), let pixels = buffer.imageBuffer else { return }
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

func started(_ filter: SCContentFilter, _ window: SCWindow, scale: Double, asked: Asked,
             output: SCStreamOutput, label: String) async -> SCStream {
    let config = SCStreamConfiguration()
    config.width = Int((window.frame.width * scale).rounded())
    config.height = Int((window.frame.height * scale).rounded())
    config.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(asked.number("fps")))
    config.pixelFormat = kCVPixelFormatType_32BGRA
    config.queueDepth = Int(asked.number("queue_depth"))
    config.showsCursor = false
    let stream = SCStream(filter: filter, configuration: config, delegate: nil)
    do {
        try stream.addStreamOutput(output, type: .screen, sampleHandlerQueue: DispatchQueue(label: label))
        try await stream.startCapture()
    } catch {
        refuse("the \(label) stream did not start: \(error.localizedDescription)")
    }
    return stream
}

func testWindow(_ asked: Asked) async -> SCWindow {
    let content: SCShareableContent
    do {
        content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
    } catch {
        refuse("the screen's content could not be listed: \(error.localizedDescription)")
    }
    let id = CGWindowID(asked.number("window_id"))
    guard let window = content.windows.first(where: { $0.windowID == id }) else { refuse("window \(id) is not on screen") }
    guard window.owningApplication?.bundleIdentifier == asked.text("bundle_id") else {
        refuse("window \(id) is not the test window's: only that window is ever looked at")
    }
    return window
}

func run() async {
    let asked = Asked(CommandLine.arguments)
    let mode = asked.text("mode")
    guard ["ring", "surface_crop"].contains(mode) else { refuse("--mode is ring or surface_crop") }
    let window = await testWindow(asked)
    let filter = SCContentFilter(desktopIndependentWindow: window)
    let ring = RingKeeper(slots: Int(asked.number("slots")))
    var streams = [await started(filter, window, scale: asked.number("scale"), asked: asked, output: ring, label: "ring")]
    var surface: SurfaceKeeper?
    var timer: DispatchSourceTimer?
    if mode == "surface_crop" {
        let scale = asked.number("surface_scale")
        let keeper = SurfaceKeeper(cropPixels: CGSize(width: asked.number("crop_w") * scale,
                                                      height: asked.number("crop_h") * scale))
        streams.append(await started(filter, window, scale: scale, asked: asked, output: keeper, label: "surface"))
        let ticking = DispatchSource.makeTimerSource(queue: DispatchQueue(label: "crop"))
        ticking.schedule(deadline: .now(), repeating: 1.0 / asked.number("crops_per_s"))
        ticking.setEventHandler { keeper.crop() }
        ticking.resume()
        (surface, timer) = (keeper, ticking)
    }
    say(["ready": ["mode": mode, "window_points": [window.frame.width, window.frame.height]]])
    _ = readLine()                                         // "stop"
    timer?.cancel()
    for stream in streams { try? await stream.stopCapture() }
    say(["done": ["ring_delivered": ring.delivered, "ring_copied": ring.copied, "ring_bytes": ring.bytesHeld,
                  "surface_delivered": surface?.delivered ?? 0, "crops": surface?.crops ?? 0]])
    while readLine() != nil {}                             // until stdin closes
    exit(0)
}

Task { await run() }
dispatchMain()

// memory_probe -- a measuring helper of the sight benchmark (phase0 memory). Not production code.
// Built with probe_common.swift.
//
// It does ONE of the two heavy things Tier 1 sight will do, in a process that does nothing else, and
// stops at each stage so the harness can read what every process holds just then:
//
//   mode vision    text recognition as production asks for it: base, then per level the first
//                  reading and `repeats` more, then released.
//   mode encoder   a small filmstrip: base, the encoder made, one picture in, `frames` pictures in,
//                  then released.
//
// NOTHING is captured: every picture is drawn here (made-up lines of text, a little different each
// time). No picture is written to disk or leaves this process.
import AppKit
import CoreMedia
import CoreText
import CoreVideo
import Foundation
import VideoToolbox
import Vision

func pixelBuffer(_ width: Int, _ height: Int) -> CVPixelBuffer {
    let backed = [kCVPixelBufferIOSurfacePropertiesKey: [:] as CFDictionary] as CFDictionary
    var made: CVPixelBuffer?
    CVPixelBufferCreate(nil, width, height, kCVPixelFormatType_32BGRA, backed, &made)
    guard let buffer = made else { refuse("a picture of \(width) x \(height) could not be made") }
    return buffer
}

/// A page of made-up text; *number* makes one page differ from the next.
func draw(_ number: Int, into buffer: CVPixelBuffer, textPixels: Double) {
    CVPixelBufferLockBaseAddress(buffer, [])
    defer { CVPixelBufferUnlockBaseAddress(buffer, []) }
    let (width, height) = (CVPixelBufferGetWidth(buffer), CVPixelBufferGetHeight(buffer))
    let layout = CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue
    guard let page = CGContext(data: CVPixelBufferGetBaseAddress(buffer), width: width, height: height, bitsPerComponent: 8,
                               bytesPerRow: CVPixelBufferGetBytesPerRow(buffer), space: CGColorSpaceCreateDeviceRGB(),
                               bitmapInfo: layout) else { refuse("a picture could not be drawn") }
    page.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    page.fill(CGRect(x: 0, y: 0, width: width, height: height))
    let font = CTFontCreateWithName("Menlo-Regular" as CFString, textPixels, nil)
    var (row, y) = (0, Double(height) - textPixels * 1.5)
    while y > 0 {
        let text = NSAttributedString(string: "row \(row) value \(number * 31 + row * 7) = compute(\(row), step \(number))",
                                      attributes: [NSAttributedString.Key(kCTFontAttributeName as String): font])
        page.textPosition = CGPoint(x: textPixels, y: y)
        CTLineDraw(CTLineCreateWithAttributedString(text), page)
        (row, y) = (row + 1, y - textPixels * 1.5)
    }
}

/// How many lines the recogniser found. The request is production's (ocr_adapter._text_request).
func read(_ buffer: CVPixelBuffer, level: VNRequestTextRecognitionLevel) -> Int {
    autoreleasepool {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = level
        request.usesLanguageCorrection = false
        do {
            try VNImageRequestHandler(cvPixelBuffer: buffer, options: [:]).perform([request])
        } catch {
            refuse("the recogniser failed: \(error.localizedDescription)")
        }
        return request.results?.count ?? 0
    }
}

func readText(_ asked: Asked) {
    let picture = pixelBuffer(Int(asked.number("width")), Int(asked.number("height")))
    let levels = asked.list("levels")
    draw(0, into: picture, textPixels: asked.number("text_px"))
    stage("base")
    for name in levels {
        guard let level = ["fast": VNRequestTextRecognitionLevel.fast, "accurate": .accurate][name] else {
            refuse("--levels has \(name): it is fast or accurate")
        }
        stage("\(name)_first", ["lines": read(picture, level: level)])
        var lines = 0
        for number in 1...Int(asked.number("repeats")) {
            draw(number, into: picture, textPixels: asked.number("text_px"))
            lines = read(picture, level: level)
        }
        stage("\(name)_repeated", ["lines": lines])
    }
    stage("released")
}

func codec(_ name: String) -> CMVideoCodecType {
    guard name.utf8.count == 4 else { refuse("--codec is a four-character code, not \(name)") }
    return name.utf8.reduce(0) { $0 << 8 | CMVideoCodecType($1) }
}

/// The encoder, and the settings of it this Mac would not take.
func session(_ asked: Asked, _ width: Int, _ height: Int) -> (VTCompressionSession, [String]) {
    var made: VTCompressionSession?
    let status = VTCompressionSessionCreate(allocator: nil, width: Int32(width), height: Int32(height),
                                            codecType: codec(asked.text("codec")), encoderSpecification: nil,
                                            imageBufferAttributes: nil, compressedDataAllocator: nil, outputCallback: nil,
                                            refcon: nil, compressionSessionOut: &made)
    guard status == noErr, let session = made else { refuse("no encoder for \(asked.text("codec")) (error \(status))") }
    let wanted: [(CFString, CFTypeRef)] = [
        (kVTCompressionPropertyKey_Quality, asked.number("quality") as CFNumber),
        (kVTCompressionPropertyKey_MaxKeyFrameInterval, Int(asked.number("key_every")) as CFNumber),
        (kVTCompressionPropertyKey_AllowFrameReordering, kCFBooleanFalse),
    ]
    var refused: [String] = []
    for (key, value) in wanted where VTSessionSetProperty(session, key: key, value: value) != noErr {
        refused.append(key as String)
    }
    VTCompressionSessionPrepareToEncodeFrames(session)
    return (session, refused)
}

/// Whether the video hardware is doing the work; null when the encoder does not say.
func hardware(_ session: VTCompressionSession) -> Any {
    var found: Unmanaged<CFTypeRef>?
    VTSessionCopyProperty(session, key: kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder, allocator: nil,
                          valueOut: &found)
    return (found?.takeRetainedValue() as? Bool).map { $0 as Any } ?? NSNull()
}

/// The compressed pictures kept, as the filmstrip would keep them.
final class Strip {
    private let lock = NSLock()
    private var kept: [CMSampleBuffer] = []
    private(set) var failed = 0

    func keep(_ status: OSStatus, _ picture: CMSampleBuffer?) {
        lock.lock()
        defer { lock.unlock() }
        if status == noErr, let picture = picture { kept.append(picture) } else { failed += 1 }
    }

    func found() -> [String: Any] {
        lock.lock()
        defer { lock.unlock() }
        return ["pictures": kept.count, "failed": failed, "strip_bytes": kept.reduce(0) { $0 + CMSampleBufferGetTotalSampleSize($1) }]
    }
}

func encode(_ number: Int, _ buffer: CVPixelBuffer, _ session: VTCompressionSession, _ asked: Asked, _ strip: Strip) {
    draw(number, into: buffer, textPixels: asked.number("text_px"))
    let at = CMTime(value: CMTimeValue(number), timescale: CMTimeScale(asked.number("fps")))
    let status = VTCompressionSessionEncodeFrame(session, imageBuffer: buffer, presentationTimeStamp: at, duration: .invalid,
                                                 frameProperties: nil, infoFlagsOut: nil) { status, _, picture in
        strip.keep(status, picture)
    }
    guard status == noErr else { refuse("the encoder refused a picture (error \(status))") }
    VTCompressionSessionCompleteFrames(session, untilPresentationTimeStamp: .invalid)      // the buffer is drawn on again
}

func encodeStrip(_ asked: Asked) {
    let (width, height) = (Int(asked.number("width")), Int(asked.number("height")))
    let buffer = pixelBuffer(width, height)
    draw(0, into: buffer, textPixels: asked.number("text_px"))
    stage("base")
    let (encoder, refused) = session(asked, width, height)
    stage("encoder_made", ["not_taken": refused])
    let strip = Strip()
    encode(0, buffer, encoder, asked, strip)
    stage("first_picture", strip.found().merging(["hardware": hardware(encoder)]) { $1 })
    for number in 1..<max(2, Int(asked.number("frames"))) { encode(number, buffer, encoder, asked, strip) }
    stage("strip_full", strip.found())
    VTCompressionSessionInvalidate(encoder)
    stage("released", strip.found())
}

@main
struct MemoryProbe {
    static func main() {
        let asked = Asked(CommandLine.arguments)
        switch asked.text("mode") {
        case "vision": readText(asked)
        case "encoder": encodeStrip(asked)
        default: refuse("--mode is vision or encoder")
        }
        exit(0)
    }
}

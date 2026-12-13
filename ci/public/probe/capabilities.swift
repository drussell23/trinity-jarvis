// What this macOS machine can do for the test suite: display, screen capture,
// accessibility, Secure Enclave, audio devices. One JSON object on stdout.
// Reads only; asks for no permission it does not already have.
import AVFoundation
import ApplicationServices
import CoreAudio
import CoreGraphics
import CryptoKit
import Foundation
import ScreenCaptureKit

var out: [String: Any] = [:]

// Display and session
let display = CGMainDisplayID()
out["display_count"] = { var n: UInt32 = 0; CGGetActiveDisplayList(0, nil, &n); return Int(n) }()
out["display_asleep"] = CGDisplayIsAsleep(display) != 0
out["display_pixels"] = [CGDisplayPixelsWide(display), CGDisplayPixelsHigh(display)]
if let mode = CGDisplayCopyDisplayMode(display) { out["display_refresh_hz"] = mode.refreshRate }
if let session = CGSessionCopyCurrentDictionary() as? [String: Any] {
    out["session_on_console"] = session["kCGSSessionOnConsoleKey"] as? Bool
    out["session_locked"] = (session["CGSSessionScreenIsLocked"] as? Bool) ?? false
} else {
    out["session_on_console"] = nil
}

// Screen capture: the permission as the system reports it, then whether
// ScreenCaptureKit hands over shareable content (bounded wait).
out["tcc_screen_preflight"] = CGPreflightScreenCaptureAccess()
let sck = DispatchSemaphore(value: 0)
var sckResult: [String: Any] = ["answered": false]
Task {
    do {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        sckResult = ["answered": true, "ok": true, "displays": content.displays.count, "windows": content.windows.count]
    } catch {
        sckResult = ["answered": true, "ok": false, "error": "\(type(of: error)): \((error as NSError).code)"]
    }
    sck.signal()
}
_ = sck.wait(timeout: .now() + 20)
out["sck_shareable_content"] = sckResult

// Accessibility
out["tcc_accessibility_trusted"] = AXIsProcessTrusted()

// Secure Enclave: availability, and whether an in-memory key can be made
// (never stored in the Keychain).
out["secure_enclave_available"] = SecureEnclave.isAvailable
if SecureEnclave.isAvailable {
    do {
        let key = try SecureEnclave.P256.Signing.PrivateKey()
        let signature = try key.signature(for: Data("probe".utf8))
        out["secure_enclave_sign"] = key.publicKey.isValidSignature(signature, for: Data("probe".utf8))
    } catch {
        out["secure_enclave_sign"] = "error: \((error as NSError).domain) \((error as NSError).code)"
    }
}

// Core Audio devices: name, input and output channel counts
func channels(_ id: AudioDeviceID, _ scope: AudioObjectPropertyScope) -> Int {
    var address = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreamConfiguration,
                                             mScope: scope, mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(id, &address, 0, nil, &size) == noErr, size > 0 else { return 0 }
    let list = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: 16)
    defer { list.deallocate() }
    guard AudioObjectGetPropertyData(id, &address, 0, nil, &size, list) == noErr else { return 0 }
    let buffers = UnsafeMutableAudioBufferListPointer(list.assumingMemoryBound(to: AudioBufferList.self))
    return buffers.reduce(0) { $0 + Int($1.mNumberChannels) }
}
var devicesAddress = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDevices,
                                                mScope: kAudioObjectPropertyScopeGlobal,
                                                mElement: kAudioObjectPropertyElementMain)
var size: UInt32 = 0
var devices: [[String: Any]] = []
if AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &devicesAddress, 0, nil, &size) == noErr {
    var ids = [AudioDeviceID](repeating: 0, count: Int(size) / MemoryLayout<AudioDeviceID>.size)
    if AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &devicesAddress, 0, nil, &size, &ids) == noErr {
        for id in ids {
            var nameAddress = AudioObjectPropertyAddress(mSelector: kAudioObjectPropertyName,
                                                         mScope: kAudioObjectPropertyScopeGlobal,
                                                         mElement: kAudioObjectPropertyElementMain)
            var name: Unmanaged<CFString>?
            var nameSize = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
            let got = AudioObjectGetPropertyData(id, &nameAddress, 0, nil, &nameSize, &name) == noErr
            devices.append(["name": got ? (name?.takeRetainedValue() as String? ?? "?") : "?",
                            "inputs": channels(id, kAudioDevicePropertyScopeInput),
                            "outputs": channels(id, kAudioDevicePropertyScopeOutput)])
        }
    }
}
out["coreaudio_devices"] = devices

// AVAudioEngine: the input node's format (0 channels = no usable input)
let engine = AVAudioEngine()
let format = engine.inputNode.inputFormat(forBus: 0)
out["avaudioengine_input"] = ["channels": Int(format.channelCount), "rate": format.sampleRate]
out["tcc_microphone"] = {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: return "authorized"
    case .denied: return "denied"
    case .restricted: return "restricted"
    case .notDetermined: return "not_determined"
    @unknown default: return "unknown"
    }
}()

let data = try JSONSerialization.data(withJSONObject: out, options: [.sortedKeys])
print(String(data: data, encoding: .utf8)!)

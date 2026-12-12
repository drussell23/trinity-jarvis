//  AudioDaemonPresence.swift
//  JARVISKit
//
//  Is the Mac audio daemon (`jarvis-audiod`, the JARVISAudio module) serving
//  on this Mac? When it is, it owns the microphone: the HUD's own listener
//  (WakeWordListener → SFSpeechRecognizer) stands down rather than opening a
//  second capture path that would hear Daniel without echo cancellation.
//
//  Lightweight on purpose — no audio or model dependency — so the HUD can ask
//  without linking the daemon's engine. The daemon's own single-flight check
//  (`ControlServer.isServed`) is this same probe.

import Darwin
import Foundation

public enum AudioDaemonPresence {
    /// The daemon's socket: `JARVIS_AUDIOD_RUNTIME_DIR/audiod.sock`, default
    /// `<data folder>/audiod/audiod.sock` (the same rule as both the daemon's
    /// configuration and `backend/audio/mac_audio_link.py`; the data folder
    /// is `StateFolders`').
    public static func socketPath(environment env: [String: String] = ProcessInfo.processInfo.environment) -> String {
        if let raw = env["JARVIS_AUDIOD_RUNTIME_DIR"]?.trimmingCharacters(in: .whitespaces), !raw.isEmpty {
            return ((raw as NSString).expandingTildeInPath as NSString).appendingPathComponent("audiod.sock")
        }
        return StateFolders.folder(.data, environment: env).url
            .appendingPathComponent("audiod", isDirectory: true)
            .appendingPathComponent("audiod.sock").path
    }

    /// Does something ACCEPT on `path`? Connect-and-close: a stale socket
    /// inode survives a SIGKILL, so the file's presence proves nothing.
    public static func isServing(_ path: String = socketPath()) -> Bool {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
        guard bytes.count < MemoryLayout.size(ofValue: addr.sun_path) else { return false }
        withUnsafeMutableBytes(of: &addr.sun_path) { p in
            for (i, b) in bytes.enumerated() { p[i] = b }
            p[bytes.count] = 0
        }
        return withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) == 0
            }
        }
    }
}

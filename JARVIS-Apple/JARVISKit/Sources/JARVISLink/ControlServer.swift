//  ControlServer.swift
//  JARVISLink
//
//  The daemon's end of the channel: a Unix-domain socket the backend connects
//  to. The daemon is the SERVER because it is the long-lived owner of the
//  hardware — backends come and go (restart, crash, a second backend while the
//  first is still dying), and the existing spawner (`audio_daemon_reflex`)
//  decides "is the audio plane up?" by connecting: connection refused means
//  spawn one.
//
//  WHO MAY CONNECT
//  ---------------
//    1. the socket lives in a 0700 directory and is itself 0600;
//    2. the peer's uid must equal ours (`getpeereid`);
//    3. the peer must prove it holds the channel key (HMAC challenge over two
//       fresh nonces — mutual: the daemon proves it too), and every frame after
//       that is MAC'd and sequenced (`Wire`).
//
//  ONE CONTROLLER
//  --------------
//  A second authenticated client while the first is alive is refused
//  (`busy`): two backends driving one mouth would interleave their speech. A
//  controller that has missed `heartbeatMisses` heartbeats is presumed gone and
//  is superseded by the newcomer — that is the half-open socket of a backend
//  that was SIGKILLed.
//
//  Reads and writes are non-blocking, on dispatch sources; nothing here blocks
//  a thread waiting for a peer.

import CryptoKit
import Darwin
import Foundation
import JARVISKit

public enum ControlServerError: Error, CustomStringConvertible {
    case alreadyServed(String, by: String)
    case pathTooLong(String)
    case socket(String)
    case key(String)

    public var description: String {
        switch self {
        case .alreadyServed(let p, let program): return "another \(program) already serves \(p)"
        case .pathTooLong(let p): return "socket path too long for a Unix socket: \(p)"
        case .socket(let s): return "socket: \(s)"
        case .key(let s): return "channel key: \(s)"
        }
    }
}

/// The channel key: 32 random bytes, hex, 0600, created once.
public enum ChannelKey {
    public static func loadOrCreate(at url: URL) throws -> SymmetricKey {
        let dir = url.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        chmod(dir.path, 0o700)
        if let s = try? String(contentsOf: url, encoding: .utf8) {
            guard let k = Wire.loadKey(hex: s) else { throw ControlServerError.key("\(url.path) is not a 32-byte hex key") }
            return k
        }
        let hex = Wire.hex(Wire.randomNonce())
        // O_EXCL: two daemons racing to create it cannot both win and write
        // different keys.
        let fd = open(url.path, O_WRONLY | O_CREAT | O_EXCL, 0o600)
        if fd < 0 {
            if errno == EEXIST, let s = try? String(contentsOf: url, encoding: .utf8), let k = Wire.loadKey(hex: s) { return k }
            throw ControlServerError.key("cannot create \(url.path): \(String(cString: strerror(errno)))")
        }
        let bytes = Array(hex.utf8)
        let wrote = bytes.withUnsafeBufferPointer { write(fd, $0.baseAddress, $0.count) }
        close(fd)
        guard wrote == bytes.count else { throw ControlServerError.key("short write to \(url.path)") }
        return Wire.loadKey(hex: hex)!
    }
}

/// One authenticated controller (or a connection still handshaking).
public final class ControlConnection: @unchecked Sendable {
    // @unchecked: confined to the server's queue.
    let fd: Int32
    private let queue: DispatchQueue
    private var readSource: DispatchSourceRead?
    private var writeSource: DispatchSourceWrite?
    private var outbox = Data()
    private var decoder: Wire.Decoder
    private let key: SymmetricKey
    private let identity: LinkIdentity
    private var session: Wire.Session?
    private var clientNonce = Data()
    private let serverNonce = Wire.randomNonce()
    private var recvSeq: UInt64 = 1
    private var sendSeq: UInt64 = 1
    public private(set) var authenticated = false
    public private(set) var lastInbound = HostClock.now
    public let id = UUID().uuidString
    var onFrame: ((ControlConnection, Wire.Frame) -> Void)?
    var onAuthenticated: ((ControlConnection) -> Void)?
    /// Asked once the peer has proved the key: nil admits it, a reason refuses
    /// it (sent as an authenticated `busy` BEFORE `authenticated`, so the peer
    /// reads the refusal instead of a reset).
    var admit: ((ControlConnection) -> String?)?
    var onClose: ((ControlConnection, String) -> Void)?
    /// The peer has taken all that had to wait for it.
    var onDrained: ((ControlConnection) -> Void)?
    private var closed = false

    init(fd: Int32, queue: DispatchQueue, key: SymmetricKey, identity: LinkIdentity, maxFrameBytes: Int) {
        self.fd = fd
        self.queue = queue
        self.key = key
        self.identity = identity
        decoder = Wire.Decoder(maxFrameBytes: maxFrameBytes)
    }

    func start() {
        let r = DispatchSource.makeReadSource(fileDescriptor: fd, queue: queue)
        r.setEventHandler { [weak self] in self?.readable() }
        r.resume()
        readSource = r
    }

    private func readable() {
        var tmp = [UInt8](repeating: 0, count: 64 * 1024)
        while true {
            let n = tmp.withUnsafeMutableBytes { read(fd, $0.baseAddress, $0.count) }
            if n > 0 { decoder.feed(Data(tmp[0..<n])); lastInbound = HostClock.now; continue }
            if n == 0 { close("peer closed"); return }
            if errno == EAGAIN || errno == EWOULDBLOCK { break }
            close("read: \(String(cString: strerror(errno)))"); return
        }
        do {
            while let f = try decoder.next(key: session?.clientToServer, expectedSeq: recvSeq) {
                if session != nil { recvSeq += 1 }
                handle(f)
                if closed { return }
            }
        } catch {
            close("protocol: \(error)")
        }
    }

    private func handle(_ f: Wire.Frame) {
        let j = f.json
        if !authenticated {
            switch f.type {
            case "hello":
                guard j["proto"] as? String == identity.protocolName,
                      let cn = (j["client_nonce"] as? String).flatMap(Wire.unhex), cn.count == 32 else {
                    close("bad hello"); return
                }
                clientNonce = cn
                sendPlain(["type": "challenge", "proto": identity.protocolName, "server_nonce": Wire.hex(serverNonce)])
            case "auth":
                guard !clientNonce.isEmpty, let proof = (j["proof"] as? String).flatMap(Wire.unhex) else {
                    close("auth before hello"); return
                }
                let s = Wire.Session(key: key, clientNonce: clientNonce, serverNonce: serverNonce, identity: identity)
                guard Wire.constantTimeEqual(proof, s.clientProof) else { close("authentication failed"); return }
                session = s
                if let refusal = admit?(self) {
                    send(["type": "busy", "reason": refusal])
                    close("refused: \(refusal)")
                    return
                }
                authenticated = true
                send(["type": "authenticated", "server_proof": Wire.hex(s.serverProof)])
                onAuthenticated?(self)
            default:
                close("unexpected \(f.type) before authentication")
            }
            return
        }
        onFrame?(self, f)
    }

    private func sendPlain(_ json: [String: Any]) {
        guard let d = try? Wire.encode(json: json, seq: 0, key: nil) else { return }
        enqueue(d)
    }

    /// Send an authenticated frame. Only after authentication.
    public func send(_ json: [String: Any], binary: Data = Data()) {
        guard let s = session, !closed,
              let d = try? Wire.encode(json: json, binary: binary, seq: sendSeq, key: s.serverToClient) else { return }
        sendSeq += 1
        enqueue(d)
    }

    private func enqueue(_ d: Data) {
        outbox.append(d)
        flush()
    }

    private func flush() {
        while !outbox.isEmpty {
            let n = outbox.withUnsafeBytes { write(fd, $0.baseAddress, $0.count) }
            if n > 0 { outbox.removeFirst(n); continue }
            if n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK) {
                if writeSource == nil {
                    let w = DispatchSource.makeWriteSource(fileDescriptor: fd, queue: queue)
                    w.setEventHandler { [weak self] in self?.flush() }
                    w.resume()
                    writeSource = w
                }
                return
            }
            close("write: \(String(cString: strerror(errno)))"); return
        }
        guard let waited = writeSource else { return }
        waited.cancel()
        writeSource = nil
        onDrained?(self)
    }

    public var pendingBytes: Int { outbox.count }

    public func close(_ why: String) {
        guard !closed else { return }
        closed = true
        // Whatever is still queued (a refusal, a last event) is written before
        // the descriptor goes: a short blocking drain, bounded by the outbox.
        if !outbox.isEmpty {
            _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) & ~O_NONBLOCK)
            outbox.withUnsafeBytes { _ = write(fd, $0.baseAddress, $0.count) }
            outbox.removeAll()
        }
        Darwin.shutdown(fd, SHUT_WR)
        readSource?.cancel(); writeSource?.cancel()
        readSource = nil; writeSource = nil
        Darwin.close(fd)
        onClose?(self, why)
    }
}

/// Listens on the socket; hands authenticated controllers to `onController`.
public final class ControlServer: @unchecked Sendable {
    // @unchecked: confined to `queue`.
    public let path: String
    public let queue: DispatchQueue
    private let key: SymmetricKey
    private let identity: LinkIdentity
    private let maxFrameBytes: Int
    private var listenFD: Int32 = -1
    private var acceptSource: DispatchSourceRead?
    private var pending: [String: ControlConnection] = [:]
    public private(set) var controller: ControlConnection?
    private let staleAfter: () -> Double
    public var onController: ((ControlConnection) -> Void)?
    public var onFrame: ((ControlConnection, Wire.Frame) -> Void)?
    public var onControllerLost: ((String) -> Void)?
    /// The controller has taken all that had to wait for it.
    public var onDrained: ((ControlConnection) -> Void)?

    public init(path: String, key: SymmetricKey, identity: LinkIdentity, maxFrameBytes: Int,
                staleAfterSeconds: @escaping () -> Double) {
        self.path = path
        self.key = key
        self.identity = identity
        queue = DispatchQueue(label: "com.\(identity.program).channel", qos: .userInitiated)
        self.maxFrameBytes = maxFrameBytes
        self.staleAfter = staleAfterSeconds
    }

    /// Is something already accepting on `path`? (JARVISKit's probe — the
    /// same one the HUD uses to stand its own listener down.)
    public static func isServed(_ path: String) -> Bool { AudioDaemonPresence.isServing(path) }

    static func fill(_ addr: inout sockaddr_un, _ path: String) -> Bool {
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
        guard bytes.count < MemoryLayout.size(ofValue: addr.sun_path) else { return false }
        withUnsafeMutableBytes(of: &addr.sun_path) { p in
            for (i, b) in bytes.enumerated() { p[i] = b }
            p[bytes.count] = 0
        }
        return true
    }

    public func start() throws {
        // Single flight by socket, the same convention as audio_plane_host:
        // a socket that ANSWERS belongs to a live daemon; one that refuses is
        // a stale inode from a dead one and is replaced.
        if Self.isServed(path) { throw ControlServerError.alreadyServed(path, by: identity.program) }
        unlink(path)
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { throw ControlServerError.socket(String(cString: strerror(errno))) }
        var addr = sockaddr_un()
        guard Self.fill(&addr, path) else { Darwin.close(fd); throw ControlServerError.pathTooLong(path) }
        let ok = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        guard ok == 0 else { Darwin.close(fd); throw ControlServerError.socket("bind \(path): \(String(cString: strerror(errno)))") }
        chmod(path, 0o600)
        guard listen(fd, 8) == 0 else { Darwin.close(fd); throw ControlServerError.socket("listen") }
        _ = fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK)
        listenFD = fd
        let src = DispatchSource.makeReadSource(fileDescriptor: fd, queue: queue)
        src.setEventHandler { [weak self] in self?.acceptAll() }
        src.resume()
        acceptSource = src
    }

    private func acceptAll() {
        while true {
            let c = accept(listenFD, nil, nil)
            if c < 0 { return }
            var uid: uid_t = 0, gid: gid_t = 0
            guard getpeereid(c, &uid, &gid) == 0, uid == getuid() else { Darwin.close(c); continue }
            _ = fcntl(c, F_SETFL, fcntl(c, F_GETFL) | O_NONBLOCK)
            var one: Int32 = 1
            setsockopt(c, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
            let conn = ControlConnection(fd: c, queue: queue, key: key, identity: identity, maxFrameBytes: maxFrameBytes)
            conn.admit = { [weak self] c in self?.refusal(for: c) }
            conn.onAuthenticated = { [weak self] c in self?.promote(c) }
            conn.onFrame = { [weak self] c, f in
                guard let self, c === self.controller else { return }
                self.onFrame?(c, f)
            }
            conn.onDrained = { [weak self] c in if c === self?.controller { self?.onDrained?(c) } }
            conn.onClose = { [weak self] c, why in
                guard let self else { return }
                self.pending[c.id] = nil
                if c === self.controller {
                    self.controller = nil
                    self.onControllerLost?(why)
                }
            }
            pending[conn.id] = conn
            conn.start()
            // A connection that never authenticates (a liveness probe, a
            // stranger) is dropped after the heartbeat deadline.
            queue.asyncAfter(deadline: .now() + staleAfter()) { [weak conn] in
                if let conn, !conn.authenticated { conn.close("handshake timeout") }
            }
        }
    }

    /// Refuse a second controller while the first is alive.
    private func refusal(for c: ControlConnection) -> String? {
        guard let cur = controller, cur !== c else { return nil }
        let idle = HostClock.seconds(from: cur.lastInbound, to: HostClock.now)
        return idle < staleAfter() ? "another backend is attached and alive" : nil
    }

    private func promote(_ c: ControlConnection) {
        pending[c.id] = nil
        if let cur = controller {
            let idle = HostClock.seconds(from: cur.lastInbound, to: HostClock.now)
            cur.send(["type": "superseded"])
            cur.close("superseded by a live controller after \(String(format: "%.1f", idle))s of silence")
        }
        controller = c
        onController?(c)
    }

    public func stop() {
        acceptSource?.cancel()
        acceptSource = nil
        if listenFD >= 0 { Darwin.close(listenFD); listenFD = -1 }
        controller?.close("daemon stopping")
        for (_, c) in pending { c.close("daemon stopping") }
        unlink(path)
    }
}

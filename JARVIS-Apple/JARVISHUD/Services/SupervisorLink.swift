/// SupervisorLink — the face's one connection to `unified_supervisor.py`.
///
/// WHAT THIS APP IS NOW
/// --------------------
/// The HUD was written to be all of JARVIS on a Mac: its own wake-word
/// microphone, its own synthesiser, its own screen capture, a Python backend
/// of its own (the "brainstem"), and a cloud relay. Every one of those now
/// has an owner in the supervisor — `jarvis-audiod` listens and speaks, the
/// kernel's vision looks, the kernel is the backend — and run beside it they
/// were a second ear, a second voice and a second backend. They are gone. The
/// app is JARVIS's face: the halo and the menu-bar item show whether the
/// supervisor is there and ready, and Quick Command types to it.
///
/// WHERE THE SUPERVISOR IS
/// -----------------------
/// Launched by the supervisor (`backend/ui/hud_face.py`), the app is told:
/// `JARVIS_LOCAL_BACKEND_URL`, and the supervisor is its parent. Opened any
/// other way (Finder, Xcode), it reads what the supervisor publishes for
/// every client — `backend_port.json` in JARVIS's data folder (as the
/// supervisor published it: `StateFolders`), the port it bound and its
/// pid — and reads it again on every attempt, so a supervisor started later,
/// or restarted on another port, is found without restarting the face.
import Foundation
import Combine
import JARVISKit

enum ConnectionStatus: String {
    case connected, connecting, disconnected, error
}

/// The supervisor this face belongs to, as found just now.
struct SupervisorLocation: Equatable {
    let url: String
    /// The supervisor's process, when known: what says "running" while its
    /// backend is not answering yet.
    let pid: pid_t?

    var isRunning: Bool {
        guard let pid, pid > 1 else { return false }
        // Signal 0 asks whether the process exists; EPERM: it does, as
        // another user's.
        return kill(pid, 0) == 0 || errno == EPERM
    }
}

enum SupervisorLocator {
    static let backendURLKey = "JARVIS_LOCAL_BACKEND_URL"
    static let hostKey = "JARVIS_HUD_BACKEND_HOST"
    static let portFileKey = "JARVIS_HUD_PORT_FILE"
    /// The file the supervisor writes when its backend is bound (and removes
    /// on a clean exit): `unified_supervisor.py`, "backend_port.json".
    static let portFileName = "backend_port.json"

    static func portFile(_ env: [String: String]) -> URL {
        if let raw = env[portFileKey], !raw.isEmpty {
            return URL(fileURLWithPath: (raw as NSString).expandingTildeInPath)
        }
        // Not told: the data folder the supervisor published. Read on every
        // attempt, like the port file itself.
        return StateFolders.folder(.data, environment: env).url.appendingPathComponent(portFileName)
    }

    /// Where the supervisor is now, or nil when nothing says there is one.
    static func locate(_ env: [String: String] = ProcessInfo.processInfo.environment) -> SupervisorLocation? {
        if let url = env[backendURLKey], !url.isEmpty {
            // Told by whoever launched us; when that is not launchd, the
            // launcher is the supervisor (and ParentWatch leaves with it).
            let parent = getppid()
            return SupervisorLocation(url: url, pid: parent > 1 ? parent : nil)
        }
        guard let data = try? Data(contentsOf: portFile(env)),
              let info = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let port = (info["port"] as? NSNumber)?.intValue, port > 0 else { return nil }
        let host = env[hostKey].flatMap { $0.isEmpty ? nil : $0 } ?? "127.0.0.1"
        let pid = (info["pid"] as? NSNumber).map { pid_t($0.int32Value) }
        return SupervisorLocation(url: "http://\(host):\(port)", pid: pid)
    }
}

/// How long between attempts to reach the supervisor, seconds: from the
/// launcher (`JARVIS_HUD_RECONNECT_BASE_S`, `JARVIS_HUD_RECONNECT_CAP_S`),
/// doubling from the base up to the ceiling.
struct ReconnectPolicy {
    static let baseKey = "JARVIS_HUD_RECONNECT_BASE_S"
    static let ceilingKey = "JARVIS_HUD_RECONNECT_CAP_S"
    let base: Double
    let ceiling: Double

    init(_ env: [String: String] = ProcessInfo.processInfo.environment) {
        func seconds(_ key: String, _ fallback: Double) -> Double {
            guard let raw = env[key], let v = Double(raw), v.isFinite, v > 0 else { return fallback }
            return v
        }
        base = seconds(Self.baseKey, 1.0)
        ceiling = max(base, seconds(Self.ceilingKey, 60.0))
    }

    func delay(afterFailures n: Int) -> Double {
        min(ceiling, base * pow(2.0, Double(max(0, n - 1))))
    }
}

@MainActor
final class SupervisorLink: ObservableObject {
    @Published private(set) var connection: ConnectionStatus = .disconnected
    /// The supervisor's process exists (whether or not its backend answers).
    @Published private(set) var supervisorRunning = false
    /// JARVIS is answering something right now (its words are streaming).
    @Published private(set) var isActive = false
    /// The supervisor's own lifecycle, as it reports it on the stream.
    let systemStatus = SystemStatusStore()
    /// The supervisor's words for its lifecycle (what it is still starting,
    /// what failed) -- from lifecycle frames only, not from every narration.
    @Published private(set) var lifecycleDetail = ""
    /// Whether JARVIS keeps the Mac awake, as the supervisor last said
    /// (`event:power`); nil until it has said so on this stream.
    @Published private(set) var power: PowerEvent?
    /// Whether JARVIS watches the screen and who sends pictures (`core.sight_indicator`); nil when not said,
    /// not renewed in time, or the stream is not open.
    @Published private(set) var sight: SightEvent?
    private var sightExpiry: Task<Void, Never>?

    private static let defaultDeviceId = "mac-local"
    /// Where the pairing lives: the Keychain, read at run time (never a scheme
    /// variable, which ends up in build logs and `ps eww`).
    private let credentials: CredentialStore

    private let policy = ReconnectPolicy()
    private var client: SSEClient?
    private var commandSender: CommandSender?
    private var task: Task<Void, Never>?
    /// Commands being answered (their tokens streaming).
    private var answering = Set<String>()

    init(credentials: CredentialStore = KeychainStore.shared) {
        self.credentials = credentials
    }

    /// Start reaching for the supervisor, and keep reaching. Idempotent.
    func start() {
        guard task == nil else { return }
        task = Task { [weak self] in await self?.run() }
    }

    func shutdown() {
        task?.cancel()
        task = nil
        client?.disconnect()
        client = nil
        connection = .disconnected
    }

    /// The presence both surfaces draw, published whenever any part of it changes.
    var presence: AnyPublisher<Presence, Never> {
        Publishers.CombineLatest3($connection, systemStatus.$lifecycle, $supervisorRunning)
            .map { Presence(connection: $0, lifecycle: $1, supervisorRunning: $2) }
            .removeDuplicates()
            .eraseToAnyPublisher()
    }

    /// Type a command to the supervisor (Quick Command).
    func send(_ text: String) async throws {
        guard let sender = commandSender else { throw JARVISError.notPaired }
        _ = try await sender.send(text, commandId: UUID().uuidString, context: CommandContext())
    }

    // MARK: - Connection

    private func run() async {
        var failures = 0
        while !Task.isCancelled {
            guard let location = SupervisorLocator.locate() else {
                // Nothing says there is a supervisor: JARVIS is not there.
                supervisorRunning = false
                connection = .disconnected
                failures += 1
                await pause(failures)
                continue
            }
            supervisorRunning = location.isRunning
            connection = .connecting
            if await stream(location) {
                failures = 0
            } else {
                failures += 1
            }
            connection = .disconnected
            supervisorRunning = SupervisorLocator.locate()?.isRunning ?? false
            await pause(failures)
        }
    }

    private func pause(_ failures: Int) async {
        try? await Task.sleep(for: .seconds(policy.delay(afterFailures: failures)))
    }

    /// One stream to the supervisor at *location*, until it ends. True when
    /// the supervisor answered (the stream was open).
    private func stream(_ location: SupervisorLocation) async -> Bool {
        let deviceId = credentials.load(.deviceId).flatMap { $0.isEmpty ? nil : $0 } ?? Self.defaultDeviceId
        let local = URL(string: location.url).flatMap { DeviceAuth.localSecret(for: $0, deviceId: deviceId) }
        guard let secret = credentials.load(.deviceSecret) ?? local else {
            BootLogFile.shared.note("[HUD] not paired: no device secret in the Keychain, and the supervisor is not on this Mac")
            connection = .error
            return false
        }
        guard let auth = DeviceAuth(deviceId: deviceId, deviceType: .mac, deviceSecret: secret) else {
            BootLogFile.shared.note("[HUD] the Keychain's device secret is not usable (an even number of hex characters is required)")
            connection = .error
            return false
        }
        commandSender = CommandSender(baseURL: location.url, auth: auth)
        let client = SSEClient(baseURL: location.url, deviceId: deviceId,
                               tokenManager: StreamTokenManager(deviceId: deviceId, auth: auth, baseURL: location.url))
        self.client = client
        let link = WeakLink(self)
        let opened = OpenFlag()
        let ended = AsyncStream<Void> { continuation in
            client.onConnect = {
                opened.set()
                Task { @MainActor in link.value?.opened() }
            }
            client.onEvent = { event in
                Task { @MainActor in link.value?.handle(event) }
            }
            client.onDisconnect = { continuation.finish() }
        }
        do {
            try await client.connect()
        } catch {
            self.client = nil
            return false
        }
        for await _ in ended {}
        self.client = nil
        answering.removeAll()
        isActive = false
        return opened.value
    }

    private func opened() {
        connection = .connected
        supervisorRunning = true
        // A fresh stream starts before the supervisor has said anything; it
        // replays its current lifecycle to every face that connects.
        systemStatus.reset()
        lifecycleDetail = ""
        power = nil
        setSight(nil)
    }

    private func handle(_ event: JARVISEvent) {
        switch event {
        case .daemon(let data):
            systemStatus.apply(lifecycleRaw: data.lifecycle, narration: data.narrationText)
            if data.lifecycle != nil { lifecycleDetail = data.narrationText }
        case .token(let data):
            answering.insert(data.commandId)
        case .complete(let data):
            answering.remove(data.commandId)
        case .power(let data):
            power = data
        case .sight(let data):
            if data.supersedes(sight) { setSight(data) }
        case .status, .action, .heartbeat:
            break
        }
        isActive = !answering.isEmpty
    }
}

extension SupervisorLink {
    /// The sight state shown, cleared when its expiry passes unrenewed (a kernel that stopped saying).
    func setSight(_ state: SightEvent?) {
        sightExpiry?.cancel()
        sight = state.flatMap { $0.expired(at: Date()) ? nil : $0 }
        guard let shown = sight, let expires = shown.expiresAt else { return }
        let wait = max(0, expires - Date().timeIntervalSince1970)
        sightExpiry = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(wait * 1_000_000_000))
            guard !Task.isCancelled, let self, self.sight == shown else { return }
            self.sight = nil
        }
    }
}

/// Weak reference for the stream's @Sendable callbacks.
private final class WeakLink: @unchecked Sendable {
    weak var value: SupervisorLink?
    init(_ value: SupervisorLink) { self.value = value }
}

/// Whether the stream was ever open, set from the stream's own queue.
private final class OpenFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var opened = false
    func set() { lock.lock(); opened = true; lock.unlock() }
    var value: Bool { lock.lock(); defer { lock.unlock() }; return opened }
}

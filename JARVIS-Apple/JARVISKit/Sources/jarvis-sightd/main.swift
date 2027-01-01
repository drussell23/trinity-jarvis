//  jarvis-sightd: owns the screen stream, for the JARVIS that started it.
//
//  Exit codes: 64 wrong use, 69 cannot serve, 75 another one already serves,
//  78 the channel key cannot be used.

import Foundation
import JARVISLink
import JARVISSight

func log(_ words: String) { FileHandle.standardError.write(Data("[jarvis-sightd] \(words)\n".utf8)) }

func fail(_ code: Int32, _ why: Any) -> Never {
    log("\(why)")
    exit(code)
}

/// The daemon once there is one, and what ends it: on one queue, so an exit
/// asked for twice is done once.
final class Ending: @unchecked Sendable {
    private let queue = DispatchQueue(label: "com.jarvis-sightd.ending", qos: .userInteractive)
    private var daemon: SightDaemon?

    func holds(_ daemon: SightDaemon) { queue.sync { self.daemon = daemon } }

    func end(_ why: String) {
        queue.async {
            log("stopping: \(why)")
            self.daemon?.stop()
            exit(0)
        }
    }
}

var arguments = Array(CommandLine.arguments.dropFirst())
guard arguments.first == "run" else {
    fail(64, "usage: jarvis-sightd run --dir DIR --parent PID --stale-after-ms N --exit-deadline-ms N --max-frame-bytes N --max-streams N [--offline]")
}
arguments.removeFirst()
let options: DaemonOptions
do { options = try DaemonOptions(arguments) } catch { fail(64, error) }

let ending = Ending()
let tether = ParentTether(parent: options.parent, deadlineSeconds: options.exitDeadlineMs / 1000,
                          onExit: { ending.end($0) }, terminate: { _exit(0) })
signal(SIGPIPE, SIG_IGN)
let signals = [SIGTERM, SIGINT, SIGHUP].map { number in
    signal(number, SIG_IGN)
    let source = DispatchSource.makeSignalSource(signal: number, queue: .global(qos: .userInteractive))
    source.setEventHandler { ending.end("signal \(number)") }
    source.resume()
    return source
}

do {
    let key = try ChannelKey.loadOrCreate(at: options.key)
    let captures = DispatchGroup()
    let daemon = SightDaemon(
        options: options, key: key,
        source: {
            options.offline ? OfflineSource() as CaptureSource
                : EngineSource(ending: captures, wakeDirectory: options.directory, say: { log($0) })
        },
        settle: { captures.wait() })
    ending.holds(daemon)
    try daemon.start()
    log("serving \(options.socket.path)\(options.offline ? " (offline: nothing is captured)" : "")")
} catch let error as ControlServerError {
    switch error {
    case .alreadyServed: fail(75, error)
    case .key: fail(78, error)
    default: fail(69, error)
    }
} catch { fail(69, error) }

withExtendedLifetime((tether, signals)) { dispatchMain() }

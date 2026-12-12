//  AppWatcher.swift
//  JARVISAudio
//
//  The applications on this Mac, as EVENTS for the backend's ASR context
//  registry (`backend/voice/asr_context.py`), which ranks them: running apps
//  by how recently they were activated, installed apps from the backend's own
//  inventory authority (`backend/system/app_library.py`, Spotlight-backed).
//
//    launched / terminated / activated   NSWorkspace notifications
//    inventory_changed                   an application directory's entries
//                                        changed (install, removal, rename)
//
//  The application directories are the system's own list
//  (`FileManager.urls(for: .applicationDirectory, in: .allDomainsMask)`), not
//  one written here. Only regular (Dock) applications are reported: agents and
//  helpers are not names anyone says.

#if canImport(AppKit)
import AppKit
import Foundation

public struct AppInfo: Sendable, Equatable {
    public var name: String
    public var bundleId: String?
    public var active: Bool

    public var json: [String: Any] {
        ["name": name, "bundle_id": bundleId ?? NSNull(), "active": active]
    }
}

public enum AppEvent: Sendable, Equatable {
    case launched(AppInfo), terminated(AppInfo), activated(AppInfo)
    case inventoryChanged(directory: String)

    public var json: [String: Any] {
        switch self {
        case .launched(let a): return ["type": "app_event", "event": "launched", "app": a.json]
        case .terminated(let a): return ["type": "app_event", "event": "terminated", "app": a.json]
        case .activated(let a): return ["type": "app_event", "event": "activated", "app": a.json]
        case .inventoryChanged(let d): return ["type": "app_event", "event": "inventory_changed", "directory": d]
        }
    }
}

/// Main-thread observer; events are handed to `sink` as values.
@MainActor
public final class AppWatcher {
    private var observers: [NSObjectProtocol] = []
    private var sources: [DispatchSourceFileSystemObject] = []
    private let sink: @Sendable (AppEvent) -> Void

    public init(sink: @escaping @Sendable (AppEvent) -> Void) {
        self.sink = sink
    }

    nonisolated static func info(_ app: NSRunningApplication?) -> AppInfo? {
        guard let app, app.activationPolicy == .regular, let name = app.localizedName, !name.isEmpty else { return nil }
        return AppInfo(name: name, bundleId: app.bundleIdentifier, active: app.isActive)
    }

    /// The regular applications running now.
    public nonisolated static func running() -> [AppInfo] {
        NSWorkspace.shared.runningApplications.compactMap { info($0) }
    }

    public func start() {
        guard observers.isEmpty else { return }
        let center = NSWorkspace.shared.notificationCenter
        let sink = self.sink
        let kinds: [(Notification.Name, @Sendable (AppInfo) -> AppEvent)] = [
            (NSWorkspace.didLaunchApplicationNotification, { .launched($0) }),
            (NSWorkspace.didTerminateApplicationNotification, { .terminated($0) }),
            (NSWorkspace.didActivateApplicationNotification, { .activated($0) }),
        ]
        for (name, make) in kinds {
            observers.append(center.addObserver(forName: name, object: nil, queue: .main) { note in
                let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
                if let a = Self.info(app) { sink(make(a)) }
            })
        }
        for dir in FileManager.default.urls(for: .applicationDirectory, in: .allDomainsMask) {
            let fd = open(dir.path, O_EVTONLY)
            guard fd >= 0 else { continue }
            let src = DispatchSource.makeFileSystemObjectSource(fileDescriptor: fd, eventMask: [.write, .rename, .delete],
                                                                queue: .main)
            let path = dir.path
            src.setEventHandler { sink(.inventoryChanged(directory: path)) }
            src.setCancelHandler { close(fd) }
            src.resume()
            sources.append(src)
        }
    }

    public func stop() {
        for o in observers { NSWorkspace.shared.notificationCenter.removeObserver(o) }
        observers.removeAll()
        for s in sources { s.cancel() }
        sources.removeAll()
    }
}
#endif

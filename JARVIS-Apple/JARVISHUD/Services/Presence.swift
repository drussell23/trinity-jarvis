/// Presence — whether JARVIS is there, as the halo and the menu-bar icon show it.
///
/// ONE ANSWER FOR TWO SURFACES
/// ---------------------------
/// The icon and the halo each decided their own colour from the connection
/// alone: the icon green/yellow/grey/red from `ConnectionStatus`, the halo
/// green unless disconnected (green while connecting and on error). Neither
/// knew whether the body behind the connection could do anything: a backend
/// that had bound its port but was minutes from understanding a command
/// showed the same green as one that was ready.
///
/// The body says so itself. `unified_supervisor.py` keeps one readiness
/// authority (`backend/core/progressive_readiness.py`) and projects it onto
/// the event stream as the lifecycle this app already decodes
/// (`SystemLifecycle`, via `backend/api/readiness_face.py`), replayed to every
/// face the moment it connects. Presence is that lifecycle together with the
/// connection, decided here once and drawn by both surfaces:
///
/// * green  `online`   — connected, and the supervisor says it is ready.
/// * yellow `starting` — the supervisor is running but not ready yet: still
///                       booting, or not reachable yet while it starts.
/// * yellow `degraded` — ready, with part of it failed (named in the menu).
/// * red    `offline`  — no supervisor to reach.
import AppKit
import SwiftUI
import JARVISKit

enum Presence: Equatable, Sendable {
    case online
    case starting
    case degraded
    case offline

    /// The presence for what the app knows: the connection to the backend,
    /// the lifecycle the backend reported over it, and whether the
    /// supervisor that owns the backend is running at all.
    init(connection: ConnectionStatus, lifecycle: SystemLifecycle, supervisorRunning: Bool) {
        switch connection {
        case .connected:
            switch lifecycle {
            case .ready: self = .online
            case .degraded: self = .degraded
            // Connected but nothing said yet, or still hydrating.
            case .connecting, .hydrating: self = .starting
            }
        case .connecting, .disconnected, .error:
            // Unreachable: a supervisor that is running is still binding (or
            // restarting) its backend; without one, JARVIS is not there.
            self = supervisorRunning ? .starting : .offline
        }
    }

    /// The menu's first line.
    func title(detail: String) -> String {
        let base: String
        switch self {
        case .online: base = "JARVIS — Online"
        case .starting: base = "JARVIS — Starting"
        case .degraded: base = "JARVIS — Online, degraded"
        case .offline: base = "JARVIS — Offline"
        }
        return detail.isEmpty || self == .offline ? base : "\(base): \(detail)"
    }

    /// The colour both surfaces draw, from the app's shared palette
    /// (Shared/JARVISColors.swift).
    var color: NSColor {
        switch self {
        case .online: return NSColor(Color.jarvisSuccessAlt)
        case .starting, .degraded: return NSColor(Color.jarvisWarning)
        case .offline: return NSColor(Color.jarvisError)
        }
    }

    /// One breath of the halo, seconds: calm when all is well, quicker when
    /// something wants attention. nil: still.
    var breathSeconds: CFTimeInterval? {
        switch self {
        case .online: return 4.0
        case .starting: return 2.0
        case .degraded: return 1.5
        case .offline: return nil
        }
    }

    /// Strength of the halo's glow.
    var glowIntensity: CGFloat {
        switch self {
        case .online: return 0.15
        case .starting: return 0.2
        case .degraded: return 0.25
        case .offline: return 0.2
        }
    }
}

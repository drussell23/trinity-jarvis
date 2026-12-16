import SwiftUI
import AppKit
import Combine
import JARVISKit

@main
struct JARVISHUDApp: App {
    @NSApplicationDelegateAdaptor(HUDAppDelegate.self) var appDelegate
    var body: some Scene {
        WindowGroup { Text("").frame(width: 0, height: 0).hidden() }
            .windowStyle(.hiddenTitleBar)
    }
}

/// JARVIS's face on the Mac: the halo around the screen and the menu-bar
/// item, both showing one `Presence` — whether `unified_supervisor.py` is
/// there and ready (Services/Presence.swift, Services/SupervisorLink.swift).
/// The microphone, the voice, the eyes and the backend are the supervisor's;
/// this app opens none of them.
@MainActor
class HUDAppDelegate: NSObject, NSApplicationDelegate {
    let supervisor = SupervisorLink()

    private var borderWindow: LivingBorderWindow?
    private var statusItem: NSStatusItem?
    private var statusMenu: NSMenu?
    private var subs = Set<AnyCancellable>()
    private static let titleTag = 100
    /// The menu's line for whether JARVIS keeps the Mac awake (hidden until said).
    private static let powerTag = 101
    private static let sightTag = 102
    private var power: PowerEvent?
    private var sight: SightEvent?
    private var shown: (presence: Presence, active: Bool) = (.offline, false)

    nonisolated func applicationDidFinishLaunching(_ notification: Notification) {
        // Output goes to a file when a supervisor launched us, and a file is
        // fully buffered: everything printed was lost with the process. By
        // the line, so the log holds what the app said up to the moment it
        // stopped.
        setlinebuf(stdout)
        Task { @MainActor in
            for w in NSApp.windows { w.orderOut(nil) }
            NSApp.setActivationPolicy(.accessory)
            // Awaited: a stale copy still draws its own halo and menu item
            // until it is actually gone.
            await self.terminateOlderInstancesIfNeeded()
            BootLogFile.shared.note("[HUD] JARVIS's face — halo and menu-bar item; the microphone, voice, screen and backend are the supervisor's")
            self.setupMenuBar()
            // The halo is always there: its colour is the answer.
            self.borderWindow = LivingBorderWindow()
            // Launched by the supervisor, the face leaves with it (a launch
            // from Finder has launchd as its parent and is not watched).
            // NSApp.terminate runs the normal shutdown path.
            ParentWatch.arm {
                NSApp.terminate(nil)
            }
            self.bindPresence()
            self.supervisor.start()
        }
    }

    nonisolated func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    nonisolated func applicationWillTerminate(_ notification: Notification) {
        MainActor.assumeIsolated { supervisor.shutdown() }
    }

    // MARK: - Presence -> halo, icon, menu

    /// Both surfaces follow the one presence, as it changes (no polling).
    private func bindPresence() {
        supervisor.presence
            .combineLatest(supervisor.$isActive.removeDuplicates(), supervisor.$lifecycleDetail.removeDuplicates(),
                           supervisor.$power.removeDuplicates())
            .receive(on: RunLoop.main)
            .sink { [weak self] presence, active, narration, power in
                guard let self else { return }
                self.borderWindow?.updateState(presence)
                self.power = power
                self.shown = (presence, active)
                self.updateIcon(presence, active: active)
                self.updatePowerLine(presence == .offline ? nil : power)
                // The supervisor's own words for what it is doing, while it
                // is not simply online.
                self.statusMenu?.item(withTag: Self.titleTag)?.title =
                    presence.title(detail: presence == .online ? "" : narration)
            }
            .store(in: &subs)
        // Whether JARVIS watches the screen and who sends pictures: its own mark and menu line.
        supervisor.$sight.removeDuplicates()
            .receive(on: RunLoop.main)
            .sink { [weak self] sight in
                guard let self else { return }
                self.sight = sight
                self.updateSightLine(sight)
                self.updateIcon(self.shown.presence, active: self.shown.active)
            }
            .store(in: &subs)
    }

    // MARK: - Menu Bar

    private func setupMenuBar() {
        guard statusItem == nil else { return }

        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        statusItem = item
        updateIcon(.offline, active: false)

        let menu = NSMenu()
        menu.addItem(withTitle: Presence.offline.title(detail: ""), action: nil, keyEquivalent: "").tag = Self.titleTag
        // Whether JARVIS keeps the Mac awake, in its own words (core.power_leases).
        let powerLine = NSMenuItem(title: "", action: nil, keyEquivalent: "")
        powerLine.tag = Self.powerTag
        powerLine.isHidden = true
        menu.addItem(powerLine)
        // Whether JARVIS is watching the screen or sending pictures (core.sight_indicator).
        let sightLine = NSMenuItem(title: "", action: nil, keyEquivalent: "")
        sightLine.tag = Self.sightTag
        sightLine.isHidden = true
        menu.addItem(sightLine)
        menu.addItem(.separator())

        let cmd = NSMenuItem(title: "Quick Command...", action: #selector(showQuickCommand), keyEquivalent: "k")
        cmd.keyEquivalentModifierMask = [.command, .shift]
        cmd.target = self
        menu.addItem(cmd)

        menu.addItem(.separator())

        // Quits the face; JARVIS (the supervisor) keeps running.
        let quit = NSMenuItem(title: "Quit JARVIS HUD", action: #selector(quitApp), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)

        statusMenu = menu
        item.menu = menu
    }

    // MARK: - Menu Actions

    @objc private func showQuickCommand() {
        let alert = NSAlert()
        alert.messageText = "JARVIS"
        alert.informativeText = "Command:"
        alert.alertStyle = .informational
        alert.addButton(withTitle: "Send")
        alert.addButton(withTitle: "Cancel")
        let input = NSTextField(frame: NSRect(x: 0, y: 0, width: 300, height: 24))
        input.placeholderString = "Ask JARVIS anything..."
        alert.accessoryView = input
        NSApp.activate(ignoringOtherApps: true)
        guard alert.runModal() == .alertFirstButtonReturn, !input.stringValue.isEmpty else { return }
        let text = input.stringValue
        Task {
            do {
                try await self.supervisor.send(text)
            } catch {
                BootLogFile.shared.note("[HUD] Quick Command not delivered: \(error)")
                let failed = NSAlert()
                failed.messageText = "JARVIS did not receive that"
                failed.informativeText = "The supervisor is not reachable right now (\(error))."
                failed.runModal()
            }
        }
    }

    @objc private func quitApp() { NSApp.terminate(nil) }

    // MARK: - Power

    /// The menu's power line: the badge ("AC · Awake (the microphone is
    /// listening)"), and what yielded it when it did. Hidden while the
    /// supervisor has not said, or is not there.
    private func updatePowerLine(_ power: PowerEvent?) {
        guard let item = statusMenu?.item(withTag: Self.powerTag) else { return }
        guard let power else { item.isHidden = true; return }
        item.title = "⚡ " + power.badge
        item.toolTip = power.why
        item.isHidden = false
    }

    /// The menu's sight line ("Watching the screen · Sending: …"), hidden while JARVIS does neither.
    private func updateSightLine(_ sight: SightEvent?) {
        guard let item = statusMenu?.item(withTag: Self.sightTag) else { return }
        let line = sight?.line ?? ""
        item.title = "👁 " + line
        item.isHidden = line.isEmpty
    }

    // MARK: - Icon

    private func updateIcon(_ presence: Presence, active: Bool) {
        guard let button = statusItem?.button else { return }
        let mark = presence == .offline ? PowerEvent.Mark.none : (power?.mark ?? .none)
        let looking = presence == .offline ? nil : sight
        button.image = drawReactor(presence, active: active, power: mark,
                                   watching: looking?.watching ?? false, sending: looking?.sending ?? false)
        button.image?.isTemplate = false
        button.toolTip = power.map { "JARVIS · \($0.badge)" } ?? "JARVIS"
    }

    /// The reactor, and -- only while JARVIS holds the Mac awake (amber) or
    /// has let go for safety (red) -- a small dot at its lower right. While
    /// sleep is allowed there is nothing to see.
    private func drawReactor(_ presence: Presence, active: Bool, power: PowerEvent.Mark,
                             watching: Bool, sending: Bool) -> NSImage {
        let s = NSSize(width: 18, height: 18)
        let color = presence.color
        return NSImage(size: s, flipped: false) { r in
            let ctx = NSGraphicsContext.current!.cgContext
            let c = CGPoint(x: r.midX, y: r.midY)
            // Working: a white core inside a bright ring.
            let core: NSColor = active && presence == .online ? .white : color
            let ring = color.withAlphaComponent(active ? 0.9 : 0.5)
            ctx.setStrokeColor(ring.cgColor); ctx.setLineWidth(active ? 2.0 : 1.5)
            ctx.addEllipse(in: r.insetBy(dx: 1, dy: 1)); ctx.strokePath()
            ctx.setStrokeColor(core.cgColor); ctx.setLineWidth(1.0)
            ctx.addEllipse(in: r.insetBy(dx: 4, dy: 4)); ctx.strokePath()
            ctx.setFillColor(core.cgColor)
            let sz: CGFloat = active ? 5 : 4
            ctx.fillEllipse(in: CGRect(x: c.x-sz/2, y: c.y-sz/2, width: sz, height: sz))
            ctx.setStrokeColor(core.withAlphaComponent(0.7).cgColor); ctx.setLineWidth(0.8)
            for a in stride(from: 0.0, to: .pi*2, by: .pi*2/3) {
                ctx.move(to: CGPoint(x: c.x+4*cos(a), y: c.y+4*sin(a)))
                ctx.addLine(to: CGPoint(x: c.x+7*cos(a), y: c.y+7*sin(a)))
            }
            ctx.strokePath()
            if power != .none {
                let dot: NSColor = power == .yielded ? .systemRed : .systemOrange
                let d: CGFloat = 5
                let spot = CGRect(x: r.maxX - d, y: r.minY, width: d, height: d)
                ctx.setFillColor(NSColor.black.withAlphaComponent(0.6).cgColor)
                ctx.fillEllipse(in: spot.insetBy(dx: -0.75, dy: -0.75))
                ctx.setFillColor(dot.cgColor)
                ctx.fillEllipse(in: spot)
            }
            // Watching: a cyan dot at the upper left; pictures leaving: a magenta one at the upper right.
            for (on, color, x) in [(watching, NSColor.systemTeal, r.minX), (sending, NSColor.systemPink, r.maxX - 5)]
            where on {
                let spot = CGRect(x: x, y: r.maxY - 5, width: 5, height: 5)
                ctx.setFillColor(NSColor.black.withAlphaComponent(0.6).cgColor)
                ctx.fillEllipse(in: spot.insetBy(dx: -0.75, dy: -0.75))
                ctx.setFillColor(color.cgColor)
                ctx.fillEllipse(in: spot)
            }
            return true
        }
    }

    // MARK: - Older copies

    /// Remove HUD instances left over from previous runs, and PROVE they are gone.
    ///
    /// The previous implementation called `forceTerminate()` and returned. That
    /// method's `Bool` was discarded, nothing waited, and nothing verified — so
    /// on 2026-08-06 this ran at 12:04:24 against orphan pid 80876, failed, and
    /// said nothing. A request is not an outcome.
    ///
    /// Graceful `terminate()` first, deliberately. `forceTerminate()` is
    /// uncatchable, so the target never runs its shutdown and its Python
    /// brainstem child is orphaned at the instant we kill its parent — reaping
    /// one orphan by creating another. `terminate()` routes through AppKit's
    /// normal quit path, and the target takes its own children with it.
    ///
    /// Async because it now actually waits. Startup must not race a dying
    /// instance for the ports, microphone and socket it has not released yet,
    /// and the wait must not block the main thread while it happens.
    private func terminateOlderInstancesIfNeeded() async {
        guard let bundleIdentifier = Bundle.main.bundleIdentifier else { return }

        let currentPID = ProcessInfo.processInfo.processIdentifier

        // Identity, not ports — the same principle BrainstemLauncher's reaper
        // documents. A bundle identifier says "this is another copy of us";
        // holding a port says only "something is here".
        let duplicates = NSRunningApplication.runningApplications(withBundleIdentifier: bundleIdentifier)
            .filter { $0.processIdentifier != currentPID }

        guard !duplicates.isEmpty else { return }

        BootLogFile.shared.note("[HUD] found \(duplicates.count) older instance(s) — reaping before startup")

        // Phased, not a task group. `NSRunningApplication` is not Sendable, and
        // a task group would carry it across an isolation boundary — which Swift
        // 6's region checker rejects, and rightly. `reapAll` asks all of them at
        // once and shares a single grace window, so N stale instances still cost
        // one wait rather than N.
        let outcomes = await ProcessReaper.reapAll(
            duplicates.map { app in
                ProcessReaper.Target(
                    pid: app.processIdentifier,
                    requestExit: { app.terminate() },
                    force: { app.forceTerminate() }
                )
            },
            label: "HUD instance"
        )

        if outcomes.contains(.survived) {
            // Named at startup rather than discovered later as "the app is
            // behaving strangely". The instance is still there; the operator
            // should know why things may contend.
            BootLogFile.shared.note("[HUD] ⚠️ an older instance could not be removed — two halos and two menu items until it goes")
        }
    }
}

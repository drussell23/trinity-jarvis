// JARVISHUD/Views/LivingBorderWindow.swift
// The Living Border — JARVIS's presence, drawn around the screen.
// A full-screen borderless window that renders an animated glow around
// the screen edges. Ignores ALL mouse events. Takes zero workspace.

import AppKit
import QuartzCore

class LivingBorderWindow: NSWindow {

    private var borderLayer: CAShapeLayer?
    private var glowLayer: CAShapeLayer?
    /// What the halo shows (Services/Presence.swift): the same answer the
    /// menu-bar icon draws. Until the app knows anything, JARVIS is not there.
    private var currentState: Presence = .offline

    /// The screen the halo surrounds: the user's own — the one holding the
    /// menu bar (`NSScreen.screens` puts it first). Not `NSScreen.main`,
    /// which is whichever screen has the key window, and can be JARVIS's
    /// ghost display.
    private static var homeScreen: NSScreen? { NSScreen.screens.first }

    init() {
        let frame = Self.homeScreen?.frame ?? .zero
        super.init(contentRect: frame, styleMask: .borderless, backing: .buffered, defer: false)

        // Window properties — completely invisible to interaction
        self.isOpaque = false
        self.backgroundColor = .clear
        self.hasShadow = true  // Enable so CALayer shadows render the glow
        self.level = .floating  // Above normal windows but below modal panels
        self.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        self.ignoresMouseEvents = true  // CRITICAL: passes ALL events through
        self.titlebarAppearsTransparent = true
        self.titleVisibility = .hidden

        // Set up the content view with layers
        let view = NSView(frame: NSRect(origin: .zero, size: frame.size))
        view.wantsLayer = true
        view.layer?.backgroundColor = .clear
        view.layer?.masksToBounds = false  // Allow glow to render outside bounds
        view.autoresizingMask = [.width, .height]
        self.contentView = view

        setupBorderLayers()

        // The halo was sized once, at launch: when the screen changed under it
        // (a resolution or HiDPI change, a display attached or removed) it
        // stayed at the old size — a box in one corner of the screen
        // (2026-11-16). It follows every change macOS reports.
        // (A selector observer: macOS removes it when the window goes.)
        NotificationCenter.default.addObserver(
            self, selector: #selector(screensChanged),
            name: NSApplication.didChangeScreenParametersNotification, object: nil)
        fitToScreen()
    }

    @objc private func screensChanged(_ note: Notification) {
        fitToScreen()
    }

    // MARK: - Geometry

    /// Cover the home screen exactly, and redraw the edge at its size. With no
    /// screen at all (every display asleep or gone), there is nothing to draw on.
    private func fitToScreen() {
        guard let screen = Self.homeScreen else {
            orderOut(nil)
            return
        }
        setFrame(screen.frame, display: true)
        let bounds = contentView?.bounds ?? NSRect(origin: .zero, size: screen.frame.size)
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        glowLayer?.path = CGPath(rect: bounds.insetBy(dx: -2, dy: -2), transform: nil)
        borderLayer?.path = CGPath(rect: bounds, transform: nil)
        CATransaction.commit()
        orderFrontRegardless()
    }

    // MARK: - Border Rendering

    private func setupBorderLayers() {
        guard let view = contentView, let layer = view.layer else { return }

        // Outer glow layer (soft, wide — the ambient breathing effect).
        // Paths are drawn by fitToScreen, at the screen's current size.
        let glow = CAShapeLayer()
        glow.fillColor = nil
        glow.strokeColor = currentState.color.withAlphaComponent(0.3).cgColor
        glow.lineWidth = 12
        glow.shadowColor = currentState.color.cgColor
        glow.shadowRadius = 25
        glow.shadowOpacity = 0.6
        glow.shadowOffset = .zero
        layer.addSublayer(glow)
        glowLayer = glow

        // Inner border layer (sharp, visible edge line)
        let border = CAShapeLayer()
        border.fillColor = nil
        border.strokeColor = currentState.color.withAlphaComponent(0.5).cgColor
        border.lineWidth = 3
        layer.addSublayer(border)
        borderLayer = border

        // Start breathing animation
        startBreathing()
    }

    private func startBreathing() {
        guard let duration = currentState.breathSeconds else {
            borderLayer?.removeAllAnimations()
            glowLayer?.removeAllAnimations()
            return
        }

        let intensity = currentState.glowIntensity
        let color = currentState.color

        // Glow opacity animation
        let glowAnim = CABasicAnimation(keyPath: "shadowOpacity")
        glowAnim.fromValue = Float(intensity * 0.3)
        glowAnim.toValue = Float(intensity)
        glowAnim.duration = duration
        glowAnim.autoreverses = true
        glowAnim.repeatCount = .infinity
        glowAnim.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
        glowLayer?.add(glowAnim, forKey: "breathe-glow")

        // Border opacity animation
        let borderAnim = CABasicAnimation(keyPath: "strokeColor")
        borderAnim.fromValue = color.withAlphaComponent(intensity * 0.4).cgColor
        borderAnim.toValue = color.withAlphaComponent(intensity).cgColor
        borderAnim.duration = duration
        borderAnim.autoreverses = true
        borderAnim.repeatCount = .infinity
        borderAnim.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
        borderLayer?.add(borderAnim, forKey: "breathe-border")

        // Shadow radius pulse
        let radiusAnim = CABasicAnimation(keyPath: "shadowRadius")
        radiusAnim.fromValue = 8
        radiusAnim.toValue = 20
        radiusAnim.duration = duration
        radiusAnim.autoreverses = true
        radiusAnim.repeatCount = .infinity
        radiusAnim.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
        glowLayer?.add(radiusAnim, forKey: "breathe-radius")
    }

    // MARK: - State Updates

    func updateState(_ newState: Presence) {
        guard newState != currentState else { return }
        currentState = newState

        let color = newState.color
        let intensity = newState.glowIntensity

        // Update colors
        CATransaction.begin()
        CATransaction.setAnimationDuration(0.5)
        borderLayer?.strokeColor = color.withAlphaComponent(intensity).cgColor
        glowLayer?.strokeColor = color.withAlphaComponent(intensity * 0.5).cgColor
        glowLayer?.shadowColor = color.cgColor
        glowLayer?.shadowOpacity = Float(intensity)
        CATransaction.commit()

        // Restart breathing with new speed
        startBreathing()
    }
}

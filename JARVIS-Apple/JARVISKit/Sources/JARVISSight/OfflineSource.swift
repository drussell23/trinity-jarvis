//  OfflineSource.swift
//  JARVISSight
//
//  A source that captures nothing: it answers as the engine would for a still
//  screen. For the channel and the states, without a screen or a permission.

import Foundation

public final class OfflineSource: CaptureSource, @unchecked Sendable {
    private let lock = NSLock()
    private var epoch: UInt64 = 0
    private var report: (@Sendable (SourceReport) -> Void)?

    public init() {}

    public func open(_ plan: CapturePlan, report: @escaping @Sendable (SourceReport) -> Void) {
        lock.withLock { self.report = report }
    }

    public func applications(_ told: @escaping @Sendable ([RunningApplication]?) -> Void) { told([]) }
    public func start(_ scope: CaptureScope) { confirm() }
    public func rate(_ framesPerSecond: Int, _ told: @escaping @Sendable (Bool) -> Void) { told(true) }
    public func rescope(_ scope: CaptureScope) { confirm() }
    public func quarantine() { lock.withLock { epoch += 1 } }
    public func seed(_ epoch: UInt64) { lock.withLock { epoch == self.epoch ? report : nil }?(.frame(epoch)) }
    public func takeNow() {}
    public func hide(_ set: HiddenSet) {}
    public func stop() { lock.withLock { report = nil } }

    private func confirm() {
        let (told, now) = lock.withLock { () -> ((@Sendable (SourceReport) -> Void)?, UInt64) in
            epoch += 1
            return (report, epoch)
        }
        told?(.applied(now))
    }
}

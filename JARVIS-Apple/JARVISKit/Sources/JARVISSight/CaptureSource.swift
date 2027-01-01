//  CaptureSource.swift
//  JARVISSight
//
//  What the service needs of whatever captures the screen. The engine is one;
//  a test's is another. Reports may come on any queue.

/// Which windows may be captured. Who decides is the kernel's `capture_scope`.
public struct CaptureScope: Equatable, Sendable {
    public let applications: Set<String>
    public let exceptWindows: Set<UInt32>

    public init(applications: Set<String>, exceptWindows: Set<UInt32>) {
        self.applications = applications
        self.exceptWindows = exceptWindows
    }

    /// The whole desktop, in place of an application's name (CSightCapture/capture_scope.h).
    public static let everything = "*"

    /// Whether this hides anything *before* showed.
    public func hides(from before: CaptureScope) -> Bool {
        !(applications.contains(Self.everything) || before.applications.isSubset(of: applications)) || !exceptWindows.isSubset(of: before.exceptWindows)
    }
}

/// One stream, as the kernel asks for it.
public struct CapturePlan: Equatable, Sendable {
    public let ring: String
    /// A window's id; 0: the display (0: the main one).
    public let window: UInt32
    public let display: UInt32
    public let framesPerSecond: Int
    public let skipIdleFrames: Bool
    /// The longest macOS may take to list what can be shared, and to confirm a filter.
    public let listTimeoutMs: UInt32
    public let changeTimeoutMs: UInt32
    /// How changes of the screen are told; nil: they are not.
    public let events: EventSettings?
}

public enum SourceReport: Equatable, Sendable {
    /// The filter asked for last is confirmed, under this epoch.
    case applied(UInt64)
    /// A picture is in the ring under this epoch (the first is enough).
    case frame(UInt64)
    case failed(SightReason)
    /// Something the screen showed changed.
    case drew(ScreenDelta)
    /// What is hidden was read too long ago to speak for what is shown now.
    case hiddenDue
}

public struct RunningApplication: Equatable, Sendable {
    public let bundle: String
    public let pid: Int32
}

/// One stream's capture. Nothing here may block its caller. `start` and
/// `rescope` each end in one `applied` or `failed`.
public protocol CaptureSource: AnyObject, Sendable {
    /// Made, not started: nothing is captured yet.
    func open(_ plan: CapturePlan, report: @escaping @Sendable (SourceReport) -> Void)
    /// What runs and could be captured; nil when macOS does not say. The next
    /// filter is built from the same answer.
    func applications(_ told: @escaping @Sendable ([RunningApplication]?) -> Void)
    func start(_ scope: CaptureScope)
    func rate(_ framesPerSecond: Int, _ told: @escaping @Sendable (Bool) -> Void)
    func rescope(_ scope: CaptureScope)
    /// Keep no picture until a later `rescope` is confirmed.
    func quarantine()
    /// The places whose content is held back from now on.
    func hide(_ set: HiddenSet)
    /// Put one picture in the ring under the filter of *epoch*.
    func seed(_ epoch: UInt64)
    /// Put a picture taken now in the ring, stamped with when it was asked for
    /// and when it came. No change of the screen: no reader is woken.
    func takeNow()
    /// The end of it: nothing is reported after.
    func stop()
}

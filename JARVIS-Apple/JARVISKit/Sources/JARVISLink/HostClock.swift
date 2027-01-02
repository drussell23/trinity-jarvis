//  HostClock.swift
//  JARVISLink

import Darwin

/// Mach host time ↔ seconds, from the kernel's own timebase.
public enum HostClock {
    private static let timebase: (numer: UInt32, denom: UInt32) = {
        var info = mach_timebase_info_data_t()
        mach_timebase_info(&info)
        return (info.numer, info.denom)
    }()

    public static var now: UInt64 { mach_absolute_time() }

    public static func seconds(ofTicks ticks: UInt64) -> Double {
        Double(ticks) * Double(timebase.numer) / Double(timebase.denom) / 1e9
    }

    public static func ticks(ofSeconds s: Double) -> UInt64 {
        UInt64(max(0, s) * 1e9 * Double(timebase.denom) / Double(timebase.numer))
    }

    /// `b - a` in seconds (negative when b precedes a).
    public static func seconds(from a: UInt64, to b: UInt64) -> Double {
        b >= a ? seconds(ofTicks: b - a) : -seconds(ofTicks: a - b)
    }

    public static func add(seconds s: Double, to t: UInt64) -> UInt64 {
        s >= 0 ? t &+ ticks(ofSeconds: s) : t &- ticks(ofSeconds: -s)
    }
}

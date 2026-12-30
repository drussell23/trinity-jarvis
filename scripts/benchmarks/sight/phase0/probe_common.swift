// probe_common -- what the measuring helpers of the sight benchmark share. Not production code.
//
// How a helper speaks (JSON lines on stdout), how it is asked (`--name value`), how it waits for the
// harness between stages, and what this process's own memory ledger says.
import Darwin
import Foundation

func say(_ line: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: line, options: [.sortedKeys]),
          let text = String(data: data, encoding: .utf8) else { return }
    print(text)
    fflush(stdout)
}

func refuse(_ why: String) -> Never {
    say(["refused": why])
    exit(3)
}

/// `--name value` pairs. Every value is the harness's (the policy's): none is defaulted here.
struct Asked {
    private var given: [String: String] = [:]

    init(_ arguments: [String]) {
        var index = 1
        while index + 1 < arguments.count {
            given[String(arguments[index].dropFirst(2))] = arguments[index + 1]
            index += 2
        }
    }

    func text(_ name: String) -> String {
        guard let value = given[name] else { refuse("--\(name) was not given") }
        return value
    }

    func number(_ name: String) -> Double {
        guard let value = Double(text(name)), value > 0 else { refuse("--\(name) must be a positive number") }
        return value
    }

    /// A comma-separated list; an empty one is a list of nothing.
    func list(_ name: String) -> [String] {
        text(name).split(separator: ",").map(String.init)
    }
}

/// This process's own memory ledger, in bytes. `footprint` is what it is charged with; a `_nofootprint`
/// entry is memory it owns that the OS does NOT count in that figure.
func ledger() -> [String: Any] {
    var info = task_vm_info_data_t()
    var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<natural_t>.size)
    let got = withUnsafeMutablePointer(to: &info) { pointer in
        pointer.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
            task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count)
        }
    }
    guard got == KERN_SUCCESS else { return [:] }
    return ["footprint": info.phys_footprint, "footprint_peak": info.ledger_phys_footprint_peak,
            "graphics_footprint": info.ledger_tag_graphics_footprint,
            "graphics_nofootprint": info.ledger_tag_graphics_nofootprint,
            "media_footprint": info.ledger_tag_media_footprint,
            "media_nofootprint": info.ledger_tag_media_nofootprint,
            "neural_footprint": info.ledger_tag_neural_footprint,
            "neural_nofootprint": info.ledger_tag_neural_nofootprint]
}

/// Say that *name* has been reached, and stay exactly there until the harness has read every process
/// ("go"). A closed stdin ends the helper.
func stage(_ name: String, _ more: [String: Any] = [:]) {
    say(["stage": name, "ledger": ledger(), "found": more])
    guard readLine() != nil else { exit(0) }
}

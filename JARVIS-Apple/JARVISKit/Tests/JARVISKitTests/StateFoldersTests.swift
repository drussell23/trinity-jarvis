import Foundation
import Testing
@testable import JARVISKit

/// StateFolders reads what backend/core/state_dirs.py decided: told, else
/// published, else temporary for this process -- and never decides it again.
@Suite struct StateFoldersTests {
    func scratch() throws -> URL {
        let dir = URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
            .appendingPathComponent("state-folders-\(getpid())-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    func publish(_ body: [String: Any], in dir: URL) throws -> [String: String] {
        let record = dir.appendingPathComponent("folders.json")
        try JSONSerialization.data(withJSONObject: body).write(to: record)
        return ["HOME": dir.path, "JARVIS_LAYOUT_FILE": dir.appendingPathComponent("layout.json").path]
    }

    @Test func aToldFolderWins() throws {
        let dir = try scratch(); defer { try? FileManager.default.removeItem(at: dir) }
        var env = try publish(["schema": 1, "folders": ["data": "/published"]], in: dir)
        env["JARVIS_DATA_DIR"] = "/told"
        let f = StateFolders.folder(.data, environment: env)
        #expect(f.url.path == "/told" && f.source == .environment)
    }

    @Test func thePublishedRecordIsReadBesideTheLayoutRecord() throws {
        let dir = try scratch(); defer { try? FileManager.default.removeItem(at: dir) }
        let env = try publish(["schema": 1, "layout": "standard",
                               "folders": ["data": "/p/data", "log": "/p/logs"]], in: dir)
        #expect(StateFolders.publishedRecord(environment: env).path == dir.appendingPathComponent("folders.json").path)
        let f = StateFolders.folder(.data, environment: env)
        #expect(f.url.path == "/p/data")
        #expect(f.source == .published(dir.appendingPathComponent("folders.json").path))
        #expect(StateFolders.folder(.log, environment: env).url.path == "/p/logs")
    }

    @Test func withoutALayoutFileTheRecordIsInApplicationSupport() {
        let url = StateFolders.publishedRecord(environment: ["HOME": "/h"])
        #expect(url.path == "/h/Library/Application Support/JARVIS/config/folders.json")
    }

    @Test func aRecordOfAnotherSchemaOrARelativePathIsNotBelieved() throws {
        for body: [String: Any] in [["schema": 2, "folders": ["data": "/p"]],
                                    ["schema": 1, "folders": ["data": "relative"]],
                                    ["schema": 1, "folders": "nope"]] {
            let dir = try scratch(); defer { try? FileManager.default.removeItem(at: dir) }
            let env = try publish(body, in: dir)
            #expect(StateFolders.folder(.data, environment: env).source == .temporary)
        }
    }

    @Test func untoldAndUnpublishedIsTemporaryAndSaysSo() throws {
        let dir = try scratch(); defer { try? FileManager.default.removeItem(at: dir) }
        let env = ["HOME": dir.path]
        let f = StateFolders.folder(.runtime, environment: env)
        #expect(f.source == .temporary)
        #expect(f.url.lastPathComponent == "runtime")
        #expect(f.url.deletingLastPathComponent().lastPathComponent == "jarvis-\(getuid())")
        #expect(!f.url.path.contains(".jarvis"))
    }

    @Test func aTildeInAToldFolderIsTheHomeFolder() {
        #expect(StateFolders.folder(.cache, environment: ["HOME": "/h", "JARVIS_CACHE_DIR": "~/c"]).url.path == "/h/c")
    }

    @Test func eachRoleIsNamedAsTheResolverNamesIt() {
        #expect(StateFolders.Role.allCases.map(\.environmentKey) ==
                ["JARVIS_CONFIG_DIR", "JARVIS_DATA_DIR", "JARVIS_CACHE_DIR",
                 "JARVIS_MODELS_DIR", "JARVIS_LOG_DIR", "JARVIS_RUNTIME_DIR"])
    }
}

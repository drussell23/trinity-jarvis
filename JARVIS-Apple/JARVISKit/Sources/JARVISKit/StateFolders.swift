//  StateFolders.swift
//  JARVISKit
//
//  JARVIS's folders, as `backend/core/state_dirs.py` decided them.
//
//  Where JARVIS keeps its state is decided in one place, the Python resolver:
//  folders a user named, else the legacy single folder this Mac already uses,
//  else the platform's standard folders, pinned in a layout record. Native
//  code must not decide it again -- a second copy of that rule drifts, and the
//  HUD or the audio daemon then looks in a folder the supervisor never wrote.
//  So a native program only READS the decision, from (in order):
//
//  1. its environment: `JARVIS_<ROLE>_DIR`, the variable the resolver itself
//     reads (`state_dirs.ROLE_ENV`), set by whoever launched it;
//  2. the record a running JARVIS publishes for programs that were not told
//     (`state_dirs.publish`): `folders.json` beside the layout record, in
//     `~/Library/Application Support/JARVIS/config/` (the OS's convention,
//     `host_platform.os_dirs`), or the folder of `JARVIS_LAYOUT_FILE`;
//  3. neither: the resolver's own last resort for a folder it cannot use, a
//     per-user temporary folder for this process (`<TMPDIR>/jarvis-<uid>/<role>`),
//     reported as `.temporary` so the caller can say so.
//
//  `tests/core/test_state_folders_contract.py` holds the names and locations
//  here to the Python side.

import Foundation

public enum StateFolders {
    /// One kind of folder (`state_dirs.ROLES`).
    public enum Role: String, CaseIterable, Sendable {
        case config, data, cache, models, log, runtime

        /// The variable that names this folder (`state_dirs.ROLE_ENV`).
        public var environmentKey: String { "JARVIS_\(rawValue.uppercased())_DIR" }
    }

    /// Where an answer came from.
    public enum Source: Equatable, Sendable {
        case environment
        case published(String)      // the record's path
        case temporary
    }

    public struct Folder: Equatable, Sendable {
        public let url: URL
        public let source: Source
    }

    public static let layoutFileKey = "JARVIS_LAYOUT_FILE"
    public static let publishedName = "folders.json"
    public static let publishedSchema = 1
    /// `host_platform.os_dirs("darwin").config`, relative to the home folder.
    static let osConfigComponents = ["Library", "Application Support", "JARVIS", "config"]

    static func home(_ env: [String: String]) -> URL {
        URL(fileURLWithPath: env["HOME"].flatMap { $0.isEmpty ? nil : $0 } ?? NSHomeDirectory(), isDirectory: true)
    }

    static func expanded(_ raw: String, _ env: [String: String]) -> String {
        guard raw == "~" || raw.hasPrefix("~/") else { return raw }
        return home(env).path + raw.dropFirst()
    }

    /// Where a running JARVIS publishes its folders (`state_dirs.published_path`).
    public static func publishedRecord(environment env: [String: String] = ProcessInfo.processInfo.environment) -> URL {
        if let raw = env[layoutFileKey]?.trimmingCharacters(in: .whitespaces), !raw.isEmpty {
            return URL(fileURLWithPath: expanded(raw, env)).deletingLastPathComponent()
                .appendingPathComponent(publishedName)
        }
        return osConfigComponents.reduce(home(env)) { $0.appendingPathComponent($1, isDirectory: true) }
            .appendingPathComponent(publishedName)
    }

    /// The published folders, when a well-formed record of this schema is there.
    public static func published(environment env: [String: String] = ProcessInfo.processInfo.environment) -> [Role: URL]? {
        let record = publishedRecord(environment: env)
        guard let data = try? Data(contentsOf: record),
              let body = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              (body["schema"] as? NSNumber)?.intValue == publishedSchema,
              let folders = body["folders"] as? [String: Any] else { return nil }
        var out: [Role: URL] = [:]
        for role in Role.allCases {
            if let path = folders[role.rawValue] as? String, path.hasPrefix("/") {
                out[role] = URL(fileURLWithPath: path, isDirectory: true)
            }
        }
        return out.isEmpty ? nil : out
    }

    /// `role`'s folder: told, else published, else temporary for this process.
    public static func folder(_ role: Role,
                              environment env: [String: String] = ProcessInfo.processInfo.environment) -> Folder {
        if let raw = env[role.environmentKey]?.trimmingCharacters(in: .whitespaces), !raw.isEmpty {
            let path = expanded(raw, env)
            if path.hasPrefix("/") { return Folder(url: URL(fileURLWithPath: path, isDirectory: true), source: .environment) }
        }
        if let url = published(environment: env)?[role] {
            return Folder(url: url, source: .published(publishedRecord(environment: env).path))
        }
        let temp = URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
            .appendingPathComponent("jarvis-\(getuid())", isDirectory: true)
            .appendingPathComponent(role.rawValue, isDirectory: true)
        return Folder(url: temp, source: .temporary)
    }
}

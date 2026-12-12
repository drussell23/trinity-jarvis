//  ModelStore.swift
//  JARVISAudio
//
//  Where the model weights are, and proof they are the ones that were pinned.
//
//  The daemon NEVER downloads. FluidAudio's managers fetch from Hugging Face on
//  first use if they are asked to; this file is why they are never asked —
//  every model is loaded from an explicit local directory. Weights arrive only
//  when the operator runs
//
//      python3 scripts/voice/setup_audio_models.py
//
//  which fetches the revisions pinned in `scripts/voice/audio_models.json`,
//  verifies each file's hash (sha256 for LFS objects, the git blob sha1 for the
//  small ones — the hashes Hugging Face itself publishes), and writes
//  `audiod_models.lock.json` into the models directory. At boot the daemon
//  checks the lock against the files on disk (presence and size — hashing
//  ~230 MB on every boot would cost seconds for a check the setup already
//  made) and refuses to start, naming the command, when anything is missing.

import Foundation

public struct ModelLock: Codable, Sendable {
    public struct File: Codable, Sendable {
        public var dest: String
        public var size: Int
        public var sha256: String?
        public var gitBlobSha1: String?
        enum CodingKeys: String, CodingKey { case dest, size, sha256, gitBlobSha1 = "git_blob_sha1" }
    }

    public struct Model: Codable, Sendable {
        public var name: String
        public var role: String
        public var repo: String
        public var revision: String
        public var destDir: String
        /// What the daemon opens, relative to `destDir` — from the manifest,
        /// the same source the setup script writes the files from.
        public var loads: [String]
        public var contract: [String: JSONScalar]
        public var files: [File]
        enum CodingKeys: String, CodingKey {
            case name, role, repo, revision, loads, contract, files
            case destDir = "dest_dir"
        }

        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            name = try c.decode(String.self, forKey: .name)
            role = try c.decode(String.self, forKey: .role)
            repo = try c.decode(String.self, forKey: .repo)
            revision = try c.decode(String.self, forKey: .revision)
            destDir = try c.decode(String.self, forKey: .destDir)
            // A lock written by a setup older than the layout field has none:
            // decoded as empty, and reported as a layout mismatch, not as an
            // unreadable file.
            loads = try c.decodeIfPresent([String].self, forKey: .loads) ?? []
            contract = try c.decodeIfPresent([String: JSONScalar].self, forKey: .contract) ?? [:]
            files = try c.decode([File].self, forKey: .files)
        }
    }

    public var schema: String
    public var verifiedAt: String?
    public var models: [Model]
    enum CodingKeys: String, CodingKey { case schema, models, verifiedAt = "verified_at" }
}

/// A JSON scalar, for model contracts (numbers and strings only).
public enum JSONScalar: Codable, Sendable, Equatable {
    case number(Double)
    case string(String)

    public init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let d = try? c.decode(Double.self) { self = .number(d); return }
        self = .string(try c.decode(String.self))
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .number(let d): try c.encode(d)
        case .string(let s): try c.encode(s)
        }
    }

    public var double: Double? { if case .number(let d) = self { return d }; return nil }
    public var string: String? { if case .string(let s) = self { return s }; return nil }
}

public enum ModelStoreError: Error, CustomStringConvertible, Equatable {
    case noLock(URL)
    case unreadableLock(String)
    case missingModel(String)
    case missingFile(String)
    case wrongSize(String, expected: Int, found: Int)
    case badContract(String)
    /// The manifest says to open `load`, but no installed file is it or lies
    /// under it: the setup and the loader disagree about the layout.
    case layoutMismatch(model: String, load: String, installed: [String])

    static let setup = "python3 scripts/voice/setup_audio_models.py"

    public var description: String {
        switch self {
        case .noLock(let dir):
            return "No verified models in \(dir.path). Run `\(Self.setup)` (it fetches the pinned weights, verifies their checksums, and writes audiod_models.lock.json there). The daemon never downloads weights itself."
        case .unreadableLock(let why):
            return "audiod_models.lock.json is unreadable (\(why)). Re-run `\(Self.setup)`."
        case .missingModel(let name):
            return "Model \(name) is not installed. Run `\(Self.setup)`."
        case .missingFile(let p):
            return "Model file \(p) is missing. Re-run `\(Self.setup)`."
        case .wrongSize(let p, let e, let f):
            return "Model file \(p) is \(f) bytes, expected \(e): a partial or replaced download. Re-run `\(Self.setup)`."
        case .badContract(let why):
            return "Model contract mismatch: \(why). Re-run `\(Self.setup)`."
        case .layoutMismatch(let m, let load, let installed):
            return "Model \(m): the daemon opens \(load) but the installed files are laid out as \(installed.prefix(3).joined(separator: ", "))…. Re-run `\(Self.setup)` (it moves a previous install into the manifest's layout without downloading again)."
        }
    }
}

public struct ModelStore: Sendable {
    public let directory: URL
    public let lock: ModelLock

    public static let lockName = "audiod_models.lock.json"

    /// Load and verify the lock. Fails fast; never fetches.
    public static func open(_ directory: URL) throws -> ModelStore {
        let url = directory.appendingPathComponent(lockName)
        guard FileManager.default.fileExists(atPath: url.path) else { throw ModelStoreError.noLock(directory) }
        let lock: ModelLock
        do {
            lock = try JSONDecoder().decode(ModelLock.self, from: Data(contentsOf: url))
        } catch {
            throw ModelStoreError.unreadableLock(String(describing: error))
        }
        guard lock.schema.hasPrefix("audiod_models.lock.") else {
            throw ModelStoreError.unreadableLock("schema \(lock.schema)")
        }
        return ModelStore(directory: directory, lock: lock)
    }

    /// The model playing `role`, every file present at its pinned size, and
    /// every `loads` entry backed by them (the layout check).
    public func verified(role: String, where match: (ModelLock.Model) -> Bool = { _ in true }) throws -> (ModelLock.Model, URL) {
        guard let m = lock.models.first(where: { $0.role == role && match($0) }) else {
            throw ModelStoreError.missingModel(role)
        }
        try Self.checkLayout(m)
        let root = directory.appendingPathComponent(m.destDir, isDirectory: true)
        for f in m.files {
            let p = root.appendingPathComponent(f.dest)
            guard let attrs = try? FileManager.default.attributesOfItem(atPath: p.path) else {
                throw ModelStoreError.missingFile(p.path)
            }
            let size = (attrs[.size] as? NSNumber)?.intValue ?? -1
            guard size == f.size else { throw ModelStoreError.wrongSize(p.path, expected: f.size, found: size) }
        }
        for load in m.loads where !FileManager.default.fileExists(atPath: root.appendingPathComponent(load).path) {
            throw ModelStoreError.layoutMismatch(model: m.name, load: root.appendingPathComponent(load).path,
                                                 installed: m.files.map(\.dest))
        }
        return (m, root)
    }

    /// Every path the daemon opens must be a file the setup writes, or the
    /// directory that holds some. Pure: the same rule the setup script's
    /// tests check against the manifest.
    public static func checkLayout(_ m: ModelLock.Model) throws {
        guard !m.loads.isEmpty else {
            throw ModelStoreError.layoutMismatch(model: m.name, load: "(nothing: the lock predates the manifest's layout)",
                                                 installed: m.files.map(\.dest))
        }
        let dests = m.files.map(\.dest)
        for load in m.loads where !dests.contains(where: { $0 == load || $0.hasPrefix(load + "/") }) {
            throw ModelStoreError.layoutMismatch(model: m.name, load: load, installed: dests)
        }
    }

    /// The URL of the `index`-th thing the model opens.
    public func loadURL(_ m: ModelLock.Model, root: URL, index: Int = 0) -> URL {
        root.appendingPathComponent(m.loads[min(index, m.loads.count - 1)])
    }
}

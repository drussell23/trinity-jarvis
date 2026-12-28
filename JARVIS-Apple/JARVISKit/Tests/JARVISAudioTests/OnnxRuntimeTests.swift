//  OnnxRuntimeTests.swift
//
//  Smart Turn runs on ONNX Runtime, declared in Package.swift as a binary
//  pinned by checksum, with its Objective-C API vendored beside it
//  (Vendor/OnnxRuntimeBindings). These are the runtime's own checks: the
//  binary linked is the release the manifest declares, and a session built
//  the way `SmartTurnONNX` builds one really computes.
//
//  `single_add.basic.ort` is upstream's own test model for these bindings
//  (MIT, the same commit as the vendored sources): C = A + B over floats.

import Foundation
import Testing
import OnnxRuntimeBindings

extension OneAtATime {
@Suite struct OnnxRuntimeTests {
    /// The release `Package.swift` declares, read from its binary target's URL.
    static func declaredVersion() throws -> String {
        let manifest = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Package.swift")
        let text = try String(contentsOf: manifest, encoding: .utf8)
        let pattern = try NSRegularExpression(pattern: #"pod-archive-onnxruntime-c-([0-9][0-9.]*[0-9])\.zip"#)
        let range = NSRange(text.startIndex..., in: text)
        let matches = pattern.matches(in: text, range: range)
        try #require(matches.count == 1, "one ONNX Runtime archive declared")
        return String(text[Range(matches[0].range(at: 1), in: text)!])
    }

    static func model() throws -> String {
        try #require(Bundle.module.url(forResource: "single_add.basic", withExtension: "ort")).path
    }

    @Test func theLinkedRuntimeIsTheReleaseTheManifestDeclares() throws {
        #expect(ORTVersion() == (try Self.declaredVersion()))
    }

    @Test(arguments: [false, true])
    func aSessionBuiltLikeSmartTurnsComputes(coreML: Bool) throws {
        let env = try ORTEnv(loggingLevel: .warning)
        let opts = try ORTSessionOptions()
        try opts.setGraphOptimizationLevel(.all)
        try opts.setIntraOpNumThreads(1)
        if coreML {
            #expect(ORTIsCoreMLExecutionProviderAvailable())
            try opts.appendCoreMLExecutionProvider(with: ORTCoreMLExecutionProviderOptions())
        }
        let session = try ORTSession(env: env, modelPath: try Self.model(), sessionOptions: opts)
        #expect(try session.inputNames().sorted() == ["A", "B"])

        func tensor(_ values: [Float]) throws -> ORTValue {
            var v = values
            let data = NSMutableData(bytes: &v, length: v.count * MemoryLayout<Float>.size)
            return try ORTValue(tensorData: data, elementType: .float, shape: [NSNumber(value: v.count)])
        }
        let outNames = try session.outputNames()
        let out = try session.run(withInputs: ["A": try tensor([1.5]), "B": try tensor([2.25])],
                                  outputNames: Set(outNames), runOptions: nil)
        let name = try #require(outNames.first)
        let c = try #require(out[name])
        let sum = (try c.tensorData() as Data).withUnsafeBytes { $0.load(as: Float.self) }
        #expect(sum == 3.75)
    }
}
}

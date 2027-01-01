// swift-tools-version: 6.0
import PackageDescription
import class Foundation.ProcessInfo

// The Command Line Tools ship their own Testing.framework. Pointing the test
// target at it (`-F .../CommandLineTools/...`) is what lets `swift test` run on
// a machine that has ONLY the Command Line Tools — and it is what breaks it on
// a machine whose active developer directory is Xcode: the Xcode toolchain's
// `@Test` macro expands against the CLT framework's older ABI
// ("module 'Testing' has no member named '__SourceBounds'"). One flag cannot
// be right for both, so it is the operator's declaration, not a guess:
// `JARVISKIT_TEST_WITH_CLT_FRAMEWORKS=1` restores it for a CLT-only machine.
let cltTesting = ProcessInfo.processInfo.environment["JARVISKIT_TEST_WITH_CLT_FRAMEWORKS"] == "1"
let cltFrameworks = "/Library/Developer/CommandLineTools/Library/Developer/Frameworks"

let package = Package(
    name: "JARVISKit",
    platforms: [
        .iOS(.v17),
        .watchOS(.v10),
        .macOS(.v14),
    ],
    products: [
        .library(name: "JARVISKit", targets: ["JARVISKit"]),
        // The Mac-side audio engine (capture, echo cancellation, Daniel,
        // VAD / end-of-turn / STT). macOS only; the phone and watch apps link
        // `JARVISKit` alone and never resolve a model runtime into their build.
        .library(name: "JARVISAudio", targets: ["JARVISAudio"]),
        .executable(name: "jarvis-audiod", targets: ["jarvis-audiod"]),
        // The Mac-side sight engine: it owns the screen stream. No model
        // runtime and no audio is linked into it.
        .library(name: "JARVISSight", targets: ["JARVISSight"]),
        .executable(name: "jarvis-sightd", targets: ["jarvis-sightd"]),
    ],
    dependencies: [
        // Pinned EXACTLY. A model runtime that moves under a daemon is a
        // latency and accuracy change nobody reviewed.
        //   FluidAudio 0.18.3 = c8b41f98eae668794dd0083bbe028fe7e6585051
        //     (Silero VAD + Parakeet EOU streaming on Core ML / ANE)
        //   onnxruntime 1.19.2 -- not a package: its Swift package's
        //     repository is gone, so the binary and its Objective-C API are
        //     declared below (Vendor/OnnxRuntimeBindings/VENDORED.md).
        //     (Smart Turn v3.2, whose only official release is ONNX)
        .package(url: "https://github.com/FluidInference/FluidAudio.git", exact: "0.18.3"),
    ],
    targets: [
        .target(name: "JARVISKit"),
        // What every JARVIS daemon needs and none owns: the authenticated
        // channel, the parent tether, the host clock.
        .target(name: "JARVISLink", dependencies: ["JARVISKit"]),
        // The capture engine: ScreenCaptureKit into the shared-memory ring. Its
        // only copy; the Python extension compiles these files too
        // (backend/native_extensions/CMakeLists.txt). It releases by hand.
        .target(
            name: "CSightCapture",
            exclude: ["xxhash/LICENSE", "xxhash/VENDORED.md"],
            cxxSettings: [.unsafeFlags(["-fno-objc-arc"], .when(platforms: [.macOS]))],
            linkerSettings: ["AppKit", "CoreMedia", "CoreVideo", "ImageIO", "Metal", "ScreenCaptureKit",
                             "UniformTypeIdentifiers"].map { .linkedFramework($0, .when(platforms: [.macOS])) }
        ),
        .target(name: "JARVISSight", dependencies: [
            "JARVISLink",
            .target(name: "CSightCapture", condition: .when(platforms: [.macOS])),
        ]),
        // C11 atomics for the render thread. Swift's `Synchronization.Atomic`
        // needs macOS 15 and this package deploys to 14.
        .target(name: "JARVISAudioRT", path: "Sources/JARVISAudioRT"),
        // ONNX Runtime 1.19.2, pinned by checksum: SwiftPM refuses any other
        // bytes and keeps the verified archive in its artifact cache, so
        // every clone and worktree builds from the same runtime. Fetched from
        // an unmodified mirror: Microsoft's host (download.onnxruntime.ai)
        // presents a certificate for another name, so no fresh machine could
        // fetch it (VENDORED.md). The checksum is Microsoft's own.
        .binaryTarget(
            name: "onnxruntime",
            url: "https://github.com/drussell23/trinity-jarvis/releases/download/mirror-onnxruntime-c-1.19.2/pod-archive-onnxruntime-c-1.19.2.zip",
            checksum: "28787ee2f966a2c47eb293322c733c5dc4b5e3327cec321c1fe31a7c698edf68"
        ),
        // Its Objective-C API, vendored at the commit 1.19.2 was released
        // from (VENDORED.md); the training API is left out, as upstream did.
        .target(
            name: "OnnxRuntimeBindings",
            dependencies: ["onnxruntime"],
            path: "Vendor/OnnxRuntimeBindings",
            exclude: ["LICENSE", "VENDORED.md"],
            cxxSettings: [.define("SPM_BUILD")]
        ),
        .target(
            name: "JARVISAudio",
            dependencies: [
                "JARVISKit",
                "JARVISLink",
                "JARVISAudioRT",
                .product(name: "FluidAudio", package: "FluidAudio",
                         condition: .when(platforms: [.macOS])),
                .target(name: "OnnxRuntimeBindings",
                        condition: .when(platforms: [.macOS])),
            ]
        ),
        .executableTarget(
            name: "jarvis-audiod",
            dependencies: ["JARVISAudio", "JARVISKit"],
            exclude: ["Info.plist"],
            linkerSettings: [
                // A command-line tool has no bundle, so its microphone usage
                // string must be embedded in the binary, or TCC refuses the
                // request without ever asking the operator.
                .unsafeFlags([
                    "-Xlinker", "-sectcreate", "-Xlinker", "__TEXT",
                    "-Xlinker", "__info_plist",
                    "-Xlinker", "Sources/jarvis-audiod/Info.plist",
                ]),
            ]
        ),
        .executableTarget(
            name: "jarvis-sightd",
            dependencies: ["JARVISSight", "JARVISLink"],
            exclude: ["Info.plist"],
            linkerSettings: [
                // Its name for macOS's permissions, as jarvis-audiod's above.
                .unsafeFlags([
                    "-Xlinker", "-sectcreate", "-Xlinker", "__TEXT",
                    "-Xlinker", "__info_plist",
                    "-Xlinker", "Sources/jarvis-sightd/Info.plist",
                ]),
            ]
        ),
        .testTarget(
            name: "JARVISKitTests",
            dependencies: ["JARVISKit"],
            swiftSettings: cltTesting ? [.unsafeFlags(["-F", cltFrameworks])] : [],
            linkerSettings: cltTesting ? [
                .unsafeFlags([
                    "-F", cltFrameworks,
                    "-Xlinker", "-rpath", "-Xlinker", cltFrameworks,
                ]),
            ] : []
        ),
        .testTarget(name: "JARVISSightTests", dependencies: ["JARVISSight", "JARVISLink"]),
        .testTarget(
            name: "JARVISAudioTests",
            dependencies: ["JARVISAudio"],
            resources: [.copy("Resources/single_add.basic.ort")]
        ),
    ],
    // The ONNX Runtime C++ API the bindings compile against needs C++17.
    cxxLanguageStandard: .cxx17
)

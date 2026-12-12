# OnnxRuntimeBindings (vendored)

The Objective-C API over ONNX Runtime's C/C++ API, which `JARVISAudio`
(`Models.swift`, Smart Turn) imports as `OnnxRuntimeBindings`.

## Why it is here

It came from `https://github.com/microsoft/onnxruntime-swift-package-manager`,
pinned at 1.19.2. That repository now answers "Repository not found", so a
fresh clone or worktree could not resolve the package and the audio daemon
did not build. The wrapper is small source; the runtime itself is a binary
that is still published, so the package keeps only the binary remote.

## Provenance

- Source: `onnxruntime-swift-package-manager` at tag 1.19.2, commit
  `bbc428e168a0374eb7d0503cdb7c73fdc1d99751` (`objectivec/` and `LICENSE`),
  taken with `git archive` from a checkout that `git fsck` verified and whose
  working tree was clean at that commit.
- Byte for byte as published, laid flat as upstream did. Left out: the
  training API (`ort_checkpoint*`, `ort_training_session*`,
  `onnxruntime_training.h`), its tests, `ReadMe.md` and `format_objc.sh` --
  the same files upstream's own `Package.swift` excluded from this target.
- License: MIT, Microsoft Corporation (`LICENSE`).

## The runtime it binds

`Package.swift` declares `onnxruntime` as a `.binaryTarget` on an unmodified
mirror of Microsoft's archive,
`https://github.com/drussell23/trinity-jarvis/releases/download/mirror-onnxruntime-c-1.19.2/pod-archive-onnxruntime-c-1.19.2.zip`,
with the SHA-256 upstream pinned
(`28787ee2f966a2c47eb293322c733c5dc4b5e3327cec321c1fe31a7c698edf68`).
SwiftPM refuses an archive whose checksum differs, and keeps the verified one
in its artifact cache (`~/Library/Caches/org.swift.swiftpm/artifacts`), so
every later clone and worktree builds from the same bytes without the
network.

Why a mirror: Microsoft publishes the archive only at
`https://download.onnxruntime.ai/pod-archive-onnxruntime-c-1.19.2.zip` (its own
Swift package and the CocoaPods spec name no other place), and that host
presents a certificate issued for `*.azureedge.net`, which TLS rightly refuses;
the CDN's own names serve nothing. A machine whose artifact cache did not
already hold the archive could not build the audio daemon. The mirror holds the
byte-identical archive (checked against the pinned SHA-256 before publishing;
`LICENSE` is inside it), and the checksum, not the host, is what is trusted.
When Microsoft's host is served with a matching certificate again, point the URL
back to it; the checksum stays.

To move to another ONNX Runtime release, replace these files with that
release's `objectivec/` and update the URL and checksum together
(`swift package compute-checksum <zip>`).

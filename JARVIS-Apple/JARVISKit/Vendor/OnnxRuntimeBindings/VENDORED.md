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

`Package.swift` declares `onnxruntime` as a `.binaryTarget` on
`https://download.onnxruntime.ai/pod-archive-onnxruntime-c-1.19.2.zip` with
the SHA-256 upstream pinned
(`28787ee2f966a2c47eb293322c733c5dc4b5e3327cec321c1fe31a7c698edf68`).
SwiftPM refuses an archive whose checksum differs, and keeps the verified one
in its artifact cache (`~/Library/Caches/org.swift.swiftpm/artifacts`), so
every later clone and worktree builds from the same bytes without the
network.

To move to another ONNX Runtime release, replace these files with that
release's `objectivec/` and update the URL and checksum together
(`swift package compute-checksum <zip>`).

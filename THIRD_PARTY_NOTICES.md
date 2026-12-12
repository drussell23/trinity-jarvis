# Third-party notices

JARVIS is proprietary: all rights reserved (`README.md`). It depends on other
open-source software, each under its own licence. This file records the
dependencies whose licences carry conditions beyond notice and attribution,
and the rule that keeps any licence JARVIS takes its own: no GPL or AGPL code
inside anything JARVIS ships.

`tests/core/test_license_boundary.py` holds this file to the code: every
copyleft distribution installed beside JARVIS must be listed here, and every
strong-copyleft row must match where the code declares and imports it
(`backend/core/license_boundary.py`).

## The rule

- **Strong copyleft (GPL, AGPL)** is optional and never shipped. Such a
  package is declared only in an optional dependency shard, never in one
  installed unconditionally. JARVIS imports it only where it can do without
  it (inside a function, or guarded against `ImportError`). A distributed
  build of JARVIS must leave it out
  (`license_boundary.excluded_from_distribution`).
- **Weak copyleft (LGPL, MPL)** may be used as an unmodified library. Its
  licence and notices travel with any build that includes it, and a
  modified copy is published under its own licence.
- Everything else JARVIS uses is under a permissive licence (MIT, BSD,
  Apache-2.0, ISC, PSF and the like), whose notices are carried in each
  package's own distribution metadata.

Model weights that setup downloads (speech recognition, voice, vision) are
not part of this repository; each comes under its own licence from its
publisher.

## Strong copyleft

Optional only; never in a distributed build. Licences as each distribution's own metadata states them.

| Distribution | Licence | Modules | Declared in | Imported by |
|---|---|---|---|---|
| `ultralytics` | AGPL-3.0 | `ultralytics` | `backend/requirements-optional.txt`, `deploy/requirements/requirements-vision.txt` | `backend/core/parallel_initializer.py`, `backend/vision/yolo_vision_detector.py` |
| `ultralytics-thop` | AGPL-3.0 | `thop` | — (required by ultralytics) | — |
| `ultralytics-platform` | AGPL-3.0-only | `ultralytics_platform` | — (required by ultralytics) | — |
| `piper-tts` | GPL-3.0-or-later | `piper` | `deploy/requirements/requirements-voice.txt` | `backend/voice/engines/piper_tts_engine.py` |

## Weak copyleft

Used unmodified, as libraries. Licences as each distribution's own metadata states them.

| Distribution | Licence | Modules | Declared in | Imported by |
|---|---|---|---|---|
| `certifi` | MPL-2.0 | `certifi` | — | — |
| `edge-tts` | GNU Lesser General Public License v3 (LGPLv3) | `edge_tts`, `edge_playback` | — | — |
| `hypothesis` | MPL-2.0 | `hypothesis` | — | — |
| `psycopg2-binary` | LGPL with exceptions | `psycopg2` | — | — |
| `pygame` | LGPL | `pygame` | — | — |
| `pymavlink` | LGPLv3 | `pymavlink` | — | — |
| `pytest-metadata` | MPL-2.0 | `pytest_metadata` | — | — |
| `pyttsx3` | MPL-2.0 | `pyttsx3` | — | — |
| `soxr` | LGPL-2.1-or-later | `soxr` | — | — |
| `tqdm` | MPL-2.0 AND MIT | `tqdm` | — | — |
| `zeroconf` | LGPL-2.1-or-later | `zeroconf` | — | — |

## Native and vendored code

| Component | Licence | Where |
|---|---|---|
| ONNX Runtime Objective-C bindings | MIT | `JARVIS-Apple/JARVISKit/Vendor/OnnxRuntimeBindings/LICENSE` |
| ONNX Runtime C library 1.19.2 | MIT | downloaded by `JARVIS-Apple/JARVISKit/Package.swift` |
| FluidAudio 0.18.3 | Apache-2.0 | Swift package, `JARVIS-Apple/JARVISKit/Package.swift` |

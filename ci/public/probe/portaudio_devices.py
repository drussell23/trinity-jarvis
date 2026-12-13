"""What PortAudio (through sounddevice) sees on this machine: one JSON object.

Run in a fresh process each time: PortAudio reads the device list once, when
it initialises, so a device added later is only seen by a new process.
"""
from __future__ import annotations

import json
import sys


def main() -> int:
    try:
        import sounddevice as sd
    except Exception as exc:  # noqa: BLE001 -- the failure is the answer
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 0
    devices = [{"name": d.get("name"), "inputs": d.get("max_input_channels"),
                "outputs": d.get("max_output_channels")} for d in sd.query_devices()]
    default = list(getattr(sd.default, "device", []) or [])
    print(json.dumps({"ok": True, "portaudio": sd.get_portaudio_version()[1], "devices": devices,
                      "default": default}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

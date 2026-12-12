"""Invariant: synthesized macOS system-voice audio is never written to a file.

The macOS SLA (§2F) permits system voices only while running the Apple
software, for personal use, and forbids recording them. Daniel is rendered
in memory (``DanielVoice.swift``); the voiceprint calibration's impostor
voices are rendered in memory by ``jarvis-audiod render-voices`` and only
their embeddings are kept (``voiceprint_calibration``).

Python: a ``say`` argv (list/tuple literal starting with ``say``) carrying an
output flag (``-o`` / ``--output-file`` / ``--file-format`` /
``--data-format``), or a shell string passed to a call that runs ``say`` with
one. Swift: a JARVIS-Apple source that synthesizes (``AVSpeechSynthesizer``)
and also opens a file for writing.

LEGACY lists the sites that predate this pin, outside the voiceprint work:
each still renders a system voice to a temporary file and is a licence
violation to remove. The list may only shrink -- a new site fails, and a
listed site that is fixed must be removed from it (the test says so).
"""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from typing import List, Set, Tuple

REPO = Path(__file__).resolve().parents[2]
OUTPUT_FLAGS = ("-o", "--output-file", "--file-format", "--data-format")
SHELL = re.compile(r"(^|[\s;&|])say\s[^\n]*(\s-o\b|--output-file|--file-format|--data-format)")

#: (file, enclosing function) -- pre-existing violations owned elsewhere.
LEGACY: Set[Tuple[str, str]] = {
    ('backend/agi_os/realtime_voice_communicator.py', '_speak_message'),
    ('backend/agi_os/realtime_voice_communicator.py', 'speak_immediate'),
    ('backend/api/async_tts_handler.py', '_generate_audio_file'),
    ('backend/api/cai_voice_feedback_manager.py', '_speak_async'),
    ('backend/api/cai_voice_feedback_manager.py', 'speak_cai_message'),
    ('backend/api/jarvis_voice_api.py', 'speak'),
    ('backend/audio/streaming_synthesis.py', 'piped_say'),
    ('backend/core/supervisor/unified_voice_orchestrator.py', '_do_say'),
    ('backend/core/supervisor/unified_voice_orchestrator.py', '_execute_say'),
    ('backend/core/supervisor/unified_voice_orchestrator.py', '_execute_say_via_afplay'),
    ('backend/core/supervisor/unified_voice_orchestrator.py', 'safe_say'),
    ('backend/core/trinity_voice_coordinator.py', '_render_file'),
    ('backend/core/trinity_voice_coordinator.py', '_speak_via_audiobus'),
    ('backend/display/display_voice_handler.py', '_speak_with_say'),
    ('backend/quick_audio_test.py', '<module>'),
    ('backend/voice/agent_persona.py', 'measure_synthesis_ms'),
    ('backend/voice/barge_in_detector.py', 'safe_say_with_barge_in'),
    ('backend/voice/engines/unified_tts_engine.py', 'synthesize'),
    ('backend/voice/macos_voice.py', '_speak_text'),
    ('backend/voice/macos_voice.py', 'save_to_file'),
    ('backend/voice/voice_unlock_integration.py', '_speak_jarvis'),
    ('benchmarks/voiceai_persistent_ws_benchmark.py', 'bench_daniel'),
    ('benchmarks/voiceai_tts_benchmark.py', 'bench_macos_daniel'),
    ('brainstem/tts.py', 'speak'),
    ('demo_trinity_governed_loop.py', 'jarvis_say'),
    ('scripts/stt_golden_master.py', 'synthesize'),
    ('unified_supervisor.py', '_speak_internal'),
}

#: The voiceprint / voice-identity code, which must hold no site at all.
STRICT = ("backend/voice_unlock/", "backend/voice/voiceprint_enrollment.py",
          "backend/hud/voice_identity.py", "backend/core/voice_gate.py",
          "backend/audio/mac_voice_loop.py")


def _ls(pattern: str) -> List[str]:
    def run(*extra: str) -> List[str]:
        return subprocess.run(["git", "-C", str(REPO), "ls-files", *extra, pattern],
                              capture_output=True, text=True, check=True).stdout.split()
    return sorted(f for f in set(run()) | set(run("--others", "--exclude-standard"))
                  if (REPO / f).exists())


def _is_say(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and \
        (node.value == "say" or node.value.endswith("/say"))


def _flag(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and \
        any(node.value == o or node.value.startswith(o + "=") for o in OUTPUT_FLAGS)


def python_sites(sources=None) -> List[Tuple[str, str, int]]:
    """Every function (or module body) that runs ``say`` with an output flag:
    in one argv literal, in an argv built up piecewise in the same function
    (``cmd = ['say']`` ... ``cmd += ['-o', path]``), or in a shell string."""
    out = []
    items = sources if sources is not None else (
        (f, (REPO / f).read_text(encoding="utf-8", errors="replace")) for f in _ls("*.py")
        if not f.startswith("tests/") and "/tests/" not in f)
    for rel, text in items:
        if "say" not in text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        scopes = [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for scope in scopes:
            own = [n for n in ast.walk(scope)]
            if scope is not tree:
                pass
            else:                                   # module level: exclude function bodies
                inner = {id(x) for f in scopes[1:] for x in ast.walk(f)}
                own = [n for n in own if id(n) not in inner]
            name = getattr(scope, "name", "<module>")
            starts = [n for n in own if isinstance(n, (ast.List, ast.Tuple)) and n.elts and _is_say(n.elts[0])]
            starts += [n for n in own if isinstance(n, ast.Call) and n.args and _is_say(n.args[0])]
            if starts and any(_flag(n) for n in own):
                out.append((rel, name, starts[0].lineno))
                continue
            for n in own:
                if isinstance(n, ast.Call):
                    for a in n.args:
                        text_arg = a.value if isinstance(a, ast.Constant) and isinstance(a.value, str) else (
                            "".join(v.value for v in a.values if isinstance(v, ast.Constant))
                            if isinstance(a, ast.JoinedStr) else "")
                        if text_arg and SHELL.search(text_arg) and not _is_log(n):
                            out.append((rel, name, n.lineno))
    return sorted(set(out))


def _is_log(call: ast.Call) -> bool:
    """A log or print line that mentions a command is not the command."""
    f = call.func
    name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
    return name in ("debug", "info", "warning", "error", "exception", "critical", "print", "log")


_SWIFT_FILE_WRITE = re.compile(r"\.write\s*\(\s*to\s*:|createFile\s*\(\s*atPath|FileHandle\s*\(\s*forWriting")
_SWIFT_AUDIO = re.compile(r"pcm|buffer|audio|sample", re.I)


def swift_sites() -> List[str]:
    out = []
    for rel in _ls("*.swift"):
        if not rel.startswith("JARVIS-Apple/") or "/Tests/" in rel:
            continue
        text = (REPO / rel).read_text(encoding="utf-8", errors="replace")
        if "AVSpeechSynthes" not in text:
            continue
        if re.search(r"AVAudioFile\s*\(\s*forWriting", text) or any(
                _SWIFT_FILE_WRITE.search(line) and _SWIFT_AUDIO.search(line) for line in text.splitlines()):
            out.append(rel)
    return out


def test_no_new_code_writes_system_voice_audio_to_a_file():
    found = python_sites()
    new = sorted({(r, f) for r, f, _l in found} - LEGACY)
    assert not new, ("system-voice audio written to a file (the macOS SLA forbids recording system "
                     "voices; render in memory like DanielVoice / jarvis-audiod render-voices):\n  "
                     + "\n  ".join(f"{r} in {f}()" for r, f in new))
    fixed = sorted(LEGACY - {(r, f) for r, f, _l in found})
    assert not fixed, f"no longer violating -- remove from LEGACY: {fixed}"


def test_the_voiceprint_code_has_none_at_all():
    assert not [s for s in python_sites() if s[0].startswith(STRICT)]


def test_no_swift_source_that_synthesizes_also_writes_a_file():
    assert swift_sites() == []


def test_the_scan_catches_every_form():
    src = ("import subprocess, os\n"
           "def a(p, t):\n    subprocess.run(['say', '-v', 'Alex', '-o', p, t])\n"
           "def b(p):\n    subprocess.run(('/usr/bin/say', '--data-format=LEF32@16000', 'hi'))\n"
           "def c(p):\n    os.system(f'say -v Daniel -o {p} hello')\n"
           "def d():\n    subprocess.run(['say', 'hello'])\n"
           "def e(p):\n    cmd = ['say']\n    cmd.extend(['-v', 'Daniel', '-o', p])\n    subprocess.run(cmd)\n"
           "def f():\n    log.info('used say -o tempfile')\n")
    sites = {f for _r, f, _l in python_sites([("x.py", src)])}
    assert sites == {"a", "b", "c", "e"}        # speaking aloud (d) or logging (f) is not recording


def test_the_calibration_path_renders_through_the_daemon_only():
    text = (REPO / "backend/voice_unlock/voiceprint_calibration.py").read_text()
    assert "render-voices" in text and "say" not in re.findall(r"\[\s*\"(\w+)\"", text)

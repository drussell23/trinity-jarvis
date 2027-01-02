"""The ASR context registry: phrases from the existing authorities, ranked,
bounded by the daemon, rebuilt on app events, sent only when they change."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.voice import asr_context as ac
from backend.voice.asr_context import AsrContextRegistry, InstalledApp, normalize_phrase


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class Sink:
    def __init__(self, ok: bool = True) -> None:
        self.sent: List[Tuple[List[str], str]] = []
        self.ok = ok

    async def __call__(self, phrases: List[str], digest: str) -> bool:
        self.sent.append((list(phrases), digest))
        return self.ok


class Inventory:
    def __init__(self, apps: List[InstalledApp], resolved: Optional[List[str]] = None) -> None:
        self.apps, self.resolved, self.calls = apps, resolved or [], 0

    async def __call__(self) -> Tuple[List[InstalledApp], List[str]]:
        self.calls += 1
        return list(self.apps), list(self.resolved)


def registry(sink: Sink, apps: Optional[List[InstalledApp]] = None, aliases: Optional[List[List[str]]] = None,
             resolved: Optional[List[str]] = None) -> Tuple[AsrContextRegistry, Inventory]:
    inv = Inventory(apps if apps is not None else [], resolved)
    reg = AsrContextRegistry(sink, inventory=inv, agents=lambda: ["JARVIS", "jarvis", "javis", "Karen", "hey jarvis"],
                             aliases=lambda: aliases if aliases is not None else [])
    return reg, inv


def status(max_phrases: int = 50, digest: Optional[str] = None) -> Dict[str, Any]:
    return {"asr_context": {"max_phrases": max_phrases, "digest": digest}}


async def settle(reg: AsrContextRegistry) -> None:
    await asyncio.sleep(0)
    await reg.wait_idle()


# -- normalisation -------------------------------------------------------------


@pytest.mark.parametrize("raw,want", [
    ("Safari", "safari"), ("Google Chrome.app", "google chrome"), ("zoom.us", "zoom us"),
    ("o+v", "o v"), ("  Visual   Studio Code ", "visual studio code"), ("ＪＡＲＶＩＳ", "jarvis"),
    ("1Password 7", "1password 7"), ("it's", "it's"), ("'''", ""), ("", ""), (None, ""), ("—", ""),
    ("snake_case", "snake case"),
])
def test_normalize_phrase(raw: Any, want: str) -> None:
    assert normalize_phrase(raw) == want


# -- sources ---------------------------------------------------------------------


def test_agent_phrases_come_from_the_agent_registry_and_wake_phrases() -> None:
    from backend.voice.agent_registry import all_agents
    got = [normalize_phrase(p) for p in ac.agent_phrases()]
    for spec in all_agents():
        assert normalize_phrase(spec.display_name) in got
        for w in spec.wake_words:
            assert normalize_phrase(w) in got
    assert "hey jarvis" in got                    # VoiceConfig.wake_words, containing a wake word


def test_alias_tables_are_read_from_their_owners_source() -> None:
    groups = [[normalize_phrase(x) for x in g] for g in ac.alias_groups()]
    flat = {x for g in groups for x in g}
    assert "chrome" in flat and "google chrome" in flat
    assert any("vscode" in g and "visual studio code" in g for g in groups)


def test_literal_from_source_reads_class_and_self_assignments(tmp_path: Path) -> None:
    f = tmp_path / "m.py"
    f.write_text("class A:\n    T = {'a': ['b']}\n    def __init__(self):\n        self.u = {'x': 'Y'}\n"
                 "class B:\n    T = {'no': 'pe'}\n")
    assert ac._literal_from_source(f, "A", "T") == {"a": ["b"]}
    assert ac._literal_from_source(f, "A", "u") == {"x": "Y"}
    assert ac._literal_from_source(f, "A", "missing") is None
    assert ac._literal_from_source(tmp_path / "absent.py", "A", "T") is None
    (tmp_path / "bad.py").write_text("class A(:\n")
    assert ac._literal_from_source(tmp_path / "bad.py", "A", "T") is None
    (tmp_path / "dyn.py").write_text("class A:\n    T = {'a': f()}\n")
    assert ac._literal_from_source(tmp_path / "dyn.py", "A", "T") is None
    assert ac._alias_groups_from({"chrome": ["google chrome"], "bad": 3}, "groups") == [["chrome", "google chrome"]]
    assert ac._alias_groups_from({"code": "Visual Studio Code", "x": 1}, "pairs") == [["code", "Visual Studio Code"]]
    assert ac._alias_groups_from(None, "pairs") == []


def test_inventory_degrades_to_nothing_when_the_authority_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    import backend.system.app_library as al

    def boom() -> Any:
        raise RuntimeError("no spotlight")
    monkeypatch.setattr(al, "get_app_library", boom)
    assert run(ac.app_library_inventory()) == ([], [])


def test_inventory_reads_the_app_library(monkeypatch: pytest.MonkeyPatch) -> None:
    import backend.system.app_library as al

    class E:
        def __init__(self, n: str, p: str, t: float = 0) -> None:
            self.app_name, self.path, self.created_at = n, p, t

    class Lib:
        refreshed = 0
        _app_catalog = {"safari": E("Safari", "/Applications/Safari.app")}
        _resolution_cache = {"a": E("Notes", "/x", 1), "b": E("Mail", "/y", 2)}

        async def refresh_async(self) -> None:
            Lib.refreshed += 1
    monkeypatch.setattr(al, "get_app_library", lambda: Lib())
    apps, resolved = run(ac.app_library_inventory())
    assert apps == [InstalledApp("Safari", "/Applications/Safari.app")] and resolved == ["Mail", "Notes"]
    assert Lib.refreshed == 1


# -- ranking ---------------------------------------------------------------------


def test_ranking_agents_running_by_recency_resolved_installed_and_aliases() -> None:
    apps = [InstalledApp("Safari", "/Applications/Safari.app"),
            InstalledApp("Google Chrome", "/Applications/Google Chrome.app"),
            InstalledApp("Notes", "/System/Applications/Notes.app"),
            InstalledApp("Chrome Helper", "/Applications/Google Chrome.app/Contents/Frameworks/Chrome Helper.app"),
            InstalledApp("Zebra", "/Applications/Zebra.app")]
    aliases = [["chrome", "google chrome", "chrome.app"], ["teams", "microsoft teams"]]
    sink = Sink()
    reg, inv = registry(sink, apps, aliases, resolved=["Zebra", "Not Installed"])

    async def go() -> List[str]:
        await reg.handle("apps_running", {"apps": [{"name": "Notes", "active": False},
                                                  {"name": "Messages", "active": True}]})
        await reg.handle("status", status())
        await settle(reg)
        return sink.sent[-1][0]
    p = run(go())
    assert p[:4] == ["jarvis", "javis", "karen", "hey jarvis"]            # deduplicated, normalised
    assert p[4:6] == ["messages", "notes"]                                 # running, active first
    assert p[6] == "zebra"                                                 # recently resolved and installed
    assert "not installed" not in p
    assert p.index("google chrome") < p.index("chrome") < p.index("safari")   # app then its alias
    assert "chrome helper" not in p                                        # nested bundle
    assert "teams" not in p and "microsoft teams" not in p                 # alias of an absent app
    assert len(p) == len(set(p))


def test_the_daemons_bound_cuts_the_list_and_keeps_the_agents() -> None:
    apps = [InstalledApp(f"App {i:03d}", f"/Applications/App {i:03d}.app") for i in range(40)]
    sink = Sink()
    reg, _ = registry(sink, apps)

    async def go() -> None:
        await reg.handle("status", status(max_phrases=6))
        await settle(reg)
    run(go())
    p = sink.sent[-1][0]
    assert len(p) == 6 and p[:4] == ["jarvis", "javis", "karen", "hey jarvis"]
    reg.max_phrases = 0
    assert reg.phrases() == []


# -- events and sending --------------------------------------------------------


def test_nothing_is_sent_before_the_daemon_states_its_bound() -> None:
    sink = Sink()
    reg, inv = registry(sink)

    async def go() -> None:
        await reg.handle("app_event", {"event": "launched", "app": {"name": "Safari"}})
        await settle(reg)
        assert sink.sent == [] and inv.calls == 0
        await reg.handle("status", {"graph": {}})                         # an older daemon: no asr_context
        await settle(reg)
        assert sink.sent == []
        await reg.handle("status", status())
        await settle(reg)
    run(go())
    assert len(sink.sent) == 1 and "safari" in sink.sent[0][0]


def test_sent_only_when_changed_and_resent_when_the_daemon_lost_it() -> None:
    sink = Sink()
    reg, _ = registry(sink)

    async def go() -> None:
        await reg.handle("status", status())
        await settle(reg)
        d = sink.sent[-1][1]
        assert d == ac.digest_of(sink.sent[-1][0])
        await reg.handle("status", status(digest=d))                       # the daemon holds it
        await settle(reg)
        assert len(sink.sent) == 1
        await reg.handle("status", status(digest=None))                    # daemon restarted
        await settle(reg)
        assert len(sink.sent) == 2 and sink.sent[-1][1] == d
        await reg.handle("status", status(digest=d))
        await reg.handle("app_event", {"event": "launched", "app": {"name": "Xcode", "bundle_id": "com.apple.dt.Xcode"}})
        await settle(reg)
        assert len(sink.sent) == 3 and "xcode" in sink.sent[-1][0]
    run(go())


def test_activation_reorders_and_termination_removes() -> None:
    sink = Sink()
    reg, _ = registry(sink)

    async def go() -> None:
        await reg.handle("status", status())
        for n in ("Mail", "Safari"):
            await reg.handle("app_event", {"event": "launched", "app": {"name": n}})
        await settle(reg)
        assert sink.sent[-1][0][4:6] == ["safari", "mail"]
        await reg.handle("app_event", {"event": "activated", "app": {"name": "Mail"}})
        await settle(reg)
        assert sink.sent[-1][0][4:6] == ["mail", "safari"]
        await reg.handle("app_event", {"event": "terminated", "app": {"name": "Mail"}})
        await settle(reg)
        assert "mail" not in sink.sent[-1][0]
    run(go())


def test_inventory_is_refreshed_only_when_it_changed() -> None:
    sink = Sink()
    reg, inv = registry(sink, [InstalledApp("Safari", "/Applications/Safari.app")])

    async def go() -> None:
        await reg.handle("status", status())
        await settle(reg)
        assert inv.calls == 1
        await reg.handle("app_event", {"event": "launched", "app": {"name": "Mail"}})
        await settle(reg)
        assert inv.calls == 1
        inv.apps.append(InstalledApp("Pixelmator Pro", "/Applications/Pixelmator Pro.app"))
        await reg.handle("app_event", {"event": "inventory_changed", "directory": "/Applications"})
        await settle(reg)
        assert inv.calls == 2 and "pixelmator pro" in sink.sent[-1][0]
    run(go())


def test_rebuilds_are_single_flight() -> None:
    gate = asyncio.Event()

    class SlowSink(Sink):
        async def __call__(self, phrases: List[str], digest: str) -> bool:
            await gate.wait()
            return await super().__call__(phrases, digest)
    sink = SlowSink()
    reg, _ = registry(sink)

    async def go() -> None:
        await reg.handle("status", status())
        await asyncio.sleep(0)
        for i in range(20):
            await reg.handle("app_event", {"event": "launched", "app": {"name": f"App {i}"}})
        gate.set()
        await settle(reg)
    run(go())
    assert len(sink.sent) == 2                       # the first, then ONE pass for the 20 events
    assert "app 19" in sink.sent[-1][0]


def test_a_failed_send_is_retried_on_the_next_status() -> None:
    sink = Sink(ok=False)
    reg, _ = registry(sink)

    async def go() -> None:
        await reg.handle("status", status())
        await settle(reg)
        assert reg.sent_digest is None
        sink.ok = True
        await reg.handle("status", status())
        await settle(reg)
    run(go())
    assert len(sink.sent) == 2 and reg.sent_digest == sink.sent[-1][1]


def test_malformed_frames_never_raise() -> None:
    sink = Sink()
    reg, _ = registry(sink)

    async def go() -> None:
        await reg.handle("status", {"asr_context": "nope"})
        await reg.handle("status", {"asr_context": {"max_phrases": True}})     # bool is not a bound
        await reg.handle("status", {"asr_context": {"max_phrases": -3}})
        await reg.handle("apps_running", {"apps": ["x", None, {"name": ""}, {"active": True}]})
        await reg.handle("app_event", {"event": "launched", "app": "Safari"})
        await reg.handle("app_event", {"event": "exploded"})
        await reg.handle("app_event", {})
        await settle(reg)
    run(go())
    assert sink.sent == [] and reg.max_phrases is None


def test_a_failing_source_never_breaks_the_push() -> None:
    sink = Sink()

    def bad() -> List[List[str]]:
        raise RuntimeError("alias table gone")
    reg = AsrContextRegistry(sink, inventory=Inventory([]), agents=lambda: ["jarvis"], aliases=bad)

    async def go() -> None:
        await reg.handle("status", status())
        await settle(reg)
    run(go())
    assert sink.sent == []                          # logged; the next event retries


# -- wiring ----------------------------------------------------------------------


@pytest.fixture
def unwarmed(monkeypatch: pytest.MonkeyPatch) -> None:
    """No warming of the first turn: it ends by asking a provider for its models."""
    from backend.audio import mac_voice_loop as mvl
    monkeypatch.setattr(mvl, "_warm_first_turn", lambda: asyncio.sleep(0))


def test_install_wires_the_link_and_the_voice_loop(unwarmed: None) -> None:
    from backend.audio import mac_voice_loop as mvl

    class Frame:
        def __init__(self, t: str, p: Dict[str, Any]) -> None:
            self.type, self.payload, self.binary = t, p, b""

    class Link:
        def __init__(self) -> None:
            self.handlers: Dict[str, List[Any]] = {}
            self.contexts: List[Tuple[List[str], str]] = []
            self._config = lambda: {}

        def on(self, k: str, h: Any) -> None:
            self.handlers.setdefault(k, []).append(h)

        async def set_asr_context(self, phrases: List[str], digest: str) -> bool:
            self.contexts.append((phrases, digest))
            return True

        async def send(self, p: Dict[str, Any]) -> bool:
            return True

    loop_registry: List[AsrContextRegistry] = []

    async def go() -> Link:
        link = Link()
        loop = mvl.install(link)
        assert isinstance(loop.asr_context, AsrContextRegistry)
        reg = loop.asr_context
        loop_registry.append(reg)
        reg._inventory_fn = Inventory([InstalledApp("Safari", "/Applications/Safari.app")])
        for h in link.handlers["status"]:
            await h(Frame("status", status()))
        await settle(reg)
        return link
    link = run(go())
    assert set(link.handlers) >= {"status", "app_event", "apps_running", "*"}
    # Installed by the voice loop it follows the conversation's state (asr_bias_tiers): nobody is
    # talking with JARVIS here, so only the assistants' phrases are biased -- the app is known, not sent.
    assert link.contexts and "jarvis" in link.contexts[-1][0] and "safari" not in link.contexts[-1][0]
    assert "safari" in loop_registry[0].phrases() and loop_registry[0].tiered()


def test_the_link_sends_an_asr_context_frame() -> None:
    from backend.audio.mac_audio_link import AudioDaemonLink
    link = AudioDaemonLink()
    sent: List[Dict[str, Any]] = []

    async def fake(p: Dict[str, Any], binary: bytes = b"") -> bool:
        sent.append(p)
        return True
    link.send = fake  # type: ignore[assignment]
    assert run(link.set_asr_context(["hey jarvis", "safari"], "abc"))
    assert sent == [{"type": "asr_context", "phrases": ["hey jarvis", "safari"], "digest": "abc"}]
    assert run(AudioDaemonLink().set_asr_context(["x"], "d")) is False     # not attached

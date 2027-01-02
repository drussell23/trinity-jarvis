"""tab_probe -- how long after a tab is shown does Chrome say the tab's address?

``python -m scripts.benchmarks.sight.tab_probe`` (at the Mac, with the operator). It starts a Chrome
of its own with an empty profile made for the run, so none of the user's tabs, history or sign-ins
are in it, and two pages this script serves from this Mac. The tabs are changed through that
Chrome's own debugging port: no cursor, no key. Read are the window's address and title and the two
pages' own text; no picture is taken and nothing leaves the Mac. Its Chrome is closed and the
profile removed at the end.

Printed: the lag of each change (address said, minus page shown), the slowest, and the
``settle_ms`` it asks for; and what ``page_reader`` itself read while the tabs were changing --
one reading that is accepted and holds the other page's text is a failure (exit 1).
"""
from __future__ import annotations

import contextlib
import http.server
import json
import math
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
PAGES = {"/red": "red page", "/blue": "blue page"}
Look = Callable[[], Tuple[Optional[str], Optional[str]]]


class _Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 -- the base class's name
        words = PAGES.get(self.path)
        body = f"<!doctype html><title>{words}</title><h1>{words}</h1>".encode()
        self.send_response(200 if words else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body if words else b"")

    def log_message(self, *_: Any) -> None:
        return None


def lag_ms(wanted: str, look: Look, *, poll_ms: float, give_up_ms: float,
           clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> Optional[float]:
    """From the page *wanted* being shown to its address being said, in ms (0: said first or
    together). None: one of the two never came."""
    began, shown, said = clock(), None, None
    while shown is None or said is None:
        now = clock()
        if (now - began) * 1000.0 > give_up_ms:
            return None
        address, words = look()
        said = now if said is None and address is not None and address.endswith(wanted) else said
        shown = now if shown is None and words == PAGES[wanted] else shown
        sleep(poll_ms / 1000.0)
    return max(0.0, (said - shown) * 1000.0)


def verdict(lags: Sequence[Optional[float]], margin: float) -> Dict[str, Any]:
    """What the lags ask for. One change that was never said makes them no answer."""
    known = sorted(lag for lag in lags if lag is not None)
    if not known or len(known) != len(lags):
        return {"changes": len(lags), "unanswered": len(lags) - len(known), "settle_ms": None}
    return {"changes": len(known), "unanswered": 0, "median_ms": round(known[len(known) // 2], 1),
            "slowest_ms": round(known[-1], 1), "settle_ms": math.ceil(known[-1] * margin)}


def mixed(said: Mapping[str, Any]) -> bool:
    """Whether a reading whose two marks agree holds text of the page it does not name."""
    if said.get("ok") is not True or said["before"] != said["after"] or not said["before"]["document"]:
        return False
    named = next((words for path, words in PAGES.items() if said["before"]["document"].endswith(path)), None)
    return any(words != named for page in said["pages"] for words in page["text"])


# ------------------------------------------------------------------ the Mac
@contextlib.contextmanager
def _served() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()


@contextlib.contextmanager
def _chrome(site: str, start_s: float) -> Iterator[Tuple[int, str]]:
    """A Chrome of our own showing both pages: its pid and its debugging address."""
    with tempfile.TemporaryDirectory(prefix="jarvis-tab-probe-", ignore_cleanup_errors=True) as profile:
        started = subprocess.Popen(
            [str(CHROME), f"--user-data-dir={profile}", "--remote-debugging-port=0", "--no-first-run",
             "--no-default-browser-check", "--disable-sync", "--force-renderer-accessibility",
             *(site + path for path in PAGES)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            yield started.pid, _port(Path(profile) / "DevToolsActivePort", start_s)
        finally:
            started.terminate()
            started.wait(timeout=start_s)


def _port(told: Path, start_s: float) -> str:
    ends = time.monotonic() + start_s
    while time.monotonic() < ends:
        lines = told.read_text().split() if told.exists() else []
        if lines:
            return f"http://127.0.0.1:{lines[0]}"
        time.sleep(0.05)
    raise SystemExit("the probe's Chrome did not start")


def _tabs(port: str, start_s: float) -> Dict[str, str]:
    """The debugging id of each page's tab, once both are there."""
    ends = time.monotonic() + start_s
    while time.monotonic() < ends:
        with urllib.request.urlopen(f"{port}/json/list", timeout=5) as said:
            found = {path: one["id"] for one in json.load(said) for path in PAGES if one["url"].endswith(path)}
        if len(found) == len(PAGES):
            return found
        time.sleep(0.05)
    raise SystemExit("the probe's two pages did not open")


def _look(pid: int) -> Look:
    """The address the window says, and the text of the page it shows."""
    from backend.ghost_hands import page_reader, window_privacy
    from backend.ghost_hands.ax_windows import window_by_id
    ask = window_privacy.asker()

    def look() -> Tuple[Optional[str], Optional[str]]:
        window, found = window_by_id(pid), []
        if window is None:
            return None, None
        address = ask(window, "AXDocument")[1]
        window_privacy.read(window, ask, holds_back=True, max_elements=2000, ends=time.monotonic() + 1.0,
                            hear=lambda one, role, page, _path: found.append(str(ask(one, "AXValue")[1]))
                            if role == page_reader.TEXT and page is not None else None)
        return str(address) if address else None, found[0] if found else None
    return look


def _changes(port: str, tabs: Mapping[str, str], holds: Sequence[float], flips: int) -> Iterator[Tuple[str, float]]:
    """Each change of tab, made as it is asked for: the page it shows and how long it stays."""
    paths = list(PAGES)
    for number in range(flips * len(holds)):
        path = paths[number % len(paths)]
        urllib.request.urlopen(f"{port}/json/activate/{tabs[path]}", timeout=5).close()
        yield path, holds[number % len(holds)]


def _readings(pid: int, limits: Mapping[str, Any], over: threading.Event, into: List[Dict[str, Any]]) -> None:
    from backend.ghost_hands import page_reader
    while not over.is_set():
        into.append(page_reader.of(pid, limits))


def measure(given: Mapping[str, Any]) -> Dict[str, Any]:
    probe = given["tab_probe"]
    with _served() as site, _chrome(site, probe["start_s"]) as (pid, port):
        tabs, look = _tabs(port, probe["start_s"]), _look(pid)
        waits = {"poll_ms": probe["poll_ms"], "give_up_ms": probe["give_up_ms"]}
        lags = [lag_ms(path, look, **waits) for path, _hold in _changes(port, tabs, probe["hold_ms"], probe["flips"])]
        out, over, read = verdict(lags[1:], probe["margin"]), threading.Event(), []
        reader = threading.Thread(target=_readings, args=(
            pid, {**given["page_read"], "settle_ms": out["settle_ms"] or given["page_read"]["settle_ms"]}, over, read))
        reader.start()
        for _path, hold in _changes(port, tabs, probe["hold_ms"], probe["flips"]):
            time.sleep(hold / 1000.0)
        over.set()
        reader.join()
    same = [one for one in read if one.get("ok") is True and one["before"] == one["after"]]
    return {**out, "readings": len(read), "accepted": len(same), "mixed": sum(map(mixed, read))}


def main() -> int:
    if sys.platform != "darwin" or not CHROME.exists():
        print("this probe needs Google Chrome on a Mac")
        return 3
    from backend.core import site_origin
    found = measure(site_origin.declared())
    print(json.dumps(found, indent=1))
    return 0 if found["settle_ms"] is not None and found["mixed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

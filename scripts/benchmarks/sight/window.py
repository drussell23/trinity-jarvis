"""window -- the test window's own process: draws a scene, says when it drew each step.

    python -m scripts.benchmarks.sight.window     (started by testwindow.TestWindow)

Lines in (stdin): the spec (one JSON line: steps, size in points, theme,
how long the scene runs), then ``go`` to start the scene and ``quit`` (or
end of file) to leave. Lines out (stdout), JSON each:

    {"ready": {...}}     the window is on screen: its id, pid, size in points and pixels, scale
    {"drawn": i, ...}    step i was drawn at t_ns (time.monotonic_ns(): the frame ring's clock),
                         with the box of each text in the window's own pixels, from its top left
    {"done": {...}}      the scene is over: steps drawn, steps skipped because they were late

The window has no title bar (what is captured is exactly what is drawn),
takes the system's dark or light appearance and its own colours and fonts,
never becomes the active app and never touches the cursor.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import AppKit
import Foundation
import objc
import Quartz

from . import scenes

APPEARANCES = {"dark": AppKit.NSAppearanceNameDarkAqua, "light": AppKit.NSAppearanceNameAqua}
PAD_PT = 12.0


def say(line: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(line, separators=(",", ":")) + "\n")
    sys.stdout.flush()


# Every font a scene uses, made once before the window shows and held for its life.
_FONTS: Dict[Tuple[str, float], Any] = {}


def _make_font(font: str, size_pt: float) -> Any:
    if font == scenes.CODE:
        return AppKit.NSFont.monospacedSystemFontOfSize_weight_(size_pt, AppKit.NSFontWeightRegular)
    if font != scenes.UI:
        return AppKit.NSFont.fontWithName_size_(font, size_pt)      # a font's own name; None: load_fonts refuses
    return AppKit.NSFont.systemFontOfSize_(size_pt)


def load_fonts(steps: List[scenes.Step]) -> None:
    """Make the fonts of every item of every step, once. Asking AppKit for a system
    font on every step (the video scene: ~120 times a second) now and then got nil
    back (measured 2026-12-13): inside drawRect_ that raised and AppKit ended the
    window (SIGTRAP, +[NSApplication _crashOnException:]); inside a step's timer it
    stopped the scene for good, so "done" never came. A font that cannot be made
    is refused here, before the window shows, naming it."""
    for key in sorted({(item.font, float(item.size_pt)) for step in steps for item in step.items}):
        made = _FONTS.get(key) or _make_font(*key)
        if made is None:
            raise RuntimeError(f"the system has no {key[0]} font at {key[1]} pt")
        _FONTS[key] = made


def font_of(item: scenes.Item) -> Any:
    """The item's font, as :func:`load_fonts` made it (a font not made there is a fault, not a fallback)."""
    return _FONTS[(item.font, float(item.size_pt))]


class SceneView(AppKit.NSView):
    """Draws the step it was last given; says so the first time each step is drawn."""

    def initWithFrame_(self, frame: Any) -> Any:
        self = objc.super(SceneView, self).initWithFrame_(frame)
        if self is not None:
            self.step, self.index, self.said = None, -1, -1
        return self

    def isFlipped(self) -> bool:                         # y grows downwards, as a scene's items say
        return True

    def show_(self, numbered: Any) -> None:
        """Show a step, redrawing only what differs from the one before -- as an app's own text view
        does, so the capture source is told a change's true extent, not "the whole window"."""
        before = self.step
        self.index, self.step = numbered
        rect = self._changed(before, self.step)
        if rect is None:
            self.setNeedsDisplay_(True)
        else:
            self.setNeedsDisplayInRect_(rect)

    @objc.python_method
    def _changed(self, before: Any, after: Any) -> Any:
        """The rect holding what differs between two steps; None: all of it (the first step, a
        dialog coming or going, or two steps that draw the same)."""
        if before is None or before.dialog != after.dialog:
            return None
        boxes = [self._item_box(item) for item in set(before.items) ^ set(after.items)]
        if before.bar != after.bar:
            boxes += [self._bar_box(bar) for bar in (before.bar, after.bar) if bar is not None]
        if not boxes:
            return None
        rect = boxes[0]
        for box in boxes[1:]:
            rect = Foundation.NSUnionRect(rect, box)
        return Foundation.NSIntegralRect(Foundation.NSInsetRect(rect, -PAD_PT, -PAD_PT))

    @objc.python_method
    def _item_box(self, item: scenes.Item) -> Any:
        size = AppKit.NSAttributedString.alloc().initWithString_attributes_(
            item.text, {AppKit.NSFontAttributeName: font_of(item)}).size()
        return Foundation.NSMakeRect(item.x_pt, item.y_pt, size.width, size.height)

    @objc.python_method
    def _bar_box(self, fraction: float) -> Any:
        bounds = self.bounds()
        return Foundation.NSMakeRect(0, bounds.size.height * fraction, bounds.size.width, bounds.size.height / 8)

    def drawRect_(self, rect: Any) -> None:
        AppKit.NSColor.windowBackgroundColor().setFill()
        AppKit.NSRectFill(self.bounds())
        step = self.step
        if step is None:
            return
        if step.bar is not None:
            self._bar(step.bar)
        if step.dialog:
            self._dialog_box([item for item in step.items if item.role in ("dialog", "button")])
        boxes = [self._text(item) for item in step.items]
        if self.said != self.index:
            self.said = self.index
            say({"drawn": self.index, "t_ns": time.monotonic_ns(), "label": step.label, "boxes": boxes})

    @objc.python_method
    def _scale(self) -> float:
        return float(self.window().backingScaleFactor())

    @objc.python_method
    def _text(self, item: scenes.Item) -> Dict[str, Any]:
        colour = AppKit.NSColor.alternateSelectedControlTextColor() if item.role == "button" \
            else AppKit.NSColor.labelColor()
        attributes = {AppKit.NSFontAttributeName: font_of(item), AppKit.NSForegroundColorAttributeName: colour}
        text = AppKit.NSAttributedString.alloc().initWithString_attributes_(item.text, attributes)
        size = text.size()
        if item.role == "button":
            self._button(item, size)
        text.drawAtPoint_(Foundation.NSMakePoint(item.x_pt, item.y_pt))
        scale = self._scale()
        return {"text": item.text, "role": item.role, "font": item.font, "size_pt": item.size_pt,
                "x": round(item.x_pt * scale, 1), "y": round(item.y_pt * scale, 1),
                "w": round(size.width * scale, 1), "h": round(size.height * scale, 1)}

    @objc.python_method
    def _button(self, item: scenes.Item, size: Any) -> None:
        box = Foundation.NSMakeRect(item.x_pt - PAD_PT, item.y_pt - PAD_PT / 3, size.width + 2 * PAD_PT,
                                    size.height + 2 * PAD_PT / 3)
        AppKit.NSColor.controlAccentColor().setFill()
        AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(box, PAD_PT / 2, PAD_PT / 2).fill()

    @objc.python_method
    def _dialog_box(self, items: List[scenes.Item]) -> None:
        if not items:
            return
        width = max(AppKit.NSAttributedString.alloc().initWithString_attributes_(
            item.text, {AppKit.NSFontAttributeName: font_of(item)}).size().width for item in items)
        top, bottom = min(item.y_pt for item in items), max(item.y_pt + item.size_pt * 2 for item in items)
        left = min(item.x_pt for item in items)
        box = Foundation.NSMakeRect(left - 2 * PAD_PT, top - 2 * PAD_PT, width + 4 * PAD_PT, bottom - top + 4 * PAD_PT)
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(box, PAD_PT, PAD_PT)
        AppKit.NSColor.controlBackgroundColor().setFill()
        path.fill()
        AppKit.NSColor.separatorColor().setStroke()
        path.stroke()

    @objc.python_method
    def _bar(self, fraction: float) -> None:
        AppKit.NSColor.controlAccentColor().setFill()
        AppKit.NSRectFill(self._bar_box(fraction))


class Player(AppKit.NSObject):
    """Shows each step when it is due. A step that is already overdue when
    its turn comes is skipped, and counted: the scene keeps its own time."""

    def initWithView_steps_seconds_(self, view: Any, steps: List[scenes.Step], seconds: float) -> Any:
        self = objc.super(Player, self).init()
        if self is not None:
            self.view, self.steps, self.seconds = view, steps, seconds
            self.next, self.started, self.skipped, self.shown = 0, 0.0, 0, 0
        return self

    def go(self) -> None:
        if self.started:
            return
        self.started = time.monotonic()
        self.tick_(None)

    def tick_(self, timer: Any) -> None:
        elapsed = time.monotonic() - self.started
        due = self.next
        while due + 1 < len(self.steps) and self.steps[due + 1].at_s <= elapsed:
            due += 1
        if due < len(self.steps) and self.steps[due].at_s <= elapsed:
            self.skipped += due - self.next
            self.view.show_((due, self.steps[due]))
            self.shown, self.next = self.shown + 1, due + 1
        after = self.steps[self.next].at_s if self.next < len(self.steps) else self.seconds
        if self.next >= len(self.steps) and elapsed >= self.seconds:
            say({"done": {"shown": self.shown, "skipped": self.skipped, "steps": len(self.steps)}})
            return
        AppKit.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            max(0.0, after - elapsed), self, "tick:", None, False)


def make_window(spec: Dict[str, Any]) -> Any:
    screen = AppKit.NSScreen.mainScreen().visibleFrame()
    width, height = float(spec["width_pt"]), float(spec["height_pt"])
    # On whole points (a window on a half point is reported a point larger), and with no
    # opening animation (a window captured while it zooms open is sized as it was mid-zoom:
    # measured 2026-12-11, the same 960 x 600 window gave rings of 962 x 601 and 942 x 589).
    frame = Foundation.NSMakeRect(round(screen.origin.x + (screen.size.width - width) / 2),
                                  round(screen.origin.y + (screen.size.height - height) / 2), width, height)
    window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        frame, AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered, False)
    window.setAnimationBehavior_(AppKit.NSWindowAnimationBehaviorNone)
    window.setHasShadow_(False)                          # what is captured is exactly what is drawn
    window.setAppearance_(AppKit.NSAppearance.appearanceNamed_(APPEARANCES[spec["theme"]]))
    window.setReleasedWhenClosed_(False)
    window.setContentView_(SceneView.alloc().initWithFrame_(Foundation.NSMakeRect(0, 0, width, height)))
    return window


def refresh_hz(window: Any) -> float:
    """What the window's display refreshes at now, frames a second: its active
    mode's rate, else the most its screen can show; 0 when neither says (the
    harness then judges by the policy's fallback)."""
    screen = window.screen() or AppKit.NSScreen.mainScreen()
    if screen is None:
        return 0.0
    number = screen.deviceDescription().get("NSScreenNumber")
    mode = Quartz.CGDisplayCopyDisplayMode(int(number)) if number is not None else None
    active = float(Quartz.CGDisplayModeGetRefreshRate(mode)) if mode is not None else 0.0
    return active or float(screen.maximumFramesPerSecond())


def ready_line(window: Any, spec: Dict[str, Any]) -> Dict[str, Any]:
    import os

    scale = float(window.backingScaleFactor())
    bundle = AppKit.NSBundle.mainBundle().bundleIdentifier()
    return {"ready": {"window_id": int(window.windowNumber()), "pid": os.getpid(), "bundle_id": bundle,
                      "points": [spec["width_pt"], spec["height_pt"]], "scale": scale,
                      "pixels": [round(spec["width_pt"] * scale), round(spec["height_pt"] * scale)],
                      "theme": spec["theme"], "refresh_hz": refresh_hz(window)}}


def on_screen(window: Any) -> bool:
    """The window server's own word that the window is on screen at its size:
    what any other process (the capture source among them) is told."""
    listed = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionIncludingWindow, window.windowNumber())
    for entry in listed or []:
        bounds = entry.get(Quartz.kCGWindowBounds) or {}
        frame = window.frame()
        if entry.get(Quartz.kCGWindowIsOnscreen) and (bounds.get("Width"), bounds.get("Height")) == (
                frame.size.width, frame.size.height):
            return True
    return False


class Arrival(AppKit.NSObject):
    """Says ``ready`` once the window server has the window on screen, asked
    once per screen refresh until it has (the harness bounds the wait)."""

    def initWithWindow_spec_then_(self, window: Any, spec: Dict[str, Any], then: Any) -> Any:
        self = objc.super(Arrival, self).init()
        if self is not None:
            self.window, self.spec, self.then = window, spec, then
        return self

    def check_(self, timer: Any) -> None:
        if not on_screen(self.window):
            return
        timer.invalidate()
        say(ready_line(self.window, self.spec))
        self.then()

    def start(self) -> None:
        refresh = 1.0 / max(1, AppKit.NSScreen.mainScreen().maximumFramesPerSecond())
        AppKit.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            refresh, self, "check:", None, True)


def listen(player: Any, app: Any) -> None:
    """Commands from the harness, on a thread of their own, done on the main thread."""
    def on_main(block: Any) -> None:
        AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(block)
    for line in sys.stdin:
        if line.strip() == "go":
            on_main(player.go)
        elif line.strip() == "quit":
            break
    on_main(lambda: app.terminate_(None))


def kept_awake() -> Any:
    """An activity held for the window's whole life: App Nap off, timers on time.

    The window is a background app (no Dock icon, never active): macOS may nap it,
    coalescing and holding back the timers that show each step and say the scene is
    done, which would make steps draw late in the timings the benchmark records.
    (The stall seen on 2026-12-13 was not this: it was a font AppKit returned as nil,
    see :func:`load_fonts`.)"""
    options = Foundation.NSActivityUserInitiated | Foundation.NSActivityLatencyCritical
    return Foundation.NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
        options, "sight benchmark test window: every step on time")


def main() -> int:
    spec = json.loads(sys.stdin.readline())
    steps = scenes.from_dicts(spec["steps"])
    try:
        load_fonts(steps)
    except RuntimeError as exc:                          # the harness reports what the window said, then refuses
        print(f"sight-bench-window: {exc}", file=sys.stderr)
        return 1
    activity = kept_awake()                              # held until the process ends  # noqa: F841
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)     # no Dock icon, never active
    window = make_window(spec)
    player = Player.alloc().initWithView_steps_seconds_(window.contentView(), steps, float(spec["seconds"]))
    window.orderFrontRegardless()                        # shown without taking the keyboard or the cursor
    window.displayIfNeeded()
    hears = threading.Thread(target=listen, args=(player, app), name="sight-bench-window-stdin", daemon=True)
    arrival = Arrival.alloc().initWithWindow_spec_then_(window, spec, hears.start)
    arrival.start()
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())

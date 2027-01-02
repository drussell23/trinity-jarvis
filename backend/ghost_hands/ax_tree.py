"""ax_tree -- one app's elements as macOS gives them, for ``ax_resolve``.

Imported only by the process that holds the Accessibility observers: it uses
ApplicationServices, which the kernel never imports (``ax_windows``).

It only reads. It sets nothing on the app but how long an answer may take
(``messaging_timeout_ms``, on this process's own handle): never
``AXManualAccessibility`` or ``AXEnhancedUserInterface``, which would make an app
build a tree it had not built. An app that does not answer in time raises
:class:`NoAnswer`, which is not the same as having nothing there.
"""
from __future__ import annotations

from typing import Any, Optional, Tuple

from backend.ghost_hands.ax_resolve import NoAnswer, Rect


class AppTree:
    """*services*: ApplicationServices, given by a test."""

    def __init__(self, pid: int, messaging_timeout_ms: float, services: Any = None) -> None:
        if services is None:
            import ApplicationServices as services
        self._as = services
        self._app = services.AXUIElementCreateApplication(int(pid))
        services.AXUIElementSetMessagingTimeout(self._app, messaging_timeout_ms / 1000)

    def at(self, x: float, y: float) -> Any:
        return self._answer(self._as.AXUIElementCopyElementAtPosition(self._app, x, y, None))

    def parent(self, element: Any) -> Any:
        return self._attr(element, "AXParent")

    def role(self, element: Any) -> Tuple[Optional[str], Optional[str]]:
        return _text(self._attr(element, "AXRole")), _text(self._attr(element, "AXSubrole"))

    def frame(self, element: Any) -> Optional[Rect]:
        position, size = self._attr(element, "AXPosition"), self._attr(element, "AXSize")
        if position is None or size is None:
            return None
        ok, point = self._as.AXValueGetValue(position, self._as.kAXValueCGPointType, None)
        ok2, extent = self._as.AXValueGetValue(size, self._as.kAXValueCGSizeType, None)
        return (float(point.x), float(point.y), float(extent.width), float(extent.height)) if ok and ok2 else None

    def words(self, element: Any) -> Tuple[Optional[str], Optional[str]]:
        """Its label (its title, or else its description) and its value, where that is text."""
        label = _text(self._attr(element, "AXTitle")) or _text(self._attr(element, "AXDescription"))
        return label, _text(self._attr(element, "AXValue"))

    def _attr(self, element: Any, name: str) -> Any:
        return self._answer(self._as.AXUIElementCopyAttributeValue(element, name, None))

    def _answer(self, given: Tuple[int, Any]) -> Any:
        err, value = given
        if err == self._as.kAXErrorCannotComplete:             # it did not answer in time
            raise NoAnswer
        return None if err else value


def _text(value: Any) -> Optional[str]:
    return str(value) if isinstance(value, str) else None


__all__ = ["AppTree"]

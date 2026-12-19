"""Glassmorphic panels for the kiosk, built once and blitted every frame.

A translucent rounded rectangle costs nothing to draw but everything to *make*:
pygame's `SRCALPHA` surfaces have to be built per size. So each panel is built
the first time a layout asks for it and cached by its geometry, which keeps the
30 Hz loop to a handful of blits on the Pi. Nothing here reads status - the
kiosk decides what a panel says, this module only decides what it looks like.
"""

from __future__ import annotations

from typing import Any

# The whole premium read comes from three layers: a barely-there fill, a cool
# border, and one lighter inner edge standing in for the specular line a real
# sheet of glass would catch from the screen's own glow.
GLASS_FILL = (148, 178, 236, 22)
GLASS_BORDER = (150, 196, 255, 96)
GLASS_EDGE = (255, 255, 255, 40)
PANEL_FILL = (12, 20, 40, 208)
VEIL_FILL = (6, 10, 22, 150)


class Glass:
    """Cached rounded translucent surfaces, drawn onto any pygame surface."""

    def __init__(self, pg: Any) -> None:
        self.pg = pg
        self._cache: dict[tuple, Any] = {}

    def panel(self, width: int, height: int, *, radius: int = 16,
              fill: tuple = GLASS_FILL, border: tuple = GLASS_BORDER) -> Any:
        width, height = max(1, int(width)), max(1, int(height))
        radius = max(0, min(int(radius), height // 2, width // 2))
        key = (width, height, radius, fill, border)
        surface = self._cache.get(key)
        if surface is None:
            surface = self._build(width, height, radius, fill, border)
            self._cache[key] = surface
        return surface

    def _build(self, width: int, height: int, radius: int,
               fill: tuple, border: tuple) -> Any:
        pg = self.pg
        surface = pg.Surface((width, height), pg.SRCALPHA)
        rect = pg.Rect(0, 0, width, height)
        pg.draw.rect(surface, fill, rect, border_radius=radius)
        if border[3] > 0:
            # Inset by one pixel so the border's outer edge is the panel's edge
            # rather than a clipped half-width line.
            pg.draw.rect(surface, border, rect.inflate(-2, -2), width=1,
                         border_radius=max(0, radius - 1))
        if radius > 0:
            # The highlight is the top arc only: a full inner ring reads as a
            # stroke, and a stroke is what makes glass look like a button.
            self._top_edge(surface, width, radius)
        return surface

    def _top_edge(self, surface: Any, width: int, radius: int) -> None:
        pg = self.pg
        y = 1
        span = max(0, width - 2 * radius - 8)
        if span > 0:
            pg.draw.line(surface, GLASS_EDGE, (radius + 4, y), (radius + 4 + span, y))
        for offset in range(0, radius):
            # Two short runs either side of the arc, fading inward: cheaper than a
            # per-pixel circle and it disappears exactly where the curve turns.
            x = radius - offset
            if x > 0:
                pg.draw.line(surface, GLASS_EDGE, (x, offset + 1), (x + 1, offset + 1))
                pg.draw.line(surface, GLASS_EDGE,
                             (width - x - 1, offset + 1), (width - x - 2, offset + 1))

    def draw(self, screen: Any, rect: tuple[int, int, int, int], *, radius: int = 16,
             fill: tuple = GLASS_FILL, border: tuple = GLASS_BORDER) -> Any:
        """Blit the cached panel for `rect` (left, top, width, height)."""
        surface = self.panel(rect[2], rect[3], radius=radius, fill=fill, border=border)
        screen.blit(surface, (rect[0], rect[1]))
        return surface


__all__ = ["Glass", "GLASS_BORDER", "GLASS_FILL", "PANEL_FILL", "VEIL_FILL"]

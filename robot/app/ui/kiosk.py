"""Touchscreen kiosk: renders the live robot status as SHRESTH AI's face.

`KioskView` is pure (a snapshot in, a display model out) so the rules can be
unit-tested without a screen. `PygameKiosk` is the only place that touches
pygame, and it draws exactly what `KioskView` says - it has no other source of
status, which is what keeps a fake green checkmark from ever reaching the
screen.

The kiosk never talks to the hardware. It reads the robot process over a Unix
socket and may only send `estop` / `stop`, which the runtime executes on its own
main loop.
"""

from __future__ import annotations

import logging
import os
import random
import time
from dataclasses import dataclass, field
from typing import Any

from app.branding import DISPLAY_NAME, SUBTITLE
from app.ui.face import AnimatedFace, FaceState
from app.ui.preflight import COMPONENTS
from app.ui.status import StatusClient

logger = logging.getLogger("robot.ui.kiosk")

STATUS_COLORS = {
    "ok": (46, 204, 113),
    "simulated": (240, 178, 52),
    "degraded": (235, 140, 52),
    "disabled": (150, 160, 180),
    "unknown": (150, 160, 180),
    "fail": (231, 76, 60),
}
STATUS_GLYPHS = {
    "ok": "+",
    "simulated": "~",
    "degraded": "!",
    "disabled": "o",
    "unknown": "?",
    "fail": "x",
}
FACE_COLORS = {
    "idle": (120, 200, 255),
    "booting": (150, 160, 180),
    "initializing": (150, 160, 180),
    "listening": (120, 255, 200),
    "thinking": (200, 160, 255),
    "speaking": (255, 220, 120),
    "smiling": (120, 230, 160),
    "task_complete": (120, 230, 160),
    "degraded": (240, 178, 52),
    "warning": (235, 140, 52),
    "error": (231, 76, 60),
    "blinking": (120, 200, 255),
    "clarification_needed": (240, 178, 52),
}


@dataclass
class ComponentRow:
    name: str
    status: str
    detail: str
    simulated: bool


@dataclass
class KioskView:
    """Display model built from one status snapshot."""

    rows: list[ComponentRow] = field(default_factory=list)
    face_state: str = "booting"
    headline: str = "BOOTING"
    banner: str = ""
    banner_color: str = "neutral"
    mode: str = ""
    simulated: bool = True
    metrics: dict[str, Any] = field(default_factory=dict)
    age_s: float = 0.0
    connected: bool = False
    last_error: str = ""
    # The words of the last voice turn. With the 3.5 mm jack as the only sink on
    # this board, an answer that is not plugged into anything exists only in the
    # log unless the screen says it.
    last_heard: str = ""
    last_spoken: str = ""

    @classmethod
    def from_snapshot(cls, snapshot: dict[str, Any] | None, *, client_error: str = "",
                      now: float | None = None) -> KioskView:
        if snapshot is None:
            return cls(
                rows=[ComponentRow(name, "unknown", "waiting for the robot process",
                                   True) for name in COMPONENTS],
                face_state="booting",
                headline="CONNECTING",
                banner="No status from the robot service yet",
                banner_color="warn",
                connected=False,
                last_error=client_error,
            )
        components = snapshot.get("components", {})
        rows = [
            ComponentRow(
                name,
                str(components.get(name, {}).get("status", "unknown")),
                str(components.get(name, {}).get("detail", "")),
                bool(components.get(name, {}).get("simulated", snapshot.get("simulated", True))),
            )
            for name in COMPONENTS
        ]
        state = str(snapshot.get("robot_state", "") or snapshot.get("boot_phase", ""))
        overall = str(snapshot.get("overall", "unknown"))
        connected = bool(snapshot.get("updated_at", 0)) and not client_error
        age = max(0.0, (now or time.time()) - float(snapshot.get("updated_at", 0.0)))
        if not connected or age > 10.0:
            # A stale feed is an unknown feed: the screen must not keep showing
            # last second's hardware truth as if it were current.
            headline = "STATUS STALE"
            banner = f"No status update for {age:.0f}s - the robot loop may be stuck"
            banner_color = "bad"
            face_state = "warning"
        else:
            headline = {"estop": "E-STOP", "fault": "FAULT"}.get(
                state, "READY" if state == "ready" else state.upper() or "BOOTING")
            banner_color = {"ok": "good", "simulated": "warn", "degraded": "warn",
                            "fail": "bad", "unknown": "warn"}.get(overall, "warn")
            banner = ("All pre-flight checks passed on real hardware" if overall == "ok"
                      else "Values are SIMULATED - not hardware truth"
                      if overall == "simulated"
                      else f"Pre-flight: {overall}")
            face_state = str(snapshot.get("face_state", "idle"))
        if snapshot.get("simulated"):
            banner = "SIMULATED BACKENDS - no hardware values on this screen"
            banner_color = "warn"
        if connected and snapshot.get("motion_available", True) is False:
            # A vision-only build must never read as a fully ready robot: the
            # perception rows can all be green while the drive system does not
            # exist in this process at all. The headline names the missing half
            # rather than leaving the operator to infer it from a row.
            headline = "VISION ONLY"
            banner = ("AI, voice and camera active - ESP32 not connected, so "
                      "motors and navigation are unavailable")
            banner_color = "warn"
        return cls(
            rows=rows,
            face_state=face_state,
            headline=headline,
            banner=banner,
            banner_color=banner_color,
            mode=str(snapshot.get("mode", "")),
            simulated=bool(snapshot.get("simulated", True)),
            metrics=dict(snapshot.get("metrics", {})),
            age_s=age,
            connected=connected,
            last_error=client_error,
            last_heard=str(snapshot.get("last_heard", "") or ""),
            last_spoken=str(snapshot.get("last_spoken", "") or ""),
        )

    def format_text(self) -> str:
        """Terminal rendering of the same model (headless / --text mode)."""
        lines = [f"        [{DISPLAY_NAME}]", f"      {SUBTITLE}", "",
                 f"          {self.headline}"]
        if self.banner:
            lines.append(f"        {self.banner}")
        if self.last_heard:
            lines.append(f"      heard    {self.last_heard[:70]}")
            lines.append("      answer   "
                         + (self.last_spoken[:70] if self.last_spoken
                            else "no answer came"))
        lines.append("")
        for row in self.rows:
            glyph = STATUS_GLYPHS.get(row.status, "?")
            lines.append(f"      {row.name:<12} [{glyph}] {row.status:<9} {row.detail[:60]}")
        metrics = self.metrics or {}
        sonar = metrics.get("sonar_cm") or {}
        if sonar:
            lines.append("")
            lines.append("      sonar   " + " ".join(
                f"{k}={v if v is not None else 'None'}" for k, v in sorted(sonar.items())))
        if metrics.get("battery_mv") is not None:
            lines.append(f"      battery {metrics['battery_mv']} mV "
                         f"({metrics.get('battery_health', '?')})")
        return "\n".join(lines)


def format_snapshot(snapshot: dict[str, Any] | None) -> str:
    return KioskView.from_snapshot(snapshot).format_text()


def estop_circle(width: int, height: int) -> tuple[int, int, int]:
    """Centre and radius of the E-STOP button for a panel of this size."""
    r = int(height * 0.11)
    return width - r - 24, height - r - 18, r


def estop_box(width: int, height: int) -> tuple[int, int, int, int]:
    """left, top, right, bottom of the button's bounding box."""
    cx, cy, r = estop_circle(width, height)
    return cx - r, cy - r, cx + r, cy + r


def row_geometry(width: int, height: int, count: int) -> list[tuple[int, int, int]]:
    """(name_y, text_left, detail_y) for each status row, top to bottom.

    One function because the test that proves a verdict clears the E-STOP button
    has to lay the rows out exactly the way the panel does.
    """
    left = int(width * 0.46)
    top = int(height * 0.20)
    row_h = int(height * 0.115)
    return [(top + index * row_h, left + 34, top + index * row_h + 26)
            for index in range(count)]


def row_text_px(*, width: int, height: int, text_left: int, band_top: int,
                band_bottom: int, right_margin: int = 58) -> int:
    """How wide a status row may be, given that the E-STOP button is painted on top.

    The button is drawn after the rows, so a verdict running under it is a verdict
    nobody reads - and the bottom row is the one that carries the Safety reason.
    Measured on the device 2026-10-16: on the 1024x600 panel the Safety detail was
    half covered, which is exactly the row vision-only must not hide.
    """
    e_left, e_top, _e_right, e_bottom = estop_box(width, height)
    limit = width - right_margin
    if band_bottom > e_top and band_top < e_bottom:
        limit = min(limit, e_left - 8)
    return max(0, limit - text_left)


class PygameKiosk:
    """Fullscreen renderer for `KioskView` (7-inch 1024x600 panel)."""

    def __init__(self, client: StatusClient, *, width: int = 1024, height: int = 600,
                 fullscreen: bool = True, tick_s: float = 1 / 30) -> None:
        import pygame  # imported lazily: tests and dev hosts may have no display

        self.pg = pygame
        self.client = client
        self.width, self.height = width, height
        self.fullscreen = fullscreen
        self.tick_s = tick_s
        self.face = AnimatedFace()
        self._clock = pygame.time.Clock()
        self._blink_until = 0.0
        self._next_blink = time.monotonic() + random.uniform(2.0, 5.0)
        self._view = KioskView.from_snapshot(None)
        self._fonts: dict[int, Any] = {}
        self.estop_requests = 0
        self.quit_requested = False

    # -- setup ------------------------------------------------------------ #

    def open(self) -> None:
        pygame = self.pg
        pygame.init()
        # NOFRAME is not cosmetic. Under labwc a plain FULLSCREEN request from
        # XWayland comes back decorated, and the panel then eats the title bar
        # and the bottom metric line - the two rows that carry the verdicts.
        flags = (pygame.FULLSCREEN | pygame.NOFRAME) if self.fullscreen else 0
        try:
            self.screen = pygame.display.set_mode((self.width, self.height), flags)
        except pygame.error as first_error:
            # On labwc the choice is between the Wayland backend and Xwayland,
            # and which one is present depends on how the session was started.
            # Try Wayland explicitly before admitting there is no display.
            for driver in ("wayland", "x11"):
                os.environ["SDL_VIDEODRIVER"] = driver
                pygame.display.quit()
                pygame.display.init()
                try:
                    self.screen = pygame.display.set_mode((self.width, self.height), flags)
                except pygame.error:
                    continue
                logger.info("kiosk display opened with SDL driver=%s", driver)
                break
            else:
                raise RuntimeError(
                    "no graphical backend available "
                    f"(DISPLAY={os.environ.get('DISPLAY', '')!r} "
                    f"WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY', '')!r}): "
                    f"{first_error}"
                ) from first_error
        # Lay out against the surface that actually exists, not the requested
        # size: a panel that reports something else must still not clip text.
        self.width, self.height = self.screen.get_size()
        pygame.display.set_caption(DISPLAY_NAME)
        logger.info("kiosk display opened (%dx%d fullscreen=%s driver=%s)",
                    self.width, self.height, self.fullscreen,
                    os.environ.get("SDL_VIDEODRIVER", "auto"))

    def close(self) -> None:
        try:
            self.pg.display.quit()
            self.pg.quit()
        except Exception:  # noqa: BLE001 - teardown best effort
            logger.debug("kiosk teardown raised", exc_info=True)

    def font(self, size: int):
        cached = self._fonts.get(size)
        if cached is None:
            cached = self._fonts[size] = self.pg.font.SysFont("dejavusans,liberation", size)
        return cached

    # -- loop ------------------------------------------------------------- #

    def run(self, max_s: float | None = None) -> int:
        """Render until the window is closed. `max_s` bounds it for smoke tests."""
        self.open()
        started = time.monotonic()
        try:
            while not self.quit_requested:
                if max_s is not None and time.monotonic() - started > max_s:
                    return 0
                snapshot = self.client.poll()
                self._view = KioskView.from_snapshot(snapshot,
                                                     client_error=self.client.last_error)
                self._handle_events()
                self._advance_face()
                self._draw()
                self._clock.tick(30)
        finally:
            self.close()
        return 0

    def _handle_events(self) -> None:
        pygame = self.pg
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                self.quit_requested = True
            elif event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                self.quit_requested = True
            elif event.type in (pygame.MOUSEBUTTONDOWN, pygame.FINGERDOWN):
                pos = (event.pos if hasattr(event, "pos")
                       else (int(event.x * self.width), int(event.y * self.height)))
                if self._in_estop_zone(pos):
                    if self.client.send({"cmd": "estop"}):
                        self.estop_requests += 1
                        logger.warning("kiosk: e-stop sent to the robot process")
                    else:
                        logger.error("kiosk: e-stop could not be delivered (%s)",
                                     self.client.last_error)

    def _in_estop_zone(self, pos: tuple[int, int]) -> bool:
        cx, cy, r = self.estop_geometry()
        return (pos[0] - cx) ** 2 + (pos[1] - cy) ** 2 <= r ** 2

    def estop_geometry(self) -> tuple[int, int, int]:
        return estop_circle(self.width, self.height)

    def _advance_face(self) -> None:
        now = time.monotonic()
        if self._view.face_state == "error":
            self.face.error()
        elif self._view.face_state == "warning":
            self.face.warning()
        elif self._view.face_state == "degraded":
            self.face.degraded()
        elif self._view.face_state == "listening":
            self.face.listening()
        elif self._view.face_state == "thinking":
            self.face.thinking()
        elif self._view.face_state == "speaking":
            self.face.speaking()
        elif self._view.face_state == "booting":
            self.face.set_state(FaceState.BOOTING)
        else:
            self.face.idle()
        if now >= self._next_blink:
            self._blink_until = now + 0.14
            self._next_blink = now + random.uniform(2.4, 5.6)
        self.face.update(self.tick_s)

    @property
    def _eyes_closed(self) -> bool:
        return time.monotonic() < self._blink_until

    # -- drawing ---------------------------------------------------------- #

    def _draw(self) -> None:
        pygame = self.pg
        screen = self.screen
        view = self._view
        screen.fill((11, 16, 32))
        self._draw_header(view)
        self._draw_face(view)
        self._draw_transcript(view)
        self._draw_rows(view)
        self._draw_metrics(view)
        self._draw_estop()
        pygame.display.flip()

    def _fit(self, text: str, font: Any, max_px: int) -> str:
        """Clip to the panel instead of running off it.

        A truncated reason is still honest; one cut by the screen edge reads as
        a broken instrument, which is worse than a long word ending in dots.
        """
        if max_px <= 0 or font.size(text)[0] <= max_px:
            return text
        while text and font.size(text + "...")[0] > max_px:
            text = text[:-1]
        return text.rstrip() + "..."

    def _draw_header(self, view: KioskView) -> None:
        title = self.font(40).render(DISPLAY_NAME, True, (232, 238, 252))
        sub = self.font(20).render(SUBTITLE, True, (150, 160, 180))
        self.screen.blit(title, (28, 16))
        self.screen.blit(sub, (30, 62))
        colour = {"good": (46, 204, 113), "warn": (240, 178, 52),
                  "bad": (231, 76, 60)}.get(view.banner_color, (150, 160, 180))
        headline = self._fit(view.headline, self.font(30), int(self.width * 0.5))
        state = self.font(30).render(headline, True, colour)
        self.screen.blit(state, (self.width - state.get_width() - 28, 20))
        banner = self.font(18).render(
            self._fit(view.banner, self.font(18), self.width - 56), True, (200, 208, 226))
        self.screen.blit(banner, (28, 92))

    def _draw_face(self, view: KioskView) -> None:
        pygame = self.pg
        colour = FACE_COLORS.get(view.face_state, (120, 200, 255))
        cx = int(self.width * 0.24)
        cy = int(self.height * 0.52)
        scale = min(self.width * 0.22, self.height * 0.34)
        eye_dx, eye_dy = scale * 0.42, scale * 0.18
        for sign in (-1, 1):
            ex, ey = cx + sign * eye_dx, cy - eye_dy
            if self._eyes_closed or view.face_state == "booting":
                pygame.draw.line(self.screen, colour, (ex - scale * 0.22, ey),
                                 (ex + scale * 0.22, ey), 6)
            else:
                pygame.draw.ellipse(self.screen, colour,
                                    (ex - scale * 0.2, ey - scale * 0.16,
                                     scale * 0.4, scale * 0.32))
        mouth_open = float(self.face.expression.mouth_open)
        if view.face_state in ("smiling", "task_complete"):
            rect = pygame.Rect(int(cx - scale * 0.4), int(cy + scale * 0.1),
                               int(scale * 0.8), int(scale * 0.4))
            pygame.draw.arc(self.screen, colour, rect, 3.4, 6.0, 6)
        elif view.face_state in ("warning", "error", "degraded"):
            rect = pygame.Rect(int(cx - scale * 0.35), int(cy + scale * 0.28),
                               int(scale * 0.7), int(scale * 0.3))
            pygame.draw.arc(self.screen, colour, rect, 0.3, 2.8, 6)
        elif mouth_open > 0.05:
            h = max(6, int(scale * 0.34 * mouth_open))
            pygame.draw.ellipse(self.screen, colour,
                                (cx - scale * 0.22, cy + scale * 0.16, scale * 0.44, h))
        else:
            pygame.draw.line(self.screen, colour, (cx - scale * 0.3, cy + scale * 0.24),
                             (cx + scale * 0.3, cy + scale * 0.24), 6)
        label = self.font(18).render(view.face_state.upper(), True, (150, 160, 180))
        self.screen.blit(label, (cx - label.get_width() // 2, int(cy + scale * 0.55)))

    def _draw_transcript(self, view: KioskView) -> None:
        """The words of the last voice turn, in the gap under the face.

        The 3.5 mm jack is the only sink on this board, so an answer with
        nothing plugged into it exists only in the log. Showing the question
        also shows that the microphone heard the operator at all.
        """
        if not view.last_heard:
            return
        font = self.font(18)
        max_px = int(self.width * 0.44) - 40
        top = int(self.height * 0.72)
        answered = bool(view.last_spoken)
        lines = [
            (f"heard   {view.last_heard}", (120, 200, 255)),
            (f"answer  {view.last_spoken if answered else 'no answer came'}",
             (46, 204, 113) if answered else (240, 178, 52)),
        ]
        for index, (text, colour) in enumerate(lines):
            self.screen.blit(font.render(self._fit(text, font, max_px), True, colour),
                             (28, top + index * 28))

    def _draw_rows(self, view: KioskView) -> None:
        pygame = self.pg
        left = int(self.width * 0.46)
        name_font = self.font(24)
        detail_font = self.font(15)
        bands = row_geometry(self.width, self.height, len(view.rows))
        for (y, text_left, band_top), row in zip(bands, view.rows, strict=True):
            colour = STATUS_COLORS.get(row.status, (150, 160, 180))
            glyph = STATUS_GLYPHS.get(row.status, "?")
            pygame.draw.circle(self.screen, colour, (left + 12, y + 14), 11, 2)
            self.screen.blit(name_font.render(glyph, True, colour), (left + 6, y + 2))
            self.screen.blit(name_font.render(row.name, True, (232, 238, 252)),
                             (left + 34, y))
            detail = row.detail
            if row.simulated and row.status != "simulated":
                detail = f"SIMULATED  {detail}"
            max_px = row_text_px(width=self.width, height=self.height,
                                 text_left=text_left, band_top=band_top,
                                 band_bottom=band_top + detail_font.get_height())
            text = self._fit(row.status.upper() + "  " + detail, detail_font, max_px)
            self.screen.blit(detail_font.render(text, True, (176, 188, 210)),
                             (text_left, band_top))

    def _draw_metrics(self, view: KioskView) -> None:
        metrics = view.metrics or {}
        sonar = metrics.get("sonar_cm") or {}
        lines = []
        if sonar:
            lines.append("sonar " + " ".join(
                f"{k.replace('front_', 'f').replace('rear', 'r')}="
                f"{v if v is None else f'{v:.0f}'}" for k, v in sorted(sonar.items())))
        if metrics.get("battery_mv") is not None:
            # "advisory" is not a softening: it says the gate does not veto on
            # this number, which is exactly what the operator needs to know
            # when the reading itself is implausible.
            tag = "" if metrics.get("battery_protected", True) else ", advisory"
            lines.append(f"battery {metrics['battery_mv']} mV "
                         f"({metrics.get('battery_health', '?')}{tag})")
        port = metrics.get("esp32_port")
        if port:
            lines.append(f"link {port} flags={','.join(metrics.get('esp32_flag_names') or ['-'])}")
        font = self.font(16)
        for index, line in enumerate(lines[:4]):
            self.screen.blit(font.render(self._fit(line, font, int(self.width * 0.44) - 40),
                                         True, (150, 160, 180)),
                             (28, int(self.height * 0.82) + index * 20))

    def _draw_estop(self) -> None:
        pygame = self.pg
        cx, cy, r = self.estop_geometry()
        pygame.draw.circle(self.screen, (150, 30, 30), (cx, cy), r)
        pygame.draw.circle(self.screen, (231, 76, 60), (cx, cy), r - 5)
        font = self.font(18)
        text = font.render("E-STOP", True, (255, 255, 255))
        self.screen.blit(text, (cx - text.get_width() // 2, cy - text.get_height() // 2))


__all__ = ["ComponentRow", "KioskView", "PygameKiosk", "estop_box", "format_snapshot",
           "row_geometry", "row_text_px"]

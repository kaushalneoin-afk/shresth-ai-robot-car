"""Touchscreen kiosk: SHRESTH AI's face, with the machine's truth behind it.

The screen is face-first by design, and the figure dominates: the bust fills
the panel - head and shoulders at roughly two thirds of its height - and the
UI is laid *around* it, never over his face. What the operator sees on the
normal screen is the animated portrait, a small logo top-left, one compact
glass bar with link/address/clock top-right, the greeting in a translucent
bubble beside the head, and a slim nav strip across the bottom that crosses
the torso only. The pre-flight checklist and the device detail (mode,
battery, sonar, ESP32 link) live behind one press: the `Show Info` glass
panel, whose rows are the same `KioskView.from_snapshot` data the old
full-screen board painted - so nothing is softer here than it was before.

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
from pathlib import Path
from typing import Any

import numpy as np

from app.branding import DISPLAY_NAME, FACE_LINE, SUBTITLE, TAGLINE
from app.ui.face import AnimatedFace, FaceState
from app.ui.glass import GLASS_BORDER, GLASS_FILL, PANEL_FILL, VEIL_FILL, Glass
from app.ui.portrait import Portrait, PortraitOptions, envelope_at, load_bust, load_rig
from app.ui.preflight import COMPONENTS
from app.ui.status import StatusClient

logger = logging.getLogger("robot.ui.kiosk")

# The asset directory is resolved from this file, not from the process cwd: the
# kiosk service starts with `/` as its working directory, so a relative default
# would look for the face at the root of the filesystem.
REPO_ROOT = Path(__file__).resolve().parents[2]
ASSET_DIR = REPO_ROOT / "assets" / "face"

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
# The greeting is the only copy on the normal screen, so each state gets a line
# that says what the robot is doing rather than a mood.
GREETING = {
    "booting": ("Booting", "Systems are still coming up"),
    "initializing": ("Booting", "Systems are still coming up"),
    "idle": ("Hello!", "How can I help you today?"),
    "listening": ("Listening", "Waiting for a question"),
    "thinking": ("Thinking", "Working on your request"),
    "speaking": ("Speaking", "Answering now"),
    "smiling": ("Hello!", "How can I help you today?"),
    "task_complete": ("Done", "Task finished"),
    "clarification_needed": ("Which one?", "Say it again and I will follow"),
    "degraded": ("Partly ready", "Some systems are degraded"),
    "warning": ("Check me", "A system is not reporting"),
    "error": ("Stopped", "E-stop or fault active"),
}
INK = (232, 238, 252)
INK_DIM = (150, 164, 190)
CYAN = (108, 214, 255)
BANNER_COLORS = {"good": (46, 204, 113), "warn": (240, 178, 52), "bad": (231, 76, 60)}
# The figure is the subject, and the figure is the head. The warp texture is
# head-and-neck; his shoulders ride behind it as a flat plate cut from the same
# photograph (`portrait.BustPlate`), so this factor is the head texture's height
# as a fraction of the panel and the plate is placed from it, never tuned twice.
# At 0.943 on a 1024x600 panel the head proper - crown to chin, both measured off
# the rig - is 437 px, i.e. 73% of the panel height, and the shoulders fill what
# is left. Nothing here shrinks the face to make room for a panel; panels move.
PORTRAIT_HEIGHT_FACTOR = 0.943
PORTRAIT_TOP_FACTOR = 0.0
# Where the head sits inside its own 500x755 texture, from the rig's landmarks:
# crown y=28, chin y=610, and the widest head row (y=179, through the hair) is
# 425 px across.
HEAD_CHIN_RATIO = 610.0 / 755.0
HEAD_WIDTH_RATIO = 425.0 / 500.0
# The listening/speaking meter hangs just under the chin, on the collar: clear of
# the face, above the nav bar.
CHIN_FACTOR = PORTRAIT_TOP_FACTOR + HEAD_CHIN_RATIO * PORTRAIT_HEIGHT_FACTOR
# The displacement field is sampled every Nth output pixel and interpolated, so N
# trades skin geometry for frame time. Measured on the Pi at 375x566, 85 C under
# full load: a talking frame is 45 ms at N=2 and 42 ms at N=3, and an idle one
# drops from 31.6 ms to 24.8 ms - the difference between the face and the rest of
# the service fitting in one core. The eyes are drawn exactly at any N, so the
# lids and the gaze keep their sharpness; only the cheeks give a third of a pixel.
PORTRAIT_FIELD_SUB = 3

# The most wall time one frame is allowed to claim for the animation clock. The
# status feed pushes twice a second; a frame that waits for it is not a slow frame,
# it is a stall, and paying a stall out of the blink clock makes the face lurch.
ANIMATION_DT_MAX_S = 0.25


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
    # The address the robot answers on, and the clip its speaker is playing.
    # Both are published by the robot process; neither is ever invented here.
    address: str = ""
    speech: dict[str, Any] | None = None
    # Where the robot's eye system put its subject, normalised to that frame. This
    # is the only thing the animated eyes are allowed to look at: nobody is reported
    # as None, never as a position this screen made up.
    person: tuple[float, float] | None = None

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
        fresh = connected and age <= 10.0
        if not fresh:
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
        # A feed that stopped being refreshed is not a sound still in the air, so
        # the clip goes with it: the jaw must not keep working over a silent room.
        payload = snapshot.get("speech") if fresh else None
        speech = payload if isinstance(payload, dict) else None
        raw_person = snapshot.get("person") if fresh else None
        person = ((float(raw_person[0]), float(raw_person[1]))
                  if isinstance(raw_person, (list, tuple)) and len(raw_person) == 2
                  else None)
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
            address=str(snapshot.get("address", "") or ""),
            speech=speech,
            person=person,
        )

    def format_text(self) -> str:
        """Terminal rendering of the same model, for `--text` on a host with no display."""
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
        if self.address:
            lines.append(f"      address  {self.address}")
        return "\n".join(lines)


def format_snapshot(snapshot: dict[str, Any] | None) -> str:
    """The terminal frame for `shresth-start-full.py --text`, no display needed.

    The launcher's documented fallback builds the very same view the panel
    draws, so a host with only a console still reports the machine's real
    verdict rather than a second, independently worded one.
    """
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
    # 0.10 of the panel height, not 0.115: the drive row is the eighth verdict the
    # operator has to be able to read, and at the old pitch the bottom one fell off
    # a 1024x600 screen. `test_the_last_row_stays_on_the_panel` holds the line.
    row_h = int(height * 0.10)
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


def portrait_rect(width: int, height: int,
                  asset_size: tuple[int, int]) -> tuple[int, int, int, int]:
    """Where the figure goes: centred, and sized off the panel height.

    The asset is a bust - head, neck and shoulders - so its own aspect ratio
    has to survive or the face gets wide or narrow as the panel changes. At
    the current factors the figure is taller than the panel and bleeds off
    the bottom edge on purpose; that is what keeps the head dominant.
    """
    asset_w, asset_h = max(1, int(asset_size[0])), max(1, int(asset_size[1]))
    out_h = max(1, int(round(height * PORTRAIT_HEIGHT_FACTOR)))
    out_w = max(1, int(round(out_h * asset_w / asset_h)))
    return (width // 2 - out_w // 2, int(height * PORTRAIT_TOP_FACTOR), out_w, out_h)


def head_band(width: int, height: int,
              asset_size: tuple[int, int]) -> tuple[int, int, int]:
    """Left x, right x and chin y of the head proper inside the crop.

    UI is placed against the head, not against the crop: the greeting bubble
    and the nav bar may share the frame with his shoulders, but nothing from
    the normal screen may sit on his face.
    """
    left, top, w, h = portrait_rect(width, height, asset_size)
    inset = int(w * (1.0 - HEAD_WIDTH_RATIO) / 2.0)
    chin = top + int(h * HEAD_CHIN_RATIO)
    return left + inset, left + w - inset, chin


def bust_rect(width: int, height: int, asset_size: tuple[int, int],
              head_crop: tuple[float, ...], bust_src: tuple[float, ...]
              ) -> tuple[int, int, int, int]:
    """His shoulders: the static plate placed by the head, never by itself.

    Both rectangles come out of the same reference photograph, so the plate's
    position is the head's own source-to-panel scale applied to the plate's
    source rectangle. That is the whole contract: change the face size and the
    collar follows, and the neck keeps meeting it. There is no second factor
    here to tune, and therefore no second thing to get wrong.
    """
    left, top, out_w, out_h = portrait_rect(width, height, asset_size)
    scale = out_h / max(1.0, float(head_crop[3]) - float(head_crop[1]))
    bx0, by0, bx1, by1 = (float(v) for v in bust_src)
    return (int(round(left + (bx0 - float(head_crop[0])) * scale)),
            int(round(top + (by0 - float(head_crop[1])) * scale)),
            max(1, int(round((bx1 - bx0) * scale))),
            max(1, int(round((by1 - by0) * scale))))


def greeting_rect(width: int, height: int) -> tuple[int, int, int, int]:
    """The greeting as a small bubble beside the head, not a card over it.

    Sized against the widest panel the head band allows: on 1024x600 with the
    bust crop the head starts at x~354 and this ends at 323, leaving the
    shoulders - not the face - to the bubble.
    """
    return (16, int(height * 0.34), int(width * 0.30), 112)


def info_panel_rect(width: int, height: int) -> tuple[int, int, int, int]:
    """The glass dashboard: the right-hand region the rows already live in.

    Its left edge is inside the row geometry's own margin, so every verdict and
    its glyph land on glass rather than half on glass and half on the face.
    """
    left = int(width * 0.44)
    top = 58
    return (left, top, width - left - 16, height - top - 8)


def footer_rect(width: int, height: int, *, info_open: bool) -> tuple[int, int, int, int]:
    """The slim bottom navigation bar: brand line and the Show Info toggle.

    It crosses the torso only - its top edge (height-46) starts well below the
    chin the bust crop puts at ~409 px on the panel - and it stops at the
    dashboard when the dashboard is up, because the lowest status row already
    lives there and two texts on one pixel is how a kiosk ends up unreadable.
    """
    top = height - 46
    if info_open:
        left_edge = int(width * 0.44) - 10
    else:
        left_edge = estop_box(width, height)[0] - 16
    return (16, top, max(80, left_edge - 16), 34)


def info_button_rect(width: int, height: int, *, info_open: bool) -> tuple[int, int, int, int]:
    """The Show Info toggle. It is always on top of what it toggles."""
    w, h = 130, 28
    if info_open:
        px, py, pw, _ph = info_panel_rect(width, height)
        return (px + pw - w - 16, py + 12, w, h)
    fx, fy, fw, fh = footer_rect(width, height, info_open=False)
    return (fx + fw - w - 14, fy + (fh - h) // 2, w, h)


class PygameKiosk:
    """Fullscreen renderer for `KioskView` (7-inch 1024x600 panel)."""

    def __init__(self, client: StatusClient, *, width: int = 1024, height: int = 600,
                 fullscreen: bool = True, tick_s: float = 1 / 30,
                 asset_dir: Any = None, portrait_options: PortraitOptions | None = None,
                 head_only: bool = False) -> None:
        import pygame  # imported lazily: tests and dev hosts may have no display

        self.pg = pygame
        self.client = client
        self.width, self.height = width, height
        self.fullscreen = fullscreen
        self.tick_s = tick_s
        self.glass = Glass(pygame)
        self.face = AnimatedFace()
        self._clock = pygame.time.Clock()
        self._blink_until = 0.0
        self._next_blink = time.monotonic() + random.uniform(2.0, 5.0)
        self._view = KioskView.from_snapshot(None)
        self._fonts: dict[int, Any] = {}
        self.estop_requests = 0
        self.quit_requested = False
        self._info_open = False
        self.asset_dir = Path(asset_dir) if asset_dir else ASSET_DIR
        self._portrait_options = portrait_options or PortraitOptions()
        self._head_only = head_only
        self.portrait: Portrait | None = None
        self.portrait_ms = 0.0
        # The blink/double tallies as of the last logged line, so the journal can
        # say what happened in that window instead of only what happened since boot.
        self._seen_blinks = 0
        self._seen_doubles = 0
        self._bust_surface: Any = None
        self.frame_ms = 0.0
        self._backdrop: Any = None
        self._pose: Any = None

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
        self._backdrop = None
        pygame.display.set_caption(DISPLAY_NAME)
        logger.info("kiosk display opened (%dx%d fullscreen=%s driver=%s)",
                    self.width, self.height, self.fullscreen,
                    os.environ.get("SDL_VIDEODRIVER", "auto"))
        if not self._head_only:
            self._open_portrait()

    def _open_portrait(self) -> None:
        """Build the mesh rig for this panel, or fall back and say so.

        The portrait is an asset on disk. If it is missing the panel still has to
        show the machine's state, so a failure here downgrades the face to the
        vector glyph and logs the reason - it never takes the screen down.
        """
        try:
            scale = (self.height * PORTRAIT_HEIGHT_FACTOR) / self._texture_height()
            rig = load_rig(self.asset_dir, out_scale=scale,
                           field_sub=PORTRAIT_FIELD_SUB)
            self.portrait = Portrait(rig, self._portrait_options)
            self._open_bust(rig)
            logger.info("portrait ready: %dx%d from %s (out_scale=%.3f field_sub=%d)",
                        rig.out_w, rig.out_h, self.asset_dir, scale, PORTRAIT_FIELD_SUB)
        except Exception as exc:  # noqa: BLE001 - a face that will not load is not fatal
            logger.warning("portrait unavailable (%s): falling back to the glyph face", exc)
            self.portrait = None
            self._bust_surface = None

    def _open_bust(self, rig: Any) -> None:
        """Scale his shoulders once, at the head's scale, and keep the surface.

        The plate never changes between frames - it is the one part of the figure
        that is not mesh - so it is resized here at open and only blitted per
        frame. On a Pi, a smoothscale of a 1200x190 plate inside the draw loop
        would cost more than the jacket is worth.
        """
        self._bust_surface = None
        plate = load_bust(self.asset_dir)
        if plate is None:
            return
        crop = tuple(plate.head_crop)
        left, top, width, height = bust_rect(self.width, self.height,
                                             (rig.out_w, rig.out_h), crop,
                                             plate.src_rect)
        surface = self._rgba_surface(np.asarray(plate.pixels, dtype=np.uint8))
        self._bust_surface = (self.pg.transform.smoothscale(surface, (width, height)),
                              (left, top))
        logger.info("bust plate: %dx%d at (%d,%d) from %s", width, height, left, top,
                    plate.src_rect)

    def _texture_height(self) -> float:
        from PIL import Image

        with Image.open(self.asset_dir / "shresth.face.png") as handle:
            return float(handle.height)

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
        logged = 0.0
        frames = 0
        total_ms = 0.0
        poll_ms = 0.0
        draw_ms = 0.0
        previous: dict[str, Any] | None = None
        last_frame_at = started
        try:
            while not self.quit_requested:
                now = time.monotonic()
                if max_s is not None and now - started > max_s:
                    return 0
                clock_dt = animation_dt_s(now - last_frame_at)
                last_frame_at = now
                frame_started = time.perf_counter()
                polled = self.client.poll(0.0)
                poll_ms += (time.perf_counter() - frame_started) * 1000.0
                snapshot = newest_snapshot(previous, polled)
                if polled is not None:
                    previous = polled
                self._view = KioskView.from_snapshot(snapshot,
                                                     client_error=self.client.last_error)
                self._handle_events()
                stage = time.perf_counter()
                self._advance_face(clock_dt)
                self._draw()
                draw_ms += (time.perf_counter() - stage) * 1000.0
                self._clock.tick(30)
                frame_ms = (time.perf_counter() - frame_started) * 1000.0
                total_ms += frame_ms
                frames += 1
                if now - logged > 5.0:
                    # Measured on the board it runs on: this is the only number
                    # that can answer "is the face smooth on the Pi", and the split
                    # says which stage costs the frame.
                    divisor = max(1, frames)
                    logger.info("kiosk frame mean %.1f ms over %d frames "
                                "(poll %.1f portrait %.1f draw %.1f) | %s",
                                total_ms / divisor, frames, poll_ms / divisor,
                                self.portrait_ms, draw_ms / divisor,
                                self._face_report())
                    logged = now
                    frames = 0
                    total_ms = 0.0
                    poll_ms = 0.0
                    draw_ms = 0.0
        finally:
            self.close()
        return 0

    def _face_report(self) -> str:
        """The animation clock's tally for this logging window, for the journal.

        It advances the window cursor, so the line reads as a count of what the
        face did in the last five seconds. The two eyelids print separately
        because that is the difference between a blink and a wink.
        """
        if self.portrait is None or self._pose is None:
            return "face: no rig yet"
        blinks, doubles = self.portrait.blinks, self.portrait.doubles
        report = face_report(blinks=blinks, doubles=doubles,
                             seen_blinks=self._seen_blinks,
                             seen_doubles=self._seen_doubles, pose=self._pose,
                             speaking=self._view.speech is not None)
        self._seen_blinks, self._seen_doubles = blinks, doubles
        return report

    def _handle_events(self) -> None:
        pygame = self.pg
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                self.quit_requested = True
            elif event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                self.quit_requested = True
            elif event.type == pygame.KEYDOWN and event.key == pygame.K_i:
                self._info_open = not self._info_open
            elif event.type in (pygame.MOUSEBUTTONDOWN, pygame.FINGERDOWN):
                pos = (event.pos if hasattr(event, "pos")
                       else (int(event.x * self.width), int(event.y * self.height)))
                # E-stop is tested first and wins: a tap that lands on both must
                # halt the robot, not open a panel.
                if self._in_estop_zone(pos):
                    if self.client.send({"cmd": "estop"}):
                        self.estop_requests += 1
                        logger.warning("kiosk: e-stop sent to the robot process")
                    else:
                        logger.error("kiosk: e-stop could not be delivered (%s)",
                                     self.client.last_error)
                elif _in_rect(info_button_rect(self.width, self.height,
                                               info_open=self._info_open), pos):
                    self._info_open = not self._info_open
                    logger.info("kiosk: dashboard %s", "shown" if self._info_open
                                else "hidden")

    def _in_estop_zone(self, pos: tuple[int, int]) -> bool:
        cx, cy, r = self.estop_geometry()
        return (pos[0] - cx) ** 2 + (pos[1] - cy) ** 2 <= r ** 2

    def estop_geometry(self) -> tuple[int, int, int]:
        return estop_circle(self.width, self.height)

    def _advance_face(self, dt_s: float | None = None) -> None:
        view = self._view
        dt = self.tick_s if dt_s is None else float(dt_s)
        if self.portrait is not None:
            self._pose = self.portrait.update(dt, state=view.face_state,
                                              speech=view.speech, look=view.person)
            return
        # Glyph fallback: the old two-line face, still driven by real state.
        if view.face_state == "error":
            self.face.error()
        elif view.face_state == "warning":
            self.face.warning()
        elif view.face_state == "degraded":
            self.face.degraded()
        elif view.face_state == "listening":
            self.face.listening()
        elif view.face_state == "thinking":
            self.face.thinking()
        elif view.face_state == "speaking":
            self.face.speaking()
        elif view.face_state == "booting":
            self.face.set_state(FaceState.BOOTING)
        else:
            self.face.idle()
        now = time.monotonic()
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
        screen.blit(self._background(), (0, 0))
        self._draw_bust()
        self._draw_portrait(view)
        self._draw_brand(view)
        self._draw_status_pill(view)
        self._draw_greeting(view)
        if self._info_open:
            self._draw_dashboard(view)
        self._draw_footer(view)
        self._draw_transcript(view)
        # Last, always, over everything: the halt control is never covered.
        self._draw_estop()
        pygame.display.flip()

    def _background(self) -> Any:
        """The room-glow backdrop, built once per display size.

        A gradient at 1024x600 is a 1.8 MB numpy pass, which is why it is a cached
        surface blitted per frame rather than something drawn inside the loop.
        """
        if self._backdrop is not None:
            return self._backdrop
        pg = self.pg
        w, h = self.width, self.height
        top = np.array([17, 27, 54], dtype=np.float32)
        bottom = np.array([6, 9, 20], dtype=np.float32)
        t = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None, None]
        grad = top[None, None, :] + (bottom - top)[None, None, :] * t
        grad = np.repeat(grad, w, axis=1)
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        # One cool bloom behind the head, so the silhouette reads against the
        # middle of the panel instead of floating on flat navy.
        r = np.hypot((xx - w * 0.5) / (w * 0.40), (yy - h * 0.42) / (h * 0.44))
        glow = np.clip(1.0 - r, 0.0, 1.0) ** 2.4
        grad += glow[..., None] * np.array([26, 74, 128], dtype=np.float32)[None, None, :]
        pixels = np.ascontiguousarray(np.clip(grad, 0.0, 255.0).astype(np.uint8))
        self._backdrop = pg.image.frombuffer(pixels, (w, h), "RGB").convert()
        return self._backdrop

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

    def _draw_bust(self) -> None:
        """His shoulders, behind the head: one cached blit, no per-frame maths.

        Drawn first so the warped neck lays over the collar and the seam between
        the two assets is hidden by the part of him that is on top.
        """
        if self._bust_surface is not None:
            surface, at = self._bust_surface
            self.screen.blit(surface, at)

    def _draw_portrait(self, view: KioskView) -> None:
        if self.portrait is None:
            self._draw_glyph_face(view)
            return
        started = time.perf_counter()
        pixels = self.portrait.render()
        self.portrait_ms = (time.perf_counter() - started) * 1000.0
        surface = self._rgba_surface(pixels)
        left, top, width, _height = portrait_rect(self.width, self.height,
                                                 (surface.get_width(), surface.get_height()))
        self.screen.blit(surface, (left, top))
        self._draw_level(view)

    def _rgba_surface(self, pixels: np.ndarray) -> Any:
        buf = np.ascontiguousarray(pixels, dtype=np.uint8)
        size = (buf.shape[1], buf.shape[0])
        return self.pg.image.frombuffer(buf, size, "RGBA").convert_alpha()

    def _draw_level(self, view: KioskView) -> None:
        """The listening/speaking indicator, just under the chin.

        With the bust bleeding off the bottom edge the old "portrait bottom +
        8" fell off the panel, so the meter is placed from the chin instead
        (`CHIN_FACTOR`): on the neck, above the nav bar, never on the face.

        While a clip is in flight this is the measured envelope, so the bar is
        an oscilloscope of the real answer rather than a decoration that
        pulses whatever the audio is doing.
        """
        cx = self.width // 2
        top = int(self.height * CHIN_FACTOR) + 8
        level = envelope_at(view.speech, now=time.time())
        dot = self.font(13)
        if view.face_state == "listening":
            phase = (time.monotonic() * 1.6) % 1.0
            for index in range(3):
                travel = abs(((phase + index * 0.22) % 1.0) - 0.5) * 2.0
                radius = int(3 + 3 * (1.0 - travel))
                self.pg.draw.circle(self.screen, CYAN, (cx - 22 + index * 22, top + 8), radius)
            return
        if level is None:
            return
        width = int(self.width * 0.26)
        bar = self.glass.panel(width, 12, radius=6, fill=(18, 32, 58, 190),
                               border=(90, 150, 210, 120))
        self.screen.blit(bar, (cx - width // 2, top + 2))
        filled = max(2, int(width * min(1.0, level)))
        self.pg.draw.rect(self.screen, CYAN,
                          (cx - width // 2 + 2, top + 4, filled - 2, 6), border_radius=3)
        label = dot.render("SPEAKING", True, INK_DIM)
        self.screen.blit(label, (cx - label.get_width() // 2, top + 18))

    def _draw_brand(self, view: KioskView) -> None:
        """The small logo block, top-left. It shares nothing with the head: the
        figure owns the middle of the panel and this stays in its corner."""
        title = self.font(24).render(DISPLAY_NAME, True, INK)
        self.screen.blit(title, (20, 12))
        sub = self.font(11).render(TAGLINE, True, CYAN)
        self.screen.blit(sub, (21, 42))
        head = self.font(16).render(self._fit(view.headline, self.font(16),
                                              int(self.width * 0.22)), True,
                                    BANNER_COLORS.get(view.banner_color, INK_DIM))
        self.screen.blit(head, (20 + title.get_width() + 14, 16))

    def _draw_status_pill(self, view: KioskView) -> None:
        """One compact glass bar top-right: link, address, clock. Nothing here
        is guessed: an unknown address reads as unknown, not as a placeholder.
        The battery is device detail and lives in the Show Info panel now."""
        segments: list[tuple[str, tuple[int, int, int]]] = [
            ("LINK " + ("LIVE" if view.connected else "NO STATUS"),
             (46, 204, 113) if view.connected else (231, 76, 60)),
            (view.address or "IP UNKNOWN", (200, 214, 240) if view.address else INK_DIM),
            (time.strftime("%H:%M"), (200, 214, 240)),
        ]
        font = self.font(17)
        rendered = [(font.render(text, True, colour), colour) for text, colour in segments]
        gap = 14
        width = sum(surface.get_width() for surface, _ in rendered) + gap * (len(rendered) - 1)
        height = font.get_height()
        box = (self.width - width - 44, 16, width + 28, height + 18)
        self.glass.draw(self.screen, box, radius=height, fill=GLASS_FILL,
                        border=GLASS_BORDER)
        x = box[0] + 14
        for surface, _colour in rendered:
            self.screen.blit(surface, (x, box[1] + 9))
            x += surface.get_width() + gap

    def _draw_greeting(self, view: KioskView) -> None:
        """The greeting bubble: the only copy on the normal screen, sitting to
        the left of the head rather than under a card over it."""
        left, top, width, height = greeting_rect(self.width, self.height)
        self.glass.draw(self.screen, (left, top, width, height), radius=18)
        title, hint = GREETING.get(view.face_state, GREETING["idle"])
        self.screen.blit(self.font(24).render(title, True, INK), (left + 18, top + 12))
        line = self.font(14).render(self._fit(hint, self.font(14), width - 36), True, INK_DIM)
        self.screen.blit(line, (left + 18, top + 44))
        if view.banner:
            # The banner is the machine's own verdict and it always reads in its
            # own colour: "SIMULATED BACKENDS" must not be dressed up as success.
            banner = self.font(13).render(
                self._fit(view.banner, self.font(13), width - 36), True,
                BANNER_COLORS.get(view.banner_color, INK_DIM))
            self.screen.blit(banner, (left + 18, top + 68))
        self.pg.draw.rect(self.screen, CYAN, (left + 18, top + height - 12,
                                              max(8, int(width * 0.30)), 3), border_radius=2)

    def _draw_footer(self, view: KioskView) -> None:
        """The slim nav strip across the bottom: brand line and the toggle."""
        left, top, width, height = footer_rect(self.width, self.height,
                                               info_open=self._info_open)
        self.glass.draw(self.screen, (left, top, width, height), radius=16)
        name = self.font(13).render(f"{DISPLAY_NAME} ROBOT", True, CYAN)
        self.screen.blit(name, (left + 16, top + 4))
        line = self.font(11).render(self._fit(FACE_LINE, self.font(11), width - 170),
                                    True, INK_DIM)
        self.screen.blit(line, (left + 16, top + 20))
        bx, by, bw, bh = info_button_rect(self.width, self.height,
                                          info_open=self._info_open)
        label = "HIDE INFO" if self._info_open else "SHOW INFO"
        self.glass.draw(self.screen, (bx, by, bw, bh), radius=9,
                        fill=(30, 66, 108, 210), border=(120, 200, 255, 150))
        text = self.font(13).render(label, True, INK)
        self.screen.blit(text, (bx + bw // 2 - text.get_width() // 2,
                                by + bh // 2 - text.get_height() // 2))

    def _draw_dashboard(self, view: KioskView) -> None:
        """The pre-flight truth, behind one press and nowhere else."""
        # The veil is what makes the panel read as glass over the face rather
        # than as a second screen: the portrait is still there, just behind it.
        self.screen.blit(self.glass.panel(self.width, self.height, radius=0,
                                          fill=VEIL_FILL, border=(0, 0, 0, 0)), (0, 0))
        left, top, width, height = info_panel_rect(self.width, self.height)
        self.glass.draw(self.screen, (left, top, width, height), radius=22,
                        fill=PANEL_FILL, border=(130, 190, 255, 120))
        title = self.font(20).render("SYSTEM STATUS", True, INK)
        self.screen.blit(title, (left + 22, top + 16))
        tag = f"{view.mode or 'unknown'}  |  {'SIMULATED' if view.simulated else 'REAL'}"
        tag_colour = (240, 178, 52) if view.simulated else (46, 204, 113)
        font = self.font(15)
        self.screen.blit(font.render(tag, True, tag_colour), (left + 24, top + 44))
        # Battery left the top bar with the rest of the device detail: on the
        # normal screen the figure owns this panel now.
        metrics = view.metrics or {}
        battery = metrics.get("battery_mv")
        health = str(metrics.get("battery_health", "") or "")
        battery_text = (f"{battery / 1000.0:.1f} V {health or 'unknown'}" if battery
                        else "battery unknown")
        battery_colour = ({"good": (46, 204, 113), "low": (231, 76, 60),
                           "suspicious": (240, 178, 52)}.get(health, (200, 214, 240))
                          if battery else INK_DIM)
        self.screen.blit(font.render(battery_text, True, battery_colour),
                         (left + 24 + font.size(tag)[0] + 16, top + 44))
        self._draw_summary(view, left + 24, top + 66, width - 48)
        self._draw_rows(view)

    def _draw_summary(self, view: KioskView, x: int, y: int, max_px: int) -> None:
        """Sonar and link on one line, inside the panel."""
        metrics = view.metrics or {}
        sonar = metrics.get("sonar_cm") or {}
        parts = []
        if sonar:
            parts.append("sonar " + " ".join(
                f"{k.replace('front_', 'f').replace('rear', 'r')}="
                f"{v if v is None else f'{v:.0f}'}" for k, v in sorted(sonar.items())))
        port = metrics.get("esp32_port")
        if port:
            flags = metrics.get("esp32_flag_names") or ["-"]
            parts.append(f"link {port} {'+'.join(flags)}")
        font = self.font(13)
        for index, line in enumerate(parts[:2]):
            self.screen.blit(font.render(self._fit(line, font, max_px), True, INK_DIM),
                             (x, y + index * 17))

    def _draw_transcript(self, view: KioskView) -> None:
        """The words of the last voice turn, on the torso under the chin.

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

    def _draw_estop(self) -> None:
        pygame = self.pg
        cx, cy, r = self.estop_geometry()
        pygame.draw.circle(self.screen, (150, 30, 30), (cx, cy), r)
        pygame.draw.circle(self.screen, (231, 76, 60), (cx, cy), r - 5)
        font = self.font(18)
        text = font.render("E-STOP", True, (255, 255, 255))
        self.screen.blit(text, (cx - text.get_width() // 2, cy - text.get_height() // 2))

    # -- glyph fallback ---------------------------------------------------- #

    def _draw_glyph_face(self, view: KioskView) -> None:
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
        label = self.font(18).render(view.face_state.upper(), True, INK_DIM)
        self.screen.blit(label, (cx - label.get_width() // 2, int(cy + scale * 0.55)))


def face_report(*, blinks: int, doubles: int, seen_blinks: int, seen_doubles: int,
                pose: Any, speaking: bool) -> str:
    """One line of what the animation clock actually did, for the journal.

    Section 7 of the animation brief asks for blinking, lip-sync and gaze to be
    proved, and a screenshot cannot prove any of them. This can: a blink the log
    counts is a blink that happened, and the two eyelids are printed apart
    because the difference between a blink and a wink lives in exactly that.
    """
    return (f"face +{blinks - seen_blinks} blinks "
            f"(+{doubles - seen_doubles} doubles) | "
            f"gaze {pose.gaze[0]:+.2f}/{pose.gaze[1]:+.2f} "
            f"lids {pose.blink_left:.2f}/{pose.blink_right:.2f} "
            f"jaw {pose.jaw:.2f} | {'speaking' if speaking else 'quiet'}")


def newest_snapshot(previous: dict[str, Any] | None,
                    polled: dict[str, Any] | None) -> dict[str, Any] | None:
    """The snapshot the screen shows this frame.

    A pass that received nothing new keeps the previous snapshot rather than
    dropping back to "waiting for the robot process". The robot pushes once every
    0.5 s while the face wants 30 frames a second, so almost every frame reads an
    empty socket, and treating that as a dead feed would both flicker the panel and
    freeze the mouth mid-answer. The view's own staleness gate still reports a feed
    that has really gone quiet, because the age is measured from the snapshot's
    timestamp, not from this frame.
    """
    return polled if polled is not None else previous


def animation_dt_s(elapsed_s: float) -> float:
    """How far the animation clock moves for a frame that took this long.

    Wall time, not one nominal tick: measured on the Pi, a frame that waits on the
    status socket lands every 500 ms, and a clock advanced by 1/30 s per frame then
    runs a blink at a fifteenth of real speed. Clamped because a stall (a model
    load, a page fault) is a stall, not a long frame, and the face must not be
    driven through three blinks to catch up.
    """
    return min(max(float(elapsed_s), 0.0), ANIMATION_DT_MAX_S)


def _in_rect(rect: tuple[int, int, int, int], pos: tuple[int, int]) -> bool:
    x, y, w, h = rect
    return x <= pos[0] < x + w and y <= pos[1] < y + h


__all__ = ["ComponentRow", "KioskView", "PygameKiosk", "animation_dt_s",
           "bust_rect", "estop_box", "face_report", "footer_rect",
           "format_snapshot", "greeting_rect", "head_band", "head_band",
           "info_button_rect", "info_panel_rect", "newest_snapshot",
           "portrait_rect", "row_geometry",
           "row_text_px"]

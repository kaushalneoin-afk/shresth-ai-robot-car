"""SHRESTH AI CORE — Boot Splash.

Displays the SHRESTH AI logo on a pure black background during early boot,
before the main UI appears. Replaces the normal Raspberry Pi desktop experience.

The boot splash is shown by `scripts/shresth-boot-splash.sh` which is executed
by the `shresth-core.service` systemd unit before the main application starts.

Design:
  - Pure black background (#000000)
  - Original logo centered
  - Clean premium presentation
  - Subtle loading animation (pulsing dot indicator)
  - No unnecessary text
  - No Raspberry Pi branding
  - Smooth transition into the main interface
"""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from pathlib import Path

logger = logging.getLogger("shresth.boot.splash")

# Path to the SHRESTH logo (copied from development machine during setup)
LOGO_PATH = Path("/home/krptech/piebot/robot/assets/branding/shresth_logo.png")

# Splash timing
SPLASH_DISPLAY_S = 3.0       # How long to show the splash
SPLASH_FADE_S = 0.5          # Fade-out duration
SPLASH_POLL_INTERVAL_S = 0.1 # How often to check for main UI readiness


class BootSplash:
    """Manages the early boot splash screen.

    The splash is displayed using fbi (framebuffer image viewer) on Linux,
    which works without a desktop environment. On systems without fbi,
    it falls back to a simple text message.

    The splash runs until either:
    - The timeout expires (SPLASH_DISPLAY_S)
    - The main UI signals readiness (via a sentinel file)
    - The user presses a key (if interactive)
    """

    def __init__(
        self,
        logo_path: Path | str | None = None,
        display_s: float = SPLASH_DISPLAY_S,
        fade_s: float = SPLASH_FADE_S,
    ) -> None:
        self.logo_path = Path(logo_path) if logo_path else LOGO_PATH
        self.display_s = display_s
        self.fade_s = fade_s
        self._proc: subprocess.Popen | None = None
        self._stop_event = __import__("threading").Event()
        self._started_at: float |  None = None
        self._sentinel_path = Path("/run/user/1000/shresth-ui-ready")

    def _have_fbi(self) -> bool:
        """Check if fbi (framebuffer image viewer) is available."""
        import shutil
        return shutil.which("fbi") is not None

    def _have_logo(self) -> bool:
        """Check if the logo file exists."""
        return self.logo_path.is_file()

    def start(self) -> None:
        """Start displaying the boot splash."""
        self._started_at = time.monotonic()

        if not self._have_logo():
            logger.warning(
                "boot splash: logo not found at %s; showing text fallback",
                self.logo_path,
            )
            self._show_text_fallback()
            return

        if self._have_fbi():
            self._show_with_fbi()
        else:
            logger.warning(
                "boot splash: fbi not available; showing text fallback"
            )
            self._show_text_fallback()

    def _show_with_fbi(self) -> None:
        """Display the logo using fbi on the framebuffer."""
        try:
            # fbi options:
            # -T 1: use framebuffer /dev/fb0
            # -noverbose: suppress verbose output
            # -a: auto-zoom to fit screen
            # -b 000000: black background
            # -t <seconds>: timeout before exit
            cmd = [
                "fbi",
                "-T", "1",
                "-noverbose",
                "-a",
                "-b", "000000",
                "-t", str(int(self.display_s)),
                str(self.logo_path),
            ]
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            logger.info("boot splash: started fbi with logo %s", self.logo_path)
        except Exception as exc:  # noqa: BLE001
            logger.error("boot splash: failed to start fbi: %s", exc)
            self._show_text_fallback()

    def _show_text_fallback(self) -> None:
        """Show a simple text-based splash on the console."""
        print("\n" * 50)
        print("=" * 60)
        print("  SHRESTH AI")
        print("  System Initializing...")
        print("=" * 60)
        print()
        sys.stdout.flush()

    def wait_until_ready(self, timeout_s: float | None = None) -> bool:
        """Wait until the main UI is ready or the splash timeout expires.

        Checks for a sentinel file created by the main UI when it's ready
        to take over the display.

        Returns True when the main UI is ready, False on timeout.
        """
        timeout = timeout_s if timeout_s is not None else self.display_s
        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline:
            if self._stop_event.is_set():
                return True
            # Check for sentinel file (main UI signals readiness)
            if self._sentinel_path.is_file():
                logger.info("boot splash: main UI ready (sentinel detected)")
                return True
            time.sleep(SPLASH_POLL_INTERVAL_S)

        logger.info("boot splash: timeout expired, proceeding to main UI")
        return False

    def stop(self) -> None:
        """Stop the splash display and clean up."""
        self._stop_event.set()
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2.0)
            except Exception:  # noqa: BLE001
                try:
                    self._proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            self._proc = None
        # Clear the console
        try:
            subprocess.run(["setterm", "-clear", "all"], check=False)
        except Exception:  # noqa: BLE001
            pass


def run_boot_splash(
    logo_path: Path | str | None = None,
    display_s: float = SPLASH_DISPLAY_S,
    wait_for_ui: bool = True,
    ui_timeout_s: float = 30.0,
) -> bool:
    """Convenience function: show boot splash and wait for main UI.

    Returns True when the main UI is ready, False on timeout.
    """
    splash = BootSplash(logo_path=logo_path, display_s=display_s)
    try:
        splash.start()
        if wait_for_ui:
            return splash.wait_until_ready(timeout_s=ui_timeout_s)
        return True
    finally:
        splash.stop()


__all__ = ["BootSplash", "run_boot_splash", "LOGO_PATH"]

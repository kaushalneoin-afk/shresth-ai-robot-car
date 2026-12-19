"""SHRESTH AI Boot Splash - CLI entry point.

Run with: python3 -m app.boot.splash --logo <path> --display <seconds>
"""

from __future__ import annotations

import argparse
import sys

from app.boot.splash import LOGO_PATH, SPLASH_DISPLAY_S, run_boot_splash


def main() -> int:
    parser = argparse.ArgumentParser(description="SHRESTH AI Boot Splash")
    parser.add_argument(
        "--logo",
        type=str,
        default=str(LOGO_PATH),
        help="Path to the SHRESTH logo image",
    )
    parser.add_argument(
        "--display",
        type=float,
        default=SPLASH_DISPLAY_S,
        help="Seconds to display the splash",
    )
    parser.add_argument(
        "--no-wait",
        action="store_true",
        help="Do not wait for main UI readiness",
    )
    parser.add_argument(
        "--ui-timeout",
        type=float,
        default=30.0,
        help="Seconds to wait for main UI readiness",
    )
    args = parser.parse_args()

    success = run_boot_splash(
        logo_path=args.logo,
        display_s=args.display,
        wait_for_ui=not args.no_wait,
        ui_timeout_s=args.ui_timeout,
    )
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())

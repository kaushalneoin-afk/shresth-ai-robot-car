"""SHRESTH AI branding and identity.

This module defines the robot's brand identity for consistent use across
UI, logging, documentation, and system interfaces.
"""

from __future__ import annotations

ROBOT_NAME = "SHRESTH AI"
ROBOT_BRAND = "SHRESTH AI"
ROBOT_TAGLINE = "AI-powered by NKSTECH"
ROBOT_VENDOR = "NKSTECH"

# Display names
DISPLAY_NAME = ROBOT_NAME
SUBTITLE = ROBOT_TAGLINE
# The screen's own two lines. These are the brand as it is presented on the
# panel, kept separate from SUBTITLE because that one is what the logs and the
# terminal view already print.
TAGLINE = "Smart Robot \u2022 Smarter Tomorrow"
FACE_LINE = "INNOVATION \u2022 INTELLIGENCE \u2022 YOU"

# Version info
BRAND_ID = "shresth-ai"

__all__ = [
    "ROBOT_NAME",
    "ROBOT_BRAND",
    "ROBOT_TAGLINE",
    "ROBOT_VENDOR",
    "DISPLAY_NAME",
    "SUBTITLE",
    "TAGLINE",
    "FACE_LINE",
    "BRAND_ID",
]

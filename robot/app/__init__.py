"""PieBot Python package.

Package rule: `app` always imports cleanly without optional hardware
dependencies. Hardware backends and optional libraries are imported lazily.
"""

from app.version import __version__

__all__ = ["__version__"]

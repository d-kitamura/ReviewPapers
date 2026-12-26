"""Reusable PDF commenting components."""

from pathlib import Path

# Keep the app version independent of the .rps format and TeX cache versions.
__version__ = "0.1.10"
APP_NAME = "ReviewPapers"
APP_TITLE = f"{APP_NAME} v{__version__}"
APP_ICON = Path(__file__).with_name(f"{APP_NAME}.ico")

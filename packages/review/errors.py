"""Only application-authored validation messages may pass through to dialogs."""

import errno


class UserError(ValueError):
    """An actionable message without private paths or library diagnostics."""


def space_error(error: Exception | str) -> bool:
    # MuPDF can wrap errno in a native exception while writing a PDF.
    return (getattr(error, "errno", None) == errno.ENOSPC
            or getattr(error, "winerror", None) in (39, 112)
            or any(part in str(error).lower() for part in
                   ("no space left on device", "os error 112", "os error 28",
                    "disk full", "ディスクの空き領域", "空き容量が不足")))

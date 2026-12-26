"""Start a single-document ReviewPapers session."""

import tkinter as tk

from packages.review.app import ReviewApp, ensure_dpi_awareness


def main() -> None:
    ensure_dpi_awareness()
    root = tk.Tk()
    ReviewApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()

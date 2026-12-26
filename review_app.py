"""Start a single-document ReviewPapers session."""

import tkinter as tk

from packages.review.app import ReviewApp, configure_windows


def main() -> None:
    configure_windows()
    root = tk.Tk()
    ReviewApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()

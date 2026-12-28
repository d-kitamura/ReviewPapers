"""Start a single-document ReviewPapers session."""

from multiprocessing import freeze_support


def main() -> None:
    import tkinter as tk

    from packages.review.app import ReviewApp, configure_windows
    from packages.review.recovery import local_folder

    configure_windows()
    root = tk.Tk()
    app = ReviewApp(root, recovery_folder=local_folder())
    root.after_idle(app.offer_recovery)
    root.mainloop()


if __name__ == "__main__":
    # A frozen worker starts this same EXE. Dispatch it before importing Tk.
    freeze_support()
    main()

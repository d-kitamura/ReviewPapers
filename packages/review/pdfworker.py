"""Run GUI background PDF jobs on a fresh process's main thread.

Only application-owned callables and plain data go through multiprocessing.
Never deserialize a file as an IPC message or send Tk / MuPDF handles.
"""

from __future__ import annotations

import errno
import multiprocessing as mp
import threading
import time

from packages.review.cancellation import ExportCancelled, ExportControl, checkpoint, current_export
from packages.review.errors import UserError, space_error
from packages.review.winjob import process_tree


class WorkerError(UserError):
    """An execution failure, not a corrupt backup or approval to overwrite."""


_FAILED = "PDF処理が途中で終了しました。もう一度お試しください。"
_SPAWN = mp.get_context("spawn")


def _execute(sender, stop, operation, args, report_progress):
    """Child entry point. No GUI callbacks, destination replacement or locks."""
    def report(event):
        sender.send(("progress", event))

    with sender:
        # Do not start a compiler before the parent can contain its lifetime.
        if sender.recv_bytes() != b"start":
            return
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("A PDF job must run on the child's main thread")
        try:
            with ExportControl(stop).active():
                options = {"progress": report} if report_progress else {}
                result = operation(*args, **options)
                checkpoint()
        except (ExportCancelled, ValueError, OSError, MemoryError) as error:
            # Keep validation and OS errors recognizable by the parent dialogs.
            sender.send(("error", error))
        except Exception as error:
            # Native exceptions can hold non-serializable pointers. Do not
            # expose their diagnostics or mistake them for invalid input.
            safe = OSError(errno.ENOSPC, "disk full") if space_error(error) else WorkerError(_FAILED)
            sender.send(("error", safe))
        else:
            sender.send(("result", result))


def _receive(process, receiver, stop, progress):
    control = current_export.get()
    deadline = None
    while True:
        if control and control.cancelled:
            if deadline is None:
                # Let Tectonic's communicate loop kill and reap the compiler.
                stop.set()
                deadline = time.monotonic() + 4
            elif time.monotonic() >= deadline:
                raise ExportCancelled
        try:
            # Windows can report a broken pipe from poll() as well as recv().
            if not receiver.poll(.04):
                if not process.is_alive() and not receiver.poll():
                    break
                continue
            kind, value = receiver.recv()
        except (EOFError, OSError):
            break
        if kind == "progress":
            progress(value)
            continue
        # A crash in native cleanup after sending the result is still a
        # failure. The caller may only commit after a clean process exit.
        process.join(5)
        checkpoint()
        if process.exitcode != 0:
            break
        if kind == "error":
            raise value
        if kind == "result":
            return value
        break
    checkpoint()
    raise WorkerError(_FAILED)


def run(operation, *args, progress=None):
    """Use one process per background job, including all phases of an export.

    A synchronous library caller on the main thread already has exclusive
    access to MuPDF. Never fall back to running it on a GUI worker thread.
    """
    checkpoint()
    if threading.current_thread() is threading.main_thread():
        return operation(*args) if progress is None else operation(*args, progress=progress)

    receiver, sender = _SPAWN.Pipe()
    with receiver, sender:
        stop = _SPAWN.Event()
        process = _SPAWN.Process(target=_execute, name="ReviewPapers-PDF",
                                 args=(sender, stop, operation, args, progress is not None))
        try:
            try:
                process.start()
            except (OSError, RuntimeError) as error:
                raise WorkerError("PDF処理を起動できません。アプリを再起動してお試しください。") from error
            sender.close()  # No parent writer left to mask EOF on a crash.
            with process_tree(process):
                try:
                    receiver.send_bytes(b"start")
                except OSError as error:
                    raise WorkerError(_FAILED) from error
                return _receive(process, receiver, stop, progress)
        finally:
            if process.pid is not None:
                if process.is_alive():
                    process.kill()
                process.join()
            process.close()

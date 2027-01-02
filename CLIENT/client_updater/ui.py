"""Progress window for the frozen updater (tkinter only, stdlib).

The worker thread runs updater.run_update(); the GUI thread drains a queue of
progress events (phase, done, total, current, detail). If tkinter or a display
is unavailable, run_headless() runs the same flow with console prints and a log
file - the update logic itself never depends on the UI.
"""

import os
import queue
import threading

PHASE_LABELS = {
    "checking": "Checking the SERVER...",
    "green_light": "SERVER approved the update",
    "wiping": "Removing old files...",
    "downloading": "Downloading new files...",
    "verifying": "Verifying the download...",
    "done": "Update complete",
    "failed": "Update failed",
}


def _log_line(root: str, message: str) -> None:
    try:
        log_dir = os.path.join(root, ".temp", "update")
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "updater.log"), "a", encoding="utf-8") as f:
            f.write(message + "\n")
    except OSError:
        pass


def _console_progress_factory(root: str):
    def report(phase, done=0, total=0, current="", detail=""):
        text = f"[UPDATER] {PHASE_LABELS.get(phase, phase)}"
        if total:
            text += f" {done}/{total}"
        if current:
            text += f" - {current}"
        if detail and phase in ("checking", "green_light", "verifying"):
            text += f" ({detail})"
        print(text)
        _log_line(root, text)
    return report


def run_headless(root: str, run_fn) -> int:
    """Console+log fallback when no GUI is available. Returns the exit code."""
    from .updater import UpToDate, UpdateError
    try:
        run_fn(root, log=print, progress=_console_progress_factory(root))
        print("[UPDATER] Update complete.")
        return 0
    except UpToDate:
        print("[UPDATER] Already up to date - no update needed.")
        return 0
    except UpdateError as e:
        print(f"[UPDATER] Update FAILED: {e}")
        _log_line(root, f"Update FAILED: {e}")
        return 1
    except Exception as e:  # noqa: BLE001
        print(f"[UPDATER] Update FAILED unexpectedly: {type(e).__name__}: {e}")
        _log_line(root, f"Update FAILED unexpectedly: {type(e).__name__}: {e}")
        return 1


def _run_gui(root: str, run_fn, started: dict | None = None) -> int:
    import tkinter as tk
    from tkinter import ttk

    from .updater import UpToDate, UpdateError

    events: queue.Queue = queue.Queue()
    result = {"code": 1}

    def progress(phase, done=0, total=0, current="", detail=""):
        events.put(("progress", phase, done, total, current, detail))

    def worker():
        try:
            run_fn(root, log=lambda *a, **k: None, progress=progress)
            events.put(("done", 0))
        except UpToDate:
            events.put(("uptodate", 0))
        except UpdateError as e:
            events.put(("failed", str(e)))
        except Exception as e:  # noqa: BLE001
            events.put(("failed", f"{type(e).__name__}: {e}"))

    root_win = tk.Tk()
    root_win.title("COOLEMS Client Update")
    root_win.geometry("560x240")
    root_win.resizable(False, False)

    status_var = tk.StringVar(value="Starting update...")
    detail_var = tk.StringVar(value="")
    bar = ttk.Progressbar(root_win, orient="horizontal", length=480, mode="determinate")
    bar.pack(pady=(24, 12), padx=24, fill="x")
    tk.Label(root_win, textvariable=status_var, anchor="w").pack(fill="x", padx=24)
    tk.Label(root_win, textvariable=detail_var, anchor="w", fg="#666666").pack(fill="x", padx=24)

    def finish(code: int, message: str, ok: bool) -> None:
        result["code"] = code
        status_var.set(message)
        bar.stop()
        if ok:
            bar["value"] = 100
            # Success: start the new client without waiting for a click.
            root_win.after(1500, root_win.destroy)
            return
        close_btn = tk.Button(root_win, text="Close", command=root_win.destroy)
        close_btn.pack(pady=16)
        close_btn.focus_set()

    def pump():
        try:
            while True:
                item = events.get_nowait()
                if item[0] == "progress":
                    _, phase, done, total, current, detail = item
                    status_var.set(PHASE_LABELS.get(phase, phase))
                    if total:
                        bar["maximum"] = total
                        bar["value"] = done
                    else:
                        bar["maximum"] = 100
                        bar["value"] = 50
                    text = current or detail
                    if text:
                        detail_var.set(text)
                elif item[0] == "done":
                    finish(0, "Update complete - starting the new client...", True)
                    return
                elif item[0] == "uptodate":
                    finish(0, "Already up to date - starting the client...", True)
                    return
                elif item[0] == "failed":
                    finish(1, f"Update failed: {item[1]}\n"
                              "pending.json is kept - the next start will retry.", False)
                    return
        except queue.Empty:
            pass
        root_win.after(100, pump)

    if started is not None:
        started["worker"] = True
    threading.Thread(target=worker, daemon=True).start()
    pump()
    root_win.mainloop()
    return result["code"]


def run_with_ui(root: str, run_fn) -> int:
    """GUI when tkinter + a display work, console fallback otherwise.

    The headless fallback only runs when the GUI never started a worker
    (tkinter import or Tk() creation failed). If _run_gui raised after the
    worker thread already started, the update is already running - re-running
    it headless would wipe and pull twice concurrently.
    """
    try:
        import tkinter  # noqa: F401
    except Exception:
        return run_headless(root, run_fn)
    started = {"worker": False}
    try:
        return _run_gui(root, run_fn, started)
    except Exception:
        if started["worker"]:
            raise
        return run_headless(root, run_fn)

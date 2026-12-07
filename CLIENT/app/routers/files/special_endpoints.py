"""Special file endpoints (complex operations: zip download, folder open, file execution)."""

import asyncio
import os
import sys
import tempfile
from typing import Dict
from fastapi import APIRouter, Query, HTTPException

from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from .middleware import _safe_relative_path, _get_working_root_dir, logger

from app.keys import is_subprocess_allowed  # SERVER-delivered subprocess limitation gate (2026-10-01)


def _build_zip_spool(paths, working_root_dir):
    """Compress `paths` into a system-temp spool file; return its path.

    FIX (2026-08-27): the archive used to be built entirely in an io.BytesIO before
    streaming, so peak RAM equalled the full compressed size of everything under
    `paths` (models/logs can be GBs). Spooling to a temp file keeps memory flat and
    lets FileResponse stream it back chunk-by-chunk off the event loop.
    """
    import zipfile
    _, tmp_path = tempfile.mkstemp(suffix=".zip", prefix="download_")
    os.close(_)  # mkstemp's fd is dropped; ZipFile opens the path itself and owns closing
    try:
        # ZipFile must own the file handle so it closes itself on exit(); passing a
        # path also avoids holding an fd across the whole build.
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel_path in paths:
                safe = _safe_relative_path(working_root_dir, rel_path)
                if safe is None or not os.path.exists(safe):
                    continue
                if os.path.isfile(safe):
                    zf.write(safe, rel_path)
                elif os.path.isdir(safe):
                    for root, dirs, files in os.walk(safe):
                        for fname in files:
                            full_file = os.path.join(root, fname)
                            arcname = os.path.relpath(full_file, working_root_dir)
                            # Zip entries must use '/' separators; relpath yields '\' on Windows.
                            zf.write(full_file, arcname.replace(os.sep, "/"))
    except BaseException:
        # Failure-path hygiene: never leave an orphaned partial spool behind.
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return tmp_path


def register_special_endpoints(router: APIRouter):
    """Register complex file operation endpoints on the given router."""

    @router.post("/api/download-zip")
    async def download_zip(data: Dict):
        """Create a ZIP from multiple paths and stream it as download.zip."""
        try:
            paths = data.get("paths", [])
            if not paths:
                raise HTTPException(status_code=400, detail="No paths provided")
            working_root_dir = _get_working_root_dir()
            # Off the event loop: zip build (disk read + deflate) is blocking work,
            # same pattern as /api/run-file's subprocess fix (2026-08-29).
            tmp_path = await asyncio.to_thread(_build_zip_spool, paths, working_root_dir)
            # FileResponse streams the spool in chunks; BackgroundTask deletes it once
            # the response finishes - including client disconnects.
            return FileResponse(
                tmp_path,
                media_type="application/zip",
                filename="download.zip",
                background=BackgroundTask(os.unlink, tmp_path),
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"ZIP download error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.post("/api/open-folder")
    async def open_folder(path: str = Query("", description="Relative path inside working_root folder")):
        """Open a FOLDER in the system explorer (directories only).

        SERVER-side limitation gate: same as /api/run-file and /api/run-python
        spawning os.startfile / open / xdg-open is a child-process execution surface, so it
        checks is_subprocess_allowed() first.

        Directories only: on Windows os.startfile() EXECUTES files (.bat/.exe/...),
        and /api/upload keeps the basename - an un-gated startfile on a file inside working_root
        would be a bypass of the exec policy. isdir() closes that surface.
        """
        try:
            import subprocess as subproc
            allowed, reason = is_subprocess_allowed()
            if not allowed:
                raise HTTPException(status_code=403, detail=reason)
            working_root_dir = _get_working_root_dir()
            safe_path = _safe_relative_path(working_root_dir, path) if path else working_root_dir
            if safe_path is None:
                raise HTTPException(status_code=400, detail="Invalid path")
            # Directories only - os.startfile() would EXECUTE a file (see docstring).
            if not os.path.isdir(safe_path):
                raise HTTPException(status_code=404, detail="Path is not a folder")
            if sys.platform == "win32":
                os.startfile(safe_path)
            elif sys.platform == "darwin":
                subproc.Popen(["open", safe_path])
            else:
                subproc.Popen(["xdg-open", safe_path])
            return {"status": "opened"}
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Open folder error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.post("/api/reveal")
    async def reveal_in_explorer(path: str = Query("", description="Relative path inside working_root folder")):
        """Open the OS file manager with one file/folder of the workspace SELECTED.

        Used by the Files panel's right-click menu ("Show in explorer").

        SERVER-side limitation gate: revealing starts the desktop file manager (explorer /
        open / xdg-open), which is a child-process execution surface - same gate as
        /api/open-folder and /api/run-file.

        Containment: the target is resolved with _safe_relative_path(), so only paths INSIDE
        the authorized workspace folder can be revealed, and the item must exist.

        Why not os.startfile(): on Windows startfile() EXECUTES a file (.bat/.exe/...), which
        is exactly the surface /api/open-folder refuses. explorer.exe /select,<path> only
        highlights the item in its parent window - the path stays data, never a command.
        """
        try:
            import subprocess as subproc
            allowed, reason = is_subprocess_allowed()
            if not allowed:
                raise HTTPException(status_code=403, detail=reason)
            working_root_dir = _get_working_root_dir()
            safe_path = _safe_relative_path(working_root_dir, path) if path else working_root_dir
            if safe_path is None:
                raise HTTPException(status_code=400, detail="Invalid path")
            if not os.path.exists(safe_path):
                raise HTTPException(status_code=404, detail="Path not found")
            if sys.platform == "win32":
                # '/select,<path>' is ONE argv element and the path is quoted by
                # CreateProcess - no shell parses it, so spaces and ',' inside the name are
                # preserved (explorer splits on the FIRST comma only).
                explorer = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "explorer.exe")
                if not os.path.isfile(explorer):
                    explorer = "explorer.exe"
                subproc.Popen([explorer, "/select," + safe_path])
            elif sys.platform == "darwin":
                subproc.Popen(["open", "-R", safe_path])
            else:
                # xdg-open has no "select" mode: open the containing folder instead.
                folder = safe_path if os.path.isdir(safe_path) else os.path.dirname(safe_path)
                subproc.Popen(["xdg-open", folder])
            return {"status": "revealed", "path": path or "."}
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Reveal in explorer error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.post("/api/run-file")
    async def run_file(data: Dict):
        """Run a Python file. GUI apps (pygame, tkinter) launch in new terminal window.

        SERVER-side limitation gate: before spawning any child process the CLIENT
        checks whether SUBPROCESS execution is allowed by the limitations the SERVER delivered for
        this machine's profile - per-profile python_exec_blocked_libs plus the per-role tool
        allowlist (app.keys.is_subprocess_allowed). No local role verification: whatever
        restrictions the SERVER sent over WebSocket are enforced here too, so a direct HTTP
        request cannot bypass what the agent channel is denied.
        """
        try:
            import subprocess as subproc
            allowed, reason = is_subprocess_allowed()
            if not allowed:
                raise HTTPException(status_code=403, detail=reason)
            path = data.get("path", "").strip()
            if not path:
                raise HTTPException(status_code=400, detail="Missing path parameter")
            working_root_dir = _get_working_root_dir()
            safe_path = _safe_relative_path(working_root_dir, path)
            if safe_path is None:
                raise HTTPException(status_code=400, detail="Invalid path")
            if not os.path.isfile(safe_path):
                raise HTTPException(status_code=404, detail="File not found")
            python_exe = sys.executable or "python"
            try:
                with open(safe_path, "r", encoding="utf-8", errors="ignore") as fcheck:
                    file_content = fcheck.read(4096)
            except Exception:
                file_content = ""
            gui_keywords = ["pygame", "tkinter", "PyQt", "wxPython", "pyside"]
            is_gui_app = any(kw in file_content.lower() for kw in gui_keywords)
            if sys.platform == "win32":
                if is_gui_app:
                    # (2026-10-01) Direct Popen instead of a temp .bat + cmd.exe /c: the bat embedded
                    # the path in a batch file where cmd metacharacters are live - a filename with a
                    # double quote (" is NOT an escape for cmd, only ^ is) terminated the quoted arg
                    # and let "& calc.py"-style names run arbitrary batch. argv elements go to
                    # CreateProcess verbatim: no shell, nothing to escape.
                    subproc.Popen([python_exe, safe_path], creationflags=subproc.CREATE_NEW_CONSOLE,
                                  cwd=os.path.dirname(safe_path))  # replaces the bat's 'cd /d'
                    return {"status": "launched", "stdout": f"GUI application launched in new terminal window.\nFile: {os.path.basename(safe_path)}\nCheck your desktop for the game window.", "stderr": "", "returncode": 0}
                else:
                    startup_info = subproc.STARTUPINFO()
                    startup_info.dwFlags |= subproc.STARTF_USESHOWWINDOW
                    startup_info.wShowWindow = subproc.SW_HIDE
                    try:
                        # FIX (2026-08-29): blocking subprocess off the event loop - it used to freeze
                        # all HTTP endpoints (incl. /api/tree -> "Error loading files") for up to 30s.
                        result = await asyncio.to_thread(subproc.run, [python_exe, safe_path], capture_output=True, text=True, timeout=30, startupinfo=startup_info, cwd=os.path.dirname(safe_path))
                    except subproc.TimeoutExpired as e:
                        return {"stdout": (e.stdout or "").decode("utf-8", errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or ""), "stderr": (e.stderr or "Execution timed out after 30 seconds").decode("utf-8", errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "Execution timed out after 30 seconds"), "returncode": -1, "status": "timeout"}
                    return {"stdout": result.stdout or "", "stderr": result.stderr or "", "returncode": result.returncode}
            else:
                try:
                    # FIX (2026-08-29): blocking subprocess off the event loop.
                    result = await asyncio.to_thread(subproc.run, [python_exe, safe_path], capture_output=True, text=True, timeout=30, cwd=os.path.dirname(safe_path))
                except subproc.TimeoutExpired as e:
                    return {"stdout": (e.stdout or "").decode("utf-8", errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or ""), "stderr": (e.stderr or "Execution timed out after 30 seconds").decode("utf-8", errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "Execution timed out after 30 seconds"), "returncode": -1, "status": "timeout"}
                return {"stdout": result.stdout or "", "stderr": result.stderr or "", "returncode": result.returncode}
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Run file error: {e}")
            raise HTTPException(status_code=500, detail=str(e))

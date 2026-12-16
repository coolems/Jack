"""Console history store + shell command runner (UI Console panel, 2026-12-16).

One row per console run in ``console_log``, scoped to a workspace (conversation_id).
The console holds ONLY the shell commands the user types in the panel prompt
(``source = 'command'``): each runs verbatim in a real shell through ``start_command``
and its raw output is streamed into the row while the command is still running.
python_exec / tool calls are shown in the chat history view and are NOT mirrored here
(rows an earlier build mirrored under ``source = 'python_exec'`` are purged on ensure).

The console is a shell, not a workspace tool: it starts in the workspace folder, but a
``cd`` typed in the console is remembered (the row stores the directory the shell was
left in as ``cwd_after``) and the next command runs there - anywhere on disk.

Every function is best-effort: console history is a display feature, so a DB problem
must never break a tool call or a chat turn. Writes open their own WAL connection
(app.db_manager), exactly like the download-jobs store.
"""

import locale
import logging
import os
import shlex
import subprocess
import tempfile
import threading
import time

logger = logging.getLogger("COOLEMS.Console")

# Schema + column order live in app.database (same pattern as DOWNLOAD_JOB_COLUMNS), so
# init_db creates the table and this module's SELECT list can never drift from it.
from app.database import (  # noqa: E402
    CONSOLE_LOG_COLUMNS,
    _create_console_log_table,
)

COMMAND_MAX_CHARS = 20000
OUTPUT_MAX_CHARS = 200000
# 0 = no timeout: like a normal console, a command runs until it exits or the user stops it.
# The row stays 'running' and its output keeps streaming the whole time.
DEFAULT_COMMAND_TIMEOUT = 0.0

_ensured = False
_ensure_lock = threading.Lock()

# Proc handle of every still-running console command (entry_id -> Popen) so the UI's stop
# button (Ctrl+C) can kill its process tree; _stopped_ids marks rows stopped by the user.
_running_procs = {}
_running_lock = threading.Lock()
_stopped_ids = set()


def ensure_table(conn) -> None:
    """Create / migrate the console_log table once per process (app.database helper)."""
    global _ensured
    if _ensured:
        return
    with _ensure_lock:
        if _ensured:
            return
        try:
            _create_console_log_table(conn.cursor())
            conn.commit()
            # The console belongs to the user's own commands: drop the tool-call rows an
            # earlier build mirrored here (python_exec etc.) - chat history shows those.
            conn.execute("DELETE FROM console_log WHERE source <> 'command'")
            conn.commit()
            _ensured = True
        except Exception as e:
            logger.warning(f"console_log ensure_table failed: {e}")


def _clip(text, limit: int, label: str) -> str:
    if text is None:
        return ""
    s = str(text)
    if len(s) <= limit:
        return s
    return s[:limit] + f"\n...[console {label} truncated: showing first {limit} of {len(s)} chars]..."


def _open():
    """Fresh WAL connection, or None when the DB manager is not initialized (tests)."""
    try:
        from app.db_manager import get_db_connection
        conn = get_db_connection()
        ensure_table(conn)
        return conn
    except Exception:
        return None


def _close(conn) -> None:
    try:
        from app.db_manager import close_db_connection
        close_db_connection(conn)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Recording API
# ---------------------------------------------------------------------------

def record_start(conversation_id, source: str, command, working_root=None):
    """Insert a 'running' row and return its id (None when the DB is unavailable)."""
    conn = _open()
    if conn is None:
        return None
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO console_log (conversation_id, working_root, source, command, "
            "output, status, started_at) VALUES (?, ?, ?, ?, '', 'running', ?)",
            (str(conversation_id or ""), working_root, str(source or "command"),
             _clip(command, COMMAND_MAX_CHARS, "command"), time.time()),
        )
        conn.commit()
        return cur.lastrowid
    except Exception as e:
        logger.warning(f"console_log record_start failed: {e}")
        return None
    finally:
        _close(conn)


def record_progress(entry_id, output) -> None:
    """Update the live output of a still-running row (never changes its status)."""
    if entry_id is None:
        return
    conn = _open()
    if conn is None:
        return
    try:
        conn.execute(
            "UPDATE console_log SET output = ? WHERE id = ? AND status = 'running'",
            (_clip(output, OUTPUT_MAX_CHARS, "output"), entry_id),
        )
        conn.commit()
    except Exception as e:
        logger.debug(f"console_log record_progress failed: {e}")
    finally:
        _close(conn)


def record_finish(entry_id, output, status: str = "done", exit_code=None, cwd_after=None) -> None:
    """Store the final output + status (+ exit code + directory the shell ended in)."""
    if entry_id is None:
        return
    conn = _open()
    if conn is None:
        return
    try:
        conn.execute(
            "UPDATE console_log SET output = ?, status = ?, exit_code = ?, cwd_after = ?, "
            "finished_at = ? WHERE id = ?",
            (_clip(output, OUTPUT_MAX_CHARS, "output"), str(status or "done"),
             exit_code, cwd_after, time.time(), entry_id),
        )
        conn.commit()
    except Exception as e:
        logger.debug(f"console_log record_finish failed: {e}")
    finally:
        _close(conn)


def record_entry(conversation_id, source: str, command, output, status: str,
                 working_root=None, exit_code=None):
    """Insert one already-finished row. Returns its id or None."""
    entry_id = record_start(conversation_id, source, command, working_root=working_root)
    if entry_id is not None:
        record_finish(entry_id, output, status=status, exit_code=exit_code)
    return entry_id


def list_entries(conversation_id, limit: int = 200):
    """Most recent *limit* user commands of ONE workspace, oldest first (for rendering)."""
    try:
        limit = max(1, min(int(limit), 500))
    except (TypeError, ValueError):
        limit = 200
    conn = _open()
    if conn is None:
        return []
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT " + ", ".join(CONSOLE_LOG_COLUMNS) + " FROM console_log "
            "WHERE conversation_id = ? AND source = 'command' ORDER BY id DESC LIMIT ?",
            (str(conversation_id or ""), limit),
        )
        rows = cur.fetchall()
    except Exception as e:
        logger.warning(f"console_log list_entries failed: {e}")
        return []
    finally:
        _close(conn)
    return [dict(zip(CONSOLE_LOG_COLUMNS, row)) for row in reversed(rows)]


def current_cwd(conversation_id, default=None):
    """Directory the console is in right now for one workspace.

    The directory the newest console command left the shell in (``cwd_after``), else the
    directory that command ran in (``working_root``), else *default* (the workspace
    folder). A candidate only counts while it still exists as a directory, so a deleted
    folder never traps the console. Returns None when none of them is usable.
    """
    candidates = []
    conn = _open()
    if conn is not None:
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT cwd_after, working_root FROM console_log "
                "WHERE conversation_id = ? AND source = 'command' ORDER BY id DESC LIMIT 1",
                (str(conversation_id or ""),),
            )
            row = cur.fetchone()
            if row:
                candidates.extend([row[0], row[1]])
        except Exception as e:
            logger.warning(f"console_log current_cwd failed: {e}")
        finally:
            _close(conn)
    candidates.append(default)
    for candidate in candidates:
        try:
            if candidate and os.path.isdir(str(candidate)):
                return os.path.abspath(str(candidate))
        except Exception:
            continue
    return None


def clear_entries(conversation_id) -> int:
    """Delete EVERY console row of one workspace. Returns the number deleted."""
    conn = _open()
    if conn is None:
        return 0
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM console_log WHERE conversation_id = ?",
                    (str(conversation_id or ""),))
        conn.commit()
        return cur.rowcount
    except Exception as e:
        logger.debug(f"console_log clear_entries failed: {e}")
        return 0
    finally:
        _close(conn)


def delete_for_conversation(cursor, conv_id: str) -> int:
    """Delete console rows of a workspace inside an existing transaction (turn_ops)."""
    try:
        cursor.execute("DELETE FROM console_log WHERE conversation_id = ?", (conv_id,))
        return cursor.rowcount
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# Console prompt: run a shell command in the console's current directory
# ---------------------------------------------------------------------------

def _shell_script(command: str, cwd_file: str):
    """Shell invocation that runs *command* verbatim and records the resulting directory.

    The user's text goes into a real shell unchanged (a .cmd script on Windows, an sh
    script elsewhere). After it, the shell writes its current directory into *cwd_file*
    and exits with the command's OWN exit code, so a `cd` persists for the next console
    command and the stored exit code stays the command's. Returns (args, popen_kwargs).
    """
    if os.name == "nt":
        script = cwd_file + ".cmd"
        with open(script, "w", encoding="mbcs") as handle:
            handle.write("@echo off\r\n")
            handle.write(command + "\r\n")
            handle.write('set "__CONSOLE_RC=%ERRORLEVEL%"\r\n')
            handle.write(f'cd > "{cwd_file}"\r\n')
            handle.write("exit %__CONSOLE_RC%\r\n")
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        return [comspec, "/d", "/c", script], {"shell": False}
    script = command + f"\n__console_rc=$?\npwd > {shlex.quote(cwd_file)}\nexit $__console_rc"
    return script, {"shell": True}


def _read_cwd_file(cwd_file):
    """Directory the shell wrote after the command (None when unreadable)."""
    try:
        with open(cwd_file, "rb") as handle:
            raw = handle.read()
    except Exception:
        return None
    for encoding in ("oem", "mbcs", "utf-8"):
        try:
            text = raw.decode(encoding).strip()
        except Exception:
            continue
        if text and os.path.isdir(text):
            return os.path.abspath(text)
    return None


def _kill_tree(proc) -> None:
    try:
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/F", "/T"],
                           capture_output=True, creationflags=flags)
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _remove_files(cwd_file: str) -> None:
    """Drop the temp script + cwd file of one console run (best-effort)."""
    for path in (cwd_file, cwd_file + ".cmd"):
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except Exception:
            pass


def _run_command_thread(entry_id, cwd, command, timeout) -> None:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    cwd_file = os.path.join(
        tempfile.gettempdir(), f"console_cwd_{entry_id}_{os.getpid()}.txt")
    try:
        args, extra = _shell_script(command, cwd_file)
        proc = subprocess.Popen(
            args, cwd=cwd, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=flags, **extra,
        )
    except Exception as exc:
        _remove_files(cwd_file)
        record_finish(entry_id, f"Failed to start command: {exc}", "error")
        return

    with _running_lock:
        _running_procs[entry_id] = proc

    encoding = locale.getpreferredencoding(False) or "utf-8"
    chunks = []

    def _reader():
        try:
            # read1 returns whatever the pipe has right now (read would wait for a full
            # 4096-byte buffer or EOF), so output shows up while the command is running.
            read = getattr(proc.stdout, "read1", proc.stdout.read)
            while True:
                chunk = read(4096)
                if not chunk:
                    break
                if isinstance(chunk, bytes):
                    chunks.append(chunk.decode(encoding, "replace"))
                else:
                    chunks.append(str(chunk))
        except Exception:
            pass

    reader = threading.Thread(target=_reader, daemon=True)
    reader.start()

    deadline = time.time() + timeout if timeout and timeout > 0 else None
    timed_out = False
    last_flush = 0.0
    while proc.poll() is None:
        if deadline is not None and time.time() >= deadline:
            timed_out = True
            _kill_tree(proc)
            break
        now = time.time()
        if now - last_flush >= 0.4:
            record_progress(entry_id, "".join(chunks).replace("\r\n", "\n"))
            last_flush = now
        time.sleep(0.1)

    try:
        proc.wait(timeout=5)
    except Exception:
        pass
    reader.join(timeout=2)

    with _running_lock:
        _running_procs.pop(entry_id, None)
        stopped = entry_id in _stopped_ids
        _stopped_ids.discard(entry_id)

    output = "".join(chunks).replace("\r\n", "\n")
    rc = proc.returncode
    # A killed shell never wrote its directory, so an interrupted command (timeout or the
    # user's stop) keeps the directory it ran in (cwd_after NULL -> working_root).
    cwd_after = None if (timed_out or stopped) else _read_cwd_file(cwd_file)
    _remove_files(cwd_file)
    if timed_out:
        # Output stays exactly what the command printed; the UI shows the interrupt (^C)
        # from the row status, nothing is appended to the text.
        record_finish(entry_id, output, "timeout", exit_code=rc)
    elif stopped:
        record_finish(entry_id, output, "stopped", exit_code=rc)
    elif rc == 0:
        record_finish(entry_id, output, "done", exit_code=0, cwd_after=cwd_after)
    else:
        record_finish(entry_id, output, "error", exit_code=rc, cwd_after=cwd_after)


def stop_command(entry_id) -> bool:
    """Stop a running console command like Ctrl+C (kills its process tree).

    Returns False when the entry has no process running (already finished / unknown).
    The row then ends with status 'stopped'.
    """
    with _running_lock:
        proc = _running_procs.get(entry_id)
        if proc is None:
            return False
        _stopped_ids.add(entry_id)
    _kill_tree(proc)
    return True


def entry_belongs_to(entry_id, conversation_id) -> bool:
    """True when *entry_id* is a console command row of *conversation_id*."""
    conn = _open()
    if conn is None:
        return False
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT 1 FROM console_log WHERE id = ? AND conversation_id = ? AND source = 'command'",
            (entry_id, str(conversation_id or "")),
        )
        return cur.fetchone() is not None
    except Exception as e:
        logger.warning(f"console_log entry_belongs_to failed: {e}")
        return False
    finally:
        _close(conn)


def start_command(conversation_id, cwd, command, timeout=None):
    """Start *command* in the console directory *cwd*; returns the console row id.

    *cwd* is the directory the console is in right now (workspace folder on the first
    command, then whatever the user's last `cd` left it in - anywhere on disk). The
    command runs on a daemon thread, output is flushed to the row while running, and the
    row ends with status done / error / timeout / stopped plus the directory the shell was
    left in. *timeout* is seconds before the command is killed; None or 0 = no timeout
    (DEFAULT_COMMAND_TIMEOUT), so long-running console apps keep running until they exit
    or the user stops them. Returns None when the row could not be created.
    """
    try:
        timeout = float(timeout) if timeout is not None else DEFAULT_COMMAND_TIMEOUT
    except (TypeError, ValueError):
        timeout = DEFAULT_COMMAND_TIMEOUT
    if timeout > 0:
        timeout = max(1.0, min(timeout, 86400.0))
    else:
        timeout = 0.0

    entry_id = record_start(conversation_id, "command", command, working_root=cwd)
    if entry_id is None:
        return None

    if not cwd or not os.path.isdir(cwd):
        record_finish(entry_id, f"Directory not found: {cwd}", "error")
        return entry_id

    threading.Thread(
        target=_run_command_thread,
        args=(entry_id, cwd, str(command), timeout),
        daemon=True,
        name=f"console-cmd-{entry_id}",
    ).start()
    return entry_id

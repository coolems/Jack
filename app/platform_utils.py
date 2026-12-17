"""Cross-platform process helpers for the COOLEMS SERVER (Windows + Linux).

Every OS-specific process call the server makes goes through this module:

  * the llama.cpp server binary name (llama-server.exe on Windows, llama-server on Linux)
  * child-process creation flags (no console window on Windows only)
  * listening-PID lookup  (netstat -ano on Windows; /proc/net/tcp on Linux)
  * process command line  (wmic / PowerShell on Windows; /proc/<pid>/cmdline on Linux)
  * process liveness + kill (tasklist / taskkill on Windows; os.kill on Linux)
"""

import logging
import os
import signal
import subprocess
import time

logger = logging.getLogger("COOLEMS.Platform")

IS_WINDOWS = os.name == "nt"


def llama_binary_name() -> str:
    """Name of the llama.cpp server executable on this platform."""
    return "llama-server.exe" if IS_WINDOWS else "llama-server"


def no_window_kwargs() -> dict:
    """Popen kwargs that suppress the console window (Windows only, {} elsewhere)."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def detached_kwargs() -> dict:
    """Popen kwargs for a detached background child on this platform."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


# ---------------------------------------------------------------------------
# Listening PIDs
# ---------------------------------------------------------------------------

def _windows_listening_pids(port: int) -> list[int]:
    """netstat -ano parse (field-anchored) - TCP/TCP6 listeners on exactly *port*."""
    target = str(port)
    pids: list[int] = []
    try:
        result = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, timeout=5)
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) < 5 or parts[0] not in ("TCP", "TCP6"):
                continue
            if parts[1].rpartition(":")[2] != target:
                continue
            if parts[3] != "LISTENING":
                continue
            try:
                pid = int(parts[-1])
            except ValueError:
                continue
            if pid > 0 and pid not in pids:
                pids.append(pid)
    except Exception as e:
        logger.debug(f"[PLATFORM] netstat lookup for port {port} failed: {e}")
    return pids


def _linux_listening_pids(port: int) -> list[int]:
    """PIDs listening on exactly *port* - resolved from /proc/net/tcp* socket inodes."""
    hex_port = f"{port:04X}"
    inodes: set[str] = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table, "r", encoding="ascii", errors="replace") as f:
                next(f, None)  # header line
                for line in f:
                    parts = line.split()
                    if len(parts) < 10:
                        continue
                    local, state, inode = parts[1], parts[3], parts[9]
                    if state != "0A":            # TCP_LISTEN
                        continue
                    if local.rsplit(":", 1)[-1].upper() != hex_port:
                        continue
                    if inode and inode != "0":
                        inodes.add(inode)
        except OSError:
            continue
    if not inodes:
        return []
    targets = {f"socket:[{i}]" for i in inodes}
    pids: list[int] = []
    try:
        proc_names = os.listdir("/proc")
    except OSError:
        return []
    for name in proc_names:
        if not name.isdigit():
            continue
        fd_dir = f"/proc/{name}/fd"
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                link = os.readlink(os.path.join(fd_dir, fd))
            except OSError:
                continue
            if link in targets:
                pid = int(name)
                if pid not in pids:
                    pids.append(pid)
                break
    return pids


def listening_pids_on_port(port: int) -> list[int]:
    """PIDs of the processes LISTENING on exactly *port*. Never raises."""
    if IS_WINDOWS:
        return _windows_listening_pids(port)
    return _linux_listening_pids(port)


# ---------------------------------------------------------------------------
# Command line / liveness / kill
# ---------------------------------------------------------------------------

def _windows_commandline(pid: int):
    """wmic first (fast), PowerShell Get-CimInstance fallback."""
    try:
        result = subprocess.run(
            ["wmic", "process", "where", f"ProcessId={pid}", "get", "CommandLine", "/format:list"],
            capture_output=True, text=True, timeout=5,
        )
        for line in (result.stdout or "").splitlines():
            line = line.strip()
            if line.startswith("CommandLine=") and len(line) > len("CommandLine="):
                return line[len("CommandLine="):]
    except Exception as e:
        logger.debug(f"[PLATFORM] wmic command-line lookup for PID {pid} failed: {e}")
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
            capture_output=True, text=True, timeout=5,
        )
        out = (result.stdout or "").strip()
        if out:
            return out
    except Exception as e:
        logger.debug(f"[PLATFORM] PowerShell command-line lookup for PID {pid} failed: {e}")
    return None


def get_process_commandline(pid: int):
    """Full command line of *pid* or None when uninspectable. Never raises."""
    if not pid or pid <= 0:
        return None
    if IS_WINDOWS:
        return _windows_commandline(pid)
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            raw = f.read()
        parts = [p.decode("utf-8", "replace") for p in raw.split(b"\0") if p]
        return " ".join(parts) if parts else None
    except OSError:
        return None


def _windows_pid_alive(pid: int) -> bool:
    try:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"],
                           capture_output=True, text=True, timeout=5)
        return str(pid) in (r.stdout or "")
    except Exception:
        # tasklist unavailable - assume alive so the caller tries terminate() anyway.
        return True


def pid_alive(pid: int) -> bool:
    """True while *pid* exists (Windows: tasklist; Linux: signal 0 probe)."""
    if not pid or pid <= 0:
        return False
    if IS_WINDOWS:
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True          # exists, owned by another user
    except OSError:
        return False


def kill_pid(pid: int) -> bool:
    """Forcefully terminate *pid*. Returns True when the kill command succeeded."""
    if not pid or pid <= 0:
        return False
    if IS_WINDOWS:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10)
            return True
        except Exception as e:
            logger.warning(f"[PLATFORM] taskkill for PID {pid} failed: {e}")
            return False
    try:
        os.kill(pid, signal.SIGTERM)
        deadline = time.time() + 5
        while time.time() < deadline:
            if not pid_alive(pid):
                return True
            time.sleep(0.2)
        os.kill(pid, signal.SIGKILL)
        return True
    except ProcessLookupError:
        return True
    except Exception as e:
        logger.warning(f"[PLATFORM] kill for PID {pid} failed: {e}")
        return False

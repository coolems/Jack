"""port_rescue - startup recovery for "port already in use" (WinError 10048 / EADDRINUSE).

When the direct WS server cannot bind its port, this module:
  1. detects the bind-conflict error,
  2. gathers a full dossier of the process holding the port (pid, name, exe, cmdline,
     owner, parent, start time, memory, listening ports),
  3. asks the operator what to do: [K]ill that process and retry the bind, or exit.
     Nothing is ever killed without an explicit choice (or the COOLEMS_PORT_CONFLICT
     environment override for headless/service runs).

Used by server_provider._run_direct_ws_server(); safe to import anywhere (psutil is
imported lazily and every psutil call is guarded - a failure to *inspect* must never
mask the original bind error).
"""

import asyncio
import logging
import os
import time
from datetime import datetime
from typing import Any, Dict, Optional

logger = logging.getLogger("COOLEMS.Provider.PortRescue")

# Bind-conflict errnos: Windows WSAEADDRINUSE (10048) and POSIX EADDRINUSE (98).
# Hardcoded on purpose: on Windows errno.EADDRINUSE also resolves to 10048, so a set
# built from the errno module would never contain the POSIX value there.
_BIND_CONFLICT_ERRNOS = {10048, 98}


def is_port_bind_conflict(exc: BaseException) -> bool:
    """True if *exc* is the OS saying 'another socket already owns this port'."""
    if not isinstance(exc, OSError):
        return False
    if getattr(exc, "winerror", None) == 10048:
        return True
    return exc.errno in _BIND_CONFLICT_ERRNOS


def _safe(fn, *args, default: Any = "?") -> Any:
    """Call a psutil accessor, swallowing AccessDenied/NoSuchProcess/etc."""
    try:
        return fn(*args)
    except Exception:
        return default


def _fmt_bytes(n) -> str:
    return f"{n / (1024 * 1024):.1f} MB" if isinstance(n, int) else "?"


def find_port_occupant(port: int) -> Optional[Dict[str, Any]]:
    """Return {pid, name, is_self} of the process LISTENING on *port*, or None.

    Our own PID is reported too (is_self=True): a second instance of this very
    server is the most common occupant, and the operator should see that named
    instead of a "holder not visible" dead end.
    """
    try:
        import psutil
    except ImportError:
        logger.warning("[PORT] psutil not installed - cannot identify the port occupant")
        return None

    for kind in ("tcp", "tcp4", "tcp6"):
        try:
            conns = psutil.net_connections(kind=kind)
        except Exception as e:  # AccessDenied without admin on some setups
            logger.debug(f"[PORT] net_connections({kind}) failed: {e}")
            continue
        for c in conns:
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid:
                return {"pid": c.pid,
                        "name": _safe(psutil.Process(c.pid).name, default="?"),
                        "is_self": c.pid == os.getpid()}
    return None


def describe_port_occupant(pid: int) -> Dict[str, str]:
    """Gather everything readable about process *pid* for the operator report."""
    import psutil

    info: Dict[str, str] = {"pid": str(pid)}
    try:
        p = psutil.Process(pid)
    except psutil.NoSuchProcess:
        info["status"] = "already gone"
        return info
    except psutil.AccessDenied:
        info["status"] = "exists but access denied (run as admin for details)"
        return info

    info["name"] = _safe(p.name)
    info["exe"] = _safe(p.exe)
    cmdline = _safe(p.cmdline, default=None)
    info["cmdline"] = " ".join(cmdline) if isinstance(cmdline, list) else "?"
    info["owner"] = _safe(p.username)
    ctime = _safe(p.create_time, default=None)
    info["started"] = (datetime.fromtimestamp(ctime).strftime("%Y-%m-%d %H:%M:%S")
                       if isinstance(ctime, float) else "?")
    mem = _safe(p.memory_info)
    info["memory"] = _fmt_bytes(mem.rss if mem else None)
    ppid = _safe(p.ppid, default=None)
    if ppid:
        pname = _safe(psutil.Process(ppid).name, default="?") if _safe(psutil.pid_exists, ppid) else "?"
        info["parent"] = f"{pname} (pid {ppid})"
    children = ", ".join(f"{c.pid}:{_safe(c.name, default='?')}"
                         for c in _safe(p.children, default=[]))
    if children:
        info["children"] = children
    ports = sorted({c.laddr.port for c in _safe(p.net_connections, default=[])
                    if c.status == psutil.CONN_LISTEN and c.laddr})
    if ports:
        info["listening_ports"] = ", ".join(str(x) for x in ports)
    return info


def format_occupant_report(port: int, dossier: Dict[str, str], is_self: bool = False) -> str:
    """Human-readable multi-line block for the log / console prompt."""
    who = dossier.get("name", "?")
    head = f"  Port {port} is held by:"
    if is_self:
        head += "  *** THIS COOLEMS SERVER ITSELF (a second instance?) ***"
    lines = [head,
             f"    PID ....... {dossier.get('pid', '?')}  ({who})",
             f"    Owner ..... {dossier.get('owner', '?')}",
             f"    Started ... {dossier.get('started', '?')}",
             f"    Memory .... {dossier.get('memory', '?')}"]
    for key, label in (("exe", "Executable"), ("cmdline", "Command line"),
                       ("parent", "Parent"), ("children", "Children"),
                       ("listening_ports", "Listening ports"), ("status", "Status")):
        if dossier.get(key):
            lines.append(f"    {label} .... {dossier[key]}")
    return "\n".join(lines)


def kill_process(pid: int) -> bool:
    """Terminate *pid* (children first), escalate to kill after 3 s. True if *pid* is gone."""
    import psutil

    try:
        p = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return True
    except psutil.AccessDenied:
        logger.error(f"[PORT] Access denied killing PID {pid} - close the app manually "
                     f"or run the server as administrator")
        return False

    try:
        victims = p.children(recursive=True) + [p]
    except Exception:
        victims = [p]

    for v in victims:
        _safe(v.terminate)
    _, alive = psutil.wait_procs(victims, timeout=3)
    for v in alive:
        logger.warning(f"[PORT] PID {v.pid} ignored terminate - force killing")
        _safe(v.kill)
    _, alive = psutil.wait_procs(alive, timeout=3)
    return not any(v.pid == pid for v in alive)


def wait_port_free(port: int, timeout_sec: float = 10.0) -> bool:
    """Poll until nothing LISTENs on *port* anymore (killed apps need a moment to release)."""
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if find_port_occupant(port) is None:
            return True
        time.sleep(0.5)
    return find_port_occupant(port) is None


async def resolve_port_conflict(port: int, attempt: int) -> bool:
    """Handle a bind conflict: report the occupant, let the operator choose.

    Returns True when the port is free again (retry the bind), False to give up
    (operator chose exit / kill failed / non-interactive).

    Choice source, in order:
      1. env COOLEMS_PORT_CONFLICT = "kill" | "exit"  (headless / service runs)
      2. interactive prompt on the console: [K]ill or Enter to exit.
    """
    occupant = find_port_occupant(port)

    if occupant is None:
        logger.warning(
            f"[PORT] Port {port} is busy but the holder is not visible "
            f"(system service or missing privileges). Waiting up to 10 s for release..."
        )
        return await asyncio.to_thread(wait_port_free, port, 10.0)

    dossier = await asyncio.to_thread(describe_port_occupant, occupant["pid"])
    report = format_occupant_report(port, dossier, is_self=occupant.get("is_self", False))
    logger.warning(f"[PORT] CONFLICT (attempt {attempt}):\n{report}")

    mode = os.environ.get("COOLEMS_PORT_CONFLICT", "").strip().lower()
    if mode not in ("kill", "exit"):
        mode = ""

    print("\n" + "=" * 64)
    print(report)
    print("-" * 64)
    if mode:
        print(f"COOLEMS_PORT_CONFLICT={mode} (environment override)")
        choice = mode
    else:
        try:
            answer = await asyncio.to_thread(
                input, "  [K]ill that process and retry  |  Enter = exit server  >  "
            )
            choice = "kill" if answer.strip().lower().startswith("k") else "exit"
        except (EOFError, OSError):
            # No console (service / redirected stdin): never kill blindly.
            logger.warning("[PORT] No interactive console - refusing to kill automatically. "
                           "Set COOLEMS_PORT_CONFLICT=kill to allow, or free the port manually.")
            return False
    print("=" * 64 + "\n")

    if choice != "kill":
        logger.info("[PORT] Operator chose to exit - server will not start.")
        return False

    pid = occupant["pid"]
    logger.info(f"[PORT] Killing PID {pid} ({occupant.get('name', '?')}) as requested...")
    if not await asyncio.to_thread(kill_process, pid):
        logger.error(f"[PORT] Failed to terminate PID {pid} - giving up")
        return False
    if await asyncio.to_thread(wait_port_free, port, 10.0):
        logger.info(f"[PORT] Port {port} is free again - retrying bind")
        return True
    logger.error(f"[PORT] PID {pid} terminated but port {port} is still held - giving up")
    return False

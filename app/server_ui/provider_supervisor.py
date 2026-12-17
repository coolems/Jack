"""Auto-start supervisor for LOCAL provider configs ("Auto start providers" tab).

Every tick (SERVER start + every couple of seconds) the supervisor reads the provider
configs (<providers>/<name>/provider.json) with "auto_start": true:

  * not running -> start it (provider_configs.start_provider_process)
  * running     -> keep monitoring the tracked process
  * closed      -> log whatever the provider wrote to its log file, then restart it with a
                   progressive delay: 10s -> 30s -> 50s -> ... capped at 600s (10 min)
  * a provider that stayed up STABLE_AFTER seconds resets the delay back to 10s

Only providers LOCAL to this machine are supervised (loopback host and a built-in provider
type or a launch.command). Remote / hosted entries cannot be started here: an error is logged
and nothing is done.
"""

import logging
import os
import socket
import threading
import time

from app.server_ui import provider_configs as pc

logger = logging.getLogger("COOLEMS.ProviderSupervisor")

FIRST_DELAY = 10           # seconds before the 1st restart
STEP_DELAY = 20            # +20 s per consecutive failure -> 10, 30, 50 ...
MAX_DELAY = 600            # 10 minutes cap
STABLE_AFTER = 120.0       # up this long -> restart delay resets
POLL_INTERVAL = 2.0        # supervisor tick interval
OUTPUT_LIMIT = 8000        # chars of provider output kept per state

_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "0.0.0.0", "")
_BUILTIN_TYPES = ("llama", "strata", "basalt")


def restart_delay(attempt: int) -> int:
    """Progressive delay before restart #attempt (1-based): 10, 30, 50 ... max 600 s."""
    try:
        attempt = max(1, int(attempt))
    except (TypeError, ValueError):
        attempt = 1
    return min(FIRST_DELAY + STEP_DELAY * (attempt - 1), MAX_DELAY)


def is_local_provider(cfg: dict) -> bool:
    """True when this provider config describes a process that can run on this machine."""
    server = cfg.get("server") or {}
    host = str(server.get("host") or "127.0.0.1").strip().lower()
    launch = cfg.get("launch") or {}
    launchable = (str(cfg.get("type") or "") in _BUILTIN_TYPES
                  or bool(str(launch.get("command") or "").strip()))
    return host in _LOCAL_HOSTS and launchable


def _probe_hosts(host: str) -> tuple[str, ...]:
    """Addresses to dial when probing a provider bind host.

    A wildcard bind ("0.0.0.0" / "::" / "") is not dialable on every OS (Windows rejects
    0.0.0.0 with WinError 10049), so those probe the loopback instead.
    """
    h = (host or "").strip().lower()
    if h in ("0.0.0.0", "", "localhost"):
        return ("127.0.0.1",)
    if h in ("::", "[::]"):
        return ("::1", "127.0.0.1")
    return (h,)


def _port_open(host: str, port: int) -> bool:
    """True when something listens on this provider host:port (wildcard hosts -> loopback)."""
    for h in _probe_hosts(host):
        try:
            with socket.create_connection((h, int(port)), timeout=0.3):
                return True
        except OSError:
            continue
    return False


class ProviderSupervisor:
    """Watches the auto_start provider configs and keeps their local processes alive."""

    def __init__(self):
        self._lock = threading.Lock()
        self._thread = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._states: dict[str, dict] = {}
        self._offsets: dict[str, int] = {}
        self._reported_remote: set[str] = set()

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop,
                                            name="coolems-provider-autostart", daemon=True)
            self._thread.start()
        logger.info("[AUTOSTART] provider supervisor started (restart delay %ss -> %ss, max %ss)",
                    restart_delay(1), restart_delay(2), MAX_DELAY)
        return True

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=timeout)
        self._thread = None

    @property
    def running(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    def kick(self) -> None:
        """Re-read the provider configs now (wakes the supervisor loop)."""
        self._wake.set()

    # ------------------------------------------------------------------ loop

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001 - the loop must survive one bad tick
                logger.exception("[AUTOSTART] supervisor tick failed: %s", e)
            self._wake.wait(POLL_INTERVAL)
            self._wake.clear()

    def _tick(self) -> None:
        now = time.time()
        targets, remote = {}, []
        for name, cfg in pc.iter_provider_configs():
            if not cfg.get("auto_start") or not cfg.get("enabled", True):
                continue
            if is_local_provider(cfg):
                targets[name] = cfg
            else:
                remote.append(name)

        for name in remote:
            if name not in self._reported_remote:
                logger.error("[AUTOSTART] provider '%s' has auto_start but is not local to this "
                             "machine (remote host or no launcher) - nothing to do", name)
        self._reported_remote = set(remote)

        with self._lock:
            for name in list(self._states):
                if name not in targets:
                    self._states.pop(name, None)

        for name, cfg in targets.items():
            if self._stop.is_set():
                return
            try:
                self._check_one(name, cfg, now)
            except Exception as e:  # noqa: BLE001 - one provider must not stop the others
                logger.warning("[AUTOSTART] %s: %s", name, e)

    def _check_one(self, name: str, cfg: dict, now: float) -> None:
        state = self._states.get(name)
        if state is None:
            state = {
                "name": name, "type": cfg.get("type", ""), "state": "starting", "pid": None,
                "attempts": 0, "restarts": 0, "started_at": None, "next_restart_at": None,
                "last_exit": None, "last_output": "", "error": "",
            }
            self._states[name] = state

        proc = pc._PROCS.get(name)
        if proc is not None and proc.poll() is None:
            if state["state"] != "running" or state["pid"] != proc.pid:
                state.update({"state": "running", "pid": proc.pid, "error": ""})
                state["started_at"] = state["started_at"] or now
            elif state["started_at"] and state["attempts"] \
                    and now - state["started_at"] >= STABLE_AFTER:
                state["attempts"] = 0        # stable again -> delay back to 10s
            return

        if proc is not None:                 # the tracked process exited
            code = proc.poll()
            pc._PROCS.pop(name, None)
            self._on_exit(name, state, code, now, cfg)
            return

        # no tracked process: maybe the node runs (started elsewhere / attached to its port)
        server = cfg.get("server") or {}
        host = str(server.get("host") or "127.0.0.1")
        try:
            port = int(server.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        if port > 0 and _port_open(host, port):
            if state["state"] != "external":
                state.update({"state": "external", "pid": None, "error": "",
                              "attempts": 0, "next_restart_at": None})
                logger.info("[AUTOSTART] provider '%s' already listening on %s:%s - "
                            "attached as external (not started again)", name, host, port)
            if state["started_at"] is None:
                state["started_at"] = now
            elif state["attempts"] and now - state["started_at"] >= STABLE_AFTER:
                state["attempts"] = 0
            return

        due = state.get("next_restart_at")
        if due and now < due:
            return
        self._start_one(name, cfg, state, now)

    # ------------------------------------------------------------------ start / exit

    def _log_size(self, name: str) -> int:
        try:
            return os.path.getsize(pc.provider_log_path(name))
        except OSError:
            return 0

    def _drain_output(self, name: str) -> str:
        """New bytes the provider wrote to its log file since the last drain."""
        path = pc.provider_log_path(name)
        start = self._offsets.get(name, 0)
        try:
            with open(path, "rb") as f:
                f.seek(0, 2)
                end = f.tell()
                if end < start:
                    start = 0
                f.seek(start)
                data = f.read(min(end - start, OUTPUT_LIMIT * 4))
                self._offsets[name] = end
        except OSError:
            return ""
        return data.decode("utf-8", errors="replace")[-OUTPUT_LIMIT:]

    def _start_one(self, name: str, cfg: dict, state: dict, now: float) -> None:
        self._offsets[name] = self._log_size(name)
        try:
            proc = pc.start_provider_process(name, cfg)
        except Exception as e:  # noqa: BLE001 - retried with the next delay
            state["attempts"] = state.get("attempts", 0) + 1
            delay = restart_delay(state["attempts"])
            state.update({"state": "restarting", "pid": None,
                          "error": f"{type(e).__name__}: {e}",
                          "next_restart_at": now + delay})
            logger.error("[AUTOSTART] provider '%s' failed to start: %s - retry in %ss",
                         name, e, delay)
            return
        state.update({"state": "running", "pid": proc.pid, "started_at": now,
                      "next_restart_at": None, "error": ""})
        logger.info("[AUTOSTART] provider '%s' started (PID %s)", name, proc.pid)

    @staticmethod
    def _port_taken(cfg: dict, out: str) -> bool:
        """True when the exit output reports the provider port busy and something answers on it."""
        server = cfg.get("server") or {}
        try:
            port = int(server.get("port") or 0)
        except (TypeError, ValueError):
            return False
        if port <= 0 or f"port {port} is in use" not in (out or "").lower():
            return False
        return _port_open(str(server.get("host") or "127.0.0.1"), port)

    def _on_exit(self, name: str, state: dict, code, now: float, cfg: dict | None = None) -> None:
        out = self._drain_output(name)
        if cfg is not None and self._port_taken(cfg, out):
            # an instance started elsewhere answers on the port: attach to it, no restart
            state.update({"state": "external", "pid": None, "error": "",
                          "attempts": 0, "next_restart_at": None, "started_at": now})
            if out:
                state["last_output"] = out
            logger.info("[AUTOSTART] provider '%s' port is already in use by a running instance - "
                        "attached as external (no restart)", name)
            return
        state["restarts"] = state.get("restarts", 0) + 1
        state["attempts"] = state.get("attempts", 0) + 1
        delay = restart_delay(state["attempts"])
        state.update({"state": "restarting", "pid": None, "error": "",
                      "next_restart_at": now + delay,
                      "last_exit": {"code": code, "at": now}})
        if out:
            state["last_output"] = out
        logger.error("[AUTOSTART] provider '%s' closed (exit code %s) - restart #%d in %ss",
                     name, code, state["restarts"], delay)
        for line in (out or "").splitlines()[-20:]:
            logger.info("[AUTOSTART] %s output: %s", name, line)

    # ------------------------------------------------------------------ snapshot

    def snapshot(self) -> dict:
        """State of every supervised provider (for the Auto start providers tab)."""
        now = time.time()
        out = {}
        with self._lock:
            items = [(n, dict(s)) for n, s in self._states.items()]
        for name, st in items:
            due = st.get("next_restart_at")
            out[name] = {
                "state": st.get("state", "stopped"),
                "pid": st.get("pid"),
                "attempts": st.get("attempts", 0),
                "restarts": st.get("restarts", 0),
                "next_restart_at": due,
                "restart_in": max(0, int(round(due - now))) if due else None,
                "started_at": st.get("started_at"),
                "last_exit": st.get("last_exit"),
                "last_output": st.get("last_output", ""),
                "error": st.get("error", ""),
            }
        return out


_SUPERVISOR: ProviderSupervisor | None = None


def get_supervisor() -> ProviderSupervisor:
    """The process-wide supervisor singleton."""
    global _SUPERVISOR
    if _SUPERVISOR is None:
        _SUPERVISOR = ProviderSupervisor()
    return _SUPERVISOR

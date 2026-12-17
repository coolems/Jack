"""Provider configs - JSON files inside the providers folder (replaces the old .bat starters).

Every sub-folder of the providers directory is one provider bundle (llama / strata / basalt /
anything else). Its settings live in <providers>/<name>/provider.json:

    {
      "name": "llama",
      "type": "llama",                      # llama | strata | basalt | custom
      "description": "local llama.cpp",
      "enabled": true,
      "server": {"host": "127.0.0.1", "port": 5000},   # 127.0.0.1 = local only, 0.0.0.0 = visible on network
      "model":  {"path": "", "download_url": "", "filename": "", "ctx": null},
      "launch": {"command": "", "args": [], "env": {}, "cwd": ""},
      "basalt": {...},                      # basalt run knobs (type = basalt only)
      "auto_start": false
    }

A new config starts with the settings of the current provider starter .bat files
(utils/init_setup/starter_defaults.py): llama-server flags in launch.args, the Basalt run
knobs in "basalt" and model.ctx.

The Providers tab lists every folder from the providers directory, edits these JSON files,
downloads the model from model.download_url into model.path and starts/stops the provider
process with the built-in command for its type (or launch.command/args for "custom").
"""

import os
import subprocess
import threading
import time
import urllib.request

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.paths import get_providers_dir
from app.platform_utils import IS_WINDOWS, kill_pid, llama_binary_name, no_window_kwargs
from app.server_ui.store import read_json, write_json
from utils.init_setup import starter_defaults

CONFIG_NAME = "provider.json"
PROVIDER_TYPES = ("llama", "strata", "basalt", "custom")
DEFAULT_PORTS = {"llama": 5000, "strata": 8081, "basalt": 8082, "custom": 8090}

_PROCS: dict[str, subprocess.Popen] = {}
_DOWNLOADS: dict[str, dict] = {}
_LOCK = threading.Lock()


# --------------------------------------------------------------------------- helpers

def _providers_root() -> str:
    return get_providers_dir()


def _safe_name(name: str) -> str:
    n = (name or "").strip()
    if not n or n in (".", "..") or "/" in n or "\\" in n:
        raise HTTPException(status_code=400, detail="name must be a plain folder name")
    return n


def _folder(name: str) -> str:
    return os.path.join(_providers_root(), _safe_name(name))


def _config_path(name: str) -> str:
    return os.path.join(_folder(name), CONFIG_NAME)


def default_config(name: str, ptype: str = "") -> dict:
    """New provider.json: starter .bat defaults for launch.args / model.ctx / basalt knobs."""
    t = (ptype or name or "custom").strip().lower()
    if t not in PROVIDER_TYPES:
        t = "custom"
    cfg = {
        "name": name,
        "type": t,
        "description": "",
        "enabled": True,
        "server": {"host": "127.0.0.1", "port": DEFAULT_PORTS[t]},
        "model": {"path": os.path.join(_folder(name), "models"), "download_url": "",
                  "filename": "", "ctx": starter_defaults.model_ctx(t)},
        "launch": {"command": "", "args": starter_defaults.launch_args(t), "env": {}, "cwd": ""},
        "auto_start": False,
    }
    if t == "basalt":
        cfg["basalt"] = starter_defaults.basalt_run()
    return cfg


def _ensure_local_server_entry(name: str, cfg: dict) -> bool:
    """Add this provider endpoint to config/local_servers.json when its type is missing there.

    Skips the add when an entry with the same host:port already exists or an entry
    already carries the same description (the provider type: llama / strata / basalt).
    Returns True when the file was changed.
    """
    from app.server_ui import store

    server = cfg.get("server") or {}
    host = str(server.get("host") or "127.0.0.1").strip() or "127.0.0.1"
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"                 # bind-all: reachable locally on loopback
    ptype = str(cfg.get("type") or "custom").strip().lower()
    try:
        port = int(server.get("port") or DEFAULT_PORTS.get(ptype, 0) or 0)
    except (TypeError, ValueError):
        port = 0
    if port <= 0:
        return False
    desc = ptype if ptype in ("llama", "strata", "basalt") else name
    path = store.SERVER_FILES["local_servers"]
    entries = read_json(path, [])
    if not isinstance(entries, list):
        entries = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        try:
            eport = int(e.get("port") or 0)
        except (TypeError, ValueError):
            eport = 0
        if str(e.get("host") or "").strip().lower() == host.lower() and eport == port:
            return False
        if str(e.get("description") or "").strip().lower() == desc.lower():
            return False
    entries.append({"name": name, "host": host, "port": port, "description": desc})
    write_json(path, entries)
    return True


def _merge_defaults(name: str, raw) -> dict:
    cfg = default_config(name, (raw or {}).get("type") if isinstance(raw, dict) else "")
    if not isinstance(raw, dict):
        return cfg
    for k, v in raw.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    cfg["name"] = name
    if cfg.get("type") not in PROVIDER_TYPES:
        cfg["type"] = "custom"
    return cfg


def _resolve_model_path(cfg: dict) -> str:
    """Absolute target MODEL FILE path for this provider (downloads land here)."""
    model = cfg.get("model") or {}
    path = str(model.get("path") or "").strip()
    filename = str(model.get("filename") or "").strip()
    if not path:
        path = os.path.join(_folder(cfg["name"]), "models")
    if not os.path.isabs(path):
        path = os.path.join(_folder(cfg["name"]), path)
    if path.endswith(("/", "\\")) or os.path.isdir(path):
        if not filename:
            filename = os.path.basename(str(model.get("download_url") or "").split("?")[0])
        if not filename:
            return path                     # directory only - nothing to download
        return os.path.join(path, filename)
    return path


def _tcp_open(host: str, port: int, timeout: float = 0.3) -> bool:
    import socket
    try:
        with socket.create_connection((host or "127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _lan_ip() -> str:
    """Best-effort LAN IPv4 of this machine (the address another server would dial)."""
    import socket
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(0.2)
            sock.connect(("8.8.8.8", 80))      # no packet is sent for UDP connect
            ip = sock.getsockname()[0]
        finally:
            sock.close()
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return ""


def _network_address(host: str, port) -> str:
    """Host:Port another server uses to reach this provider; '' when it stays local only."""
    h = str(host or "").strip().lower()
    try:
        p = int(port or 0)
    except (TypeError, ValueError):
        p = 0
    if not p or h in ("127.0.0.1", "localhost", "::1"):
        return ""
    if h in ("0.0.0.0", "::", ""):
        ip = _lan_ip()
        return f"{ip}:{p}" if ip else ""
    return f"{host}:{p}"


def _proc_state(name: str) -> dict:
    proc = _PROCS.get(name)
    if proc is not None and proc.poll() is None:
        return {"running": True, "pid": proc.pid}
    if proc is not None:
        _PROCS.pop(name, None)
    return {"running": False, "pid": None}


def _provider_logs_dir() -> str:
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(root, "logs", "providers")


def provider_log_path(name: str) -> str:
    """Log file the provider process writes its stdout/stderr into."""
    return os.path.join(_provider_logs_dir(), f"{_safe_name(name)}.log")


def iter_provider_configs() -> list[tuple[str, dict]]:
    """[(name, cfg)] for every folder of the providers directory that has provider.json."""
    root = _providers_root()
    out = []
    if os.path.isdir(root):
        for name in sorted(os.listdir(root), key=str.lower):
            folder = os.path.join(root, name)
            if name.startswith(".") or not os.path.isdir(folder):
                continue
            raw = read_json(os.path.join(folder, CONFIG_NAME), None)
            if isinstance(raw, dict):
                out.append((name, _merge_defaults(name, raw)))
    return out


def start_provider_process(name: str, cfg: dict | None = None) -> subprocess.Popen:
    """Spawn this provider from its provider.json and register it in _PROCS (raises on failure)."""
    if cfg is None:
        cfg = _merge_defaults(name, read_json(_config_path(name), {}) or {})
    cmd, cwd, env = _build_command(name, cfg)
    log_path = provider_log_path(name)
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    with open(log_path, "ab") as log_fh:
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=log_fh, stderr=subprocess.STDOUT,
                                **no_window_kwargs())
    _PROCS[name] = proc
    return proc


def update_auto_start(name: str, value: bool) -> dict:
    """Set "auto_start" in <providers>/<name>/provider.json (everything else kept)."""
    raw = read_json(_config_path(name), None)
    if not isinstance(raw, dict):
        raise FileNotFoundError(f"no {CONFIG_NAME} for '{name}'")
    cfg = _merge_defaults(name, raw)
    cfg["auto_start"] = bool(value)
    write_json(_config_path(name), cfg)
    return cfg


# --------------------------------------------------------------------------- API models

class ProviderConfigIn(BaseModel):
    type: str = ""
    description: str = ""
    enabled: bool = True
    server: dict = Field(default_factory=dict)
    model: dict = Field(default_factory=dict)
    launch: dict = Field(default_factory=dict)
    basalt: dict = Field(default_factory=dict)
    auto_start: bool = False


class DownloadIn(BaseModel):
    url: str = ""
    filename: str = ""
    path: str = ""


# --------------------------------------------------------------------------- endpoints

def create_provider_configs_router() -> APIRouter:
    router = APIRouter(prefix="/api/provider-configs", tags=["provider-configs"])

    @router.get("")
    def list_configs():
        root = _providers_root()
        entries = []
        if os.path.isdir(root):
            for name in sorted(os.listdir(root), key=str.lower):
                folder = os.path.join(root, name)
                if not os.path.isdir(folder) or name.startswith("."):
                    continue
                raw = read_json(os.path.join(folder, CONFIG_NAME), None)
                has_cfg = isinstance(raw, dict)
                cfg = _merge_defaults(name, raw)
                host = (cfg.get("server") or {}).get("host") or "127.0.0.1"
                port = (cfg.get("server") or {}).get("port") or 0
                st = _proc_state(name)
                st.update({"port_open": bool(port) and _tcp_open(host, int(port)),
                           "config": cfg, "has_config": has_cfg,
                           "config_path": os.path.join(folder, CONFIG_NAME)})
                entries.append({"name": name, "dir": folder, "type": cfg.get("type"),
                                "has_config": has_cfg, "config": cfg, "status": st,
                                "network_address": _network_address(host, port),
                                "download": _DOWNLOADS.get(name)})
        return {"ok": True, "providers_dir": root, "lan_ip": _lan_ip(), "entries": entries}

    @router.post("/{name}")
    def create_config(name: str, body: ProviderConfigIn):
        folder = _folder(name)
        if os.path.exists(_config_path(name)):
            raise HTTPException(status_code=409, detail=f"provider '{name}' already has a config")
        os.makedirs(folder, exist_ok=True)
        cfg = default_config(name, body.type or name)
        cfg.update({"description": body.description, "enabled": bool(body.enabled),
                    "server": {**cfg["server"], **(body.server or {})},
                    "model": {**cfg["model"], **(body.model or {})},
                    "launch": {**cfg["launch"], **(body.launch or {})},
                    "auto_start": bool(body.auto_start)})
        if body.basalt:
            cfg["basalt"] = {**(cfg.get("basalt") or {}), **body.basalt}
        write_json(_config_path(name), cfg)
        added = _ensure_local_server_entry(name, cfg)
        return {"ok": True, "name": name, "config": cfg, "local_server_added": added}

    @router.put("/{name}")
    def update_config(name: str, body: ProviderConfigIn):
        folder = _folder(name)
        if not os.path.isdir(folder):
            raise HTTPException(status_code=404, detail=f"provider folder '{name}' not found")
        if body.type and body.type not in PROVIDER_TYPES:
            raise HTTPException(status_code=400,
                                detail=f"type must be one of: {', '.join(PROVIDER_TYPES)}")
        existing = read_json(_config_path(name), {}) or {}
        cfg = _merge_defaults(name, existing)
        cfg.update({"type": body.type or cfg.get("type"), "description": body.description,
                    "enabled": bool(body.enabled), "auto_start": bool(body.auto_start)})
        for key in ("server", "model", "launch"):
            merged = dict(cfg.get(key) or {})
            merged.update(getattr(body, key) or {})
            cfg[key] = merged
        if body.basalt or cfg.get("type") == "basalt":
            basalt = dict(cfg.get("basalt") or starter_defaults.basalt_run())
            basalt.update(body.basalt or {})
            cfg["basalt"] = basalt
        write_json(_config_path(name), cfg)
        return {"ok": True, "name": name, "config": cfg}

    @router.delete("/{name}")
    def delete_config(name: str):
        path = _config_path(name)
        if not os.path.exists(path):
            raise HTTPException(status_code=404, detail=f"no {CONFIG_NAME} for '{name}'")
        os.remove(path)
        return {"ok": True, "removed": path}

    # ---- download ----

    @router.post("/{name}/download")
    def start_download(name: str, body: DownloadIn):
        folder = _folder(name)
        if not os.path.isdir(folder):
            raise HTTPException(status_code=404, detail=f"provider folder '{name}' not found")
        cfg = _merge_defaults(name, read_json(_config_path(name), {}) or {})
        model = cfg["model"]
        if body.url.strip():
            model["download_url"] = body.url.strip()
        if body.filename.strip():
            model["filename"] = body.filename.strip()
        if body.path.strip():
            model["path"] = body.path.strip()
        url = str(model.get("download_url") or "").strip()
        if not url:
            raise HTTPException(status_code=400, detail="model.download_url is empty")
        target = _resolve_model_path(cfg)
        if os.path.isdir(target):
            raise HTTPException(status_code=400,
                                detail="model.filename is required when model.path is a folder")
        write_json(_config_path(name), cfg)
        if _DOWNLOADS.get(name, {}).get("state") == "running":
            raise HTTPException(status_code=409, detail="a download is already running for this provider")
        job = {"state": "running", "url": url, "path": target, "done": 0, "total": 0,
               "error": "", "started_at": time.time(), "finished_at": None}
        _DOWNLOADS[name] = job
        threading.Thread(target=_download_worker, args=(name, url, target, job),
                         daemon=True, name=f"provider-dl-{name}").start()
        return {"ok": True, "download": dict(job), "config": cfg}

    @router.get("/downloads")
    def downloads():
        return {"ok": True, "downloads": _DOWNLOADS}

    # ---- start / stop ----

    @router.post("/{name}/start")
    def start_provider(name: str):
        cfg = _merge_defaults(name, read_json(_config_path(name), {}) or {})
        if not os.path.isdir(_folder(name)):
            raise HTTPException(status_code=404, detail=f"provider folder '{name}' not found")
        st = _proc_state(name)
        if st["running"]:
            return {"ok": True, "already_running": True, "pid": st["pid"]}
        try:
            proc = start_provider_process(name, cfg)
        except Exception as e:  # noqa: BLE001 - surfaced to the UI
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"ok": True, "pid": proc.pid, "log": provider_log_path(name)}

    @router.post("/{name}/stop")
    def stop_provider(name: str):
        proc = _PROCS.get(name)
        if proc is None or proc.poll() is not None:
            _PROCS.pop(name, None)
            return {"ok": True, "running": False}
        pid = proc.pid
        try:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                kill_pid(pid)
        except Exception as e:  # noqa: BLE001 - stop must not raise
            return {"ok": False, "detail": f"{type(e).__name__}: {e}"}
        _PROCS.pop(name, None)
        return {"ok": True, "running": False, "pid": pid}

    @router.get("/{name}/log")
    def provider_log(name: str, lines: int = 120):
        path = os.path.join(_provider_logs_dir(), f"{_safe_name(name)}.log")
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                tail = f.readlines()[-max(1, min(int(lines), 2000)):]
        except OSError:
            tail = []
        return {"ok": True, "path": path, "text": "".join(tail)}

    return router


# --------------------------------------------------------------------------- command building

def _provider_cmd_prefix(provider_dir: str, cfg: dict) -> list[str]:
    """Command prefix for a built-in provider type (empty list when the binary is missing)."""
    ptype = cfg.get("type")
    if ptype == "llama":
        exe = os.path.join(provider_dir, llama_binary_name())
        return [exe] if os.path.exists(exe) else []
    if ptype == "strata":
        candidates = ("strata.cmd",) if IS_WINDOWS else ("strata", "strata.sh", "control/bin/strata")
        for rel in candidates:
            cand = os.path.join(provider_dir, *rel.split("/"))
            if os.path.exists(cand):
                return [cand]
        return []
    if ptype == "basalt":
        rel = "bin/basalt.exe" if IS_WINDOWS else "bin/basalt"
        cand = os.path.join(provider_dir, *rel.split("/"))
        return [cand] if os.path.exists(cand) else []
    return []


def _build_command(name: str, cfg: dict) -> tuple[list[str], str, dict]:
    """(argv, cwd, env) for this provider config."""
    folder = _folder(name)
    ptype = cfg.get("type")
    launch = cfg.get("launch") or {}
    server = cfg.get("server") or {}
    host = str(server.get("host") or "127.0.0.1")
    port = int(server.get("port") or DEFAULT_PORTS.get(ptype, 8090))
    model_path = _resolve_model_path(cfg)
    extra = [str(a) for a in (launch.get("args") or []) if str(a).strip()]

    custom_cmd = str(launch.get("command") or "").strip()
    if custom_cmd:
        cmd = [custom_cmd] + extra
        cwd = str(launch.get("cwd") or folder)
    elif ptype == "llama":
        prefix = _provider_cmd_prefix(folder, cfg)
        if not prefix:
            raise RuntimeError(f"llama-server binary not found in {folder}")
        if not os.path.exists(model_path):
            raise RuntimeError(f"model file not found: {model_path}")
        cmd = prefix + ["-m", model_path, "--host", host, "--port", str(port)] + extra
        cwd = folder
    elif ptype == "strata":
        prefix = _provider_cmd_prefix(folder, cfg)
        if not prefix:
            raise RuntimeError(f"strata launcher (strata.cmd / strata) not found in {folder}")
        if not os.path.exists(model_path):
            raise RuntimeError(f"model path not found: {model_path}")
        cmd = prefix + ["launch", "--model-path", model_path, "--listen", host,
                        "--port", str(port), "--yes"] + extra
        if not str(cfg.get("api_key") or "").strip():
            cmd.append("--no-api-key")
        cwd = folder
    elif ptype == "basalt":
        prefix = _provider_cmd_prefix(folder, cfg)
        if not prefix:
            raise RuntimeError(f"basalt binary not found in {folder}/bin")
        if not os.path.exists(model_path):
            raise RuntimeError(f"pack file not found: {model_path}")
        cfg_path = _write_basalt_config(name, folder, cfg, model_path, host, port)
        cmd = prefix + ["serve", "--config", cfg_path, "--host", host] + extra
        cwd = folder
    else:
        raise RuntimeError("custom provider needs launch.command (e.g. an exe in the provider folder)")

    env = dict(os.environ)
    for k, v in (launch.get("env") or {}).items():
        env[str(k)] = str(v)
    if IS_WINDOWS:
        env["PATH"] = folder + os.pathsep + os.path.join(folder, "bin") + os.pathsep + env.get("PATH", "")
    return cmd, cwd, env


def _write_basalt_config(name: str, folder: str, cfg: dict, model_path: str, host: str, port: int) -> str:
    """Write <provider>/cli/coolems-<name>.json (Basalt v2 run config).

    Values come from cfg["basalt"] (starter .bat defaults, editable in the provider config);
    model.ctx overrides max-context when set.
    """
    model = cfg.get("model") or {}
    run = {**starter_defaults.basalt_run(), **(cfg.get("basalt") or {})}
    ctx = int(model.get("ctx") or run.get("max-context") or 262144)
    cli_dir = os.path.join(folder, "cli")
    os.makedirs(cli_dir, exist_ok=True)
    path = os.path.join(cli_dir, f"coolems-{name}.json")
    payload = {
        "version": 2,
        "models": [{"model": model_path, "alias": name, "gpu": str(run["gpu"]), "kv": run["kv"],
                    "max-context": ctx, "vision": run["vision"],
                    "fit-max-tokens": bool(run["fit-max-tokens"]),
                    "max-running": int(run["max-running"]),
                    "temperature": run["temperature"],
                    "reasoning-effort": run["reasoning-effort"],
                    "presence-penalty": run["presence-penalty"],
                    "penalty-last-n": run["penalty-last-n"],
                    "answer-room": run["answer-room"]}],
        "engine": {"vram-reserve-mib": run["vram-reserve-mib"],
                   "ram-reserve-mib": run["ram-reserve-mib"],
                   "spec": run["spec"],
                   "stall-seconds": run["stall-seconds"],
                   "ple-io": run["ple-io"]},
        "server": {"host": host, "port": port},
    }
    write_json(path, payload)
    return path


# --------------------------------------------------------------------------- download

def _download_worker(name: str, url: str, target: str, job: dict) -> None:
    """Stream *url* into *target*.part (resumes when the server allows Range), then rename."""
    part = target + ".part"
    try:
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        existing = os.path.getsize(part) if os.path.exists(part) else 0
        headers = {"User-Agent": "COOLEMS-SERVER/1.0"}
        if existing:
            headers["Range"] = f"bytes={existing}-"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as resp:
            status = getattr(resp, "status", 200)
            mode = "ab" if (existing and status == 206) else "wb"
            if mode == "wb":
                existing = 0
            length = resp.headers.get("Content-Length")
            job["total"] = int(length) + existing if (length and length.isdigit()) else 0
            job["done"] = existing
            with open(part, mode) as f:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    job["done"] += len(chunk)
        os.replace(part, target)
        job["state"] = "done"
    except Exception as e:  # noqa: BLE001 - surfaced to the UI
        job["state"] = "error"
        job["error"] = f"{type(e).__name__}: {e}"
    finally:
        job["finished_at"] = time.time()

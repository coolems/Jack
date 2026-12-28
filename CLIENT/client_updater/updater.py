"""Frozen update flow: pull every SERVER-owned file, wipe the old ones, write the stamp.

Reads only preserved files (settings.json, .api_client_keys.json, and the legacy
client_files.txt written by older SERVERs) and talks to the same /ws/client endpoint
the client uses:

    auth -> client_update_begin -> client_update_started {final_hash, total_files, keep}
         -> wipe every file in CLIENT that the keep list does not protect
         -> for seq 1..total: client_update_next -> client_update_file -> staging
         -> client_update_next {total+1} -> client_update_complete {final_hash}
         -> move staged files into place, write client_version.txt, remove pending.json

Direct addresses from settings.json are tried first (same LAN), then the relay when the
user enabled it (settings.json 'use_relay') and its TLS is trusted. Any failure leaves
pending.json in place: the next launch re-runs the whole update (wipe + pull). Standard
library only.
"""

import base64
import json
import os
import shutil
import ssl
import time

from .ws_min import WebSocket

DEFAULT_DIRECT_PORT = 8080
DEFAULT_RELAY_PORT = 8443
CONNECT_TIMEOUT = 5.0
REQUEST_TIMEOUT = 60.0

PENDING_FILE = "pending.json"
STAMP_FILE = "client_version.txt"
FILES_FILE = "client_files.txt"
STAGING_PARTS = (".temp", "update", "staging")

# Never sent, never written, never wiped from a server frame (same set the SERVER excludes).
PROTECTED_DIRS = frozenset({
    "client_updater", ".temp", "certs", "logs", "venv", "__pycache__",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".git", "node_modules", "runtimes",
    "webview_data",
})
PRESERVED_NAMES = frozenset({
    "settings.json", ".api_client_keys.json", "addons.json", "mcp_servers.json",
    "search_engines.json", STAMP_FILE, FILES_FILE, PENDING_FILE,
})
EXCLUDED_SUFFIXES = (
    ".db", ".db-wal", ".db-shm", ".db-journal", ".sqlite", ".sqlite3",
    ".pyc", ".pyo", ".log", ".tmp",
)


class UpdateError(Exception):
    """A failed update step - pending.json stays, the next launch retries."""


# ----- preserved config ----------------------------------------------------------

def read_json(path: str):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def read_settings(root: str) -> dict:
    try:
        data = read_json(os.path.join(root, "client_config", "settings.json"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def read_api_key(root: str) -> str:
    """The API key from the preserved .api_client_keys.json (list of rows or one row)."""
    try:
        data = read_json(os.path.join(root, "client_config", ".api_client_keys.json"))
    except (OSError, ValueError):
        return ""
    rows = data if isinstance(data, list) else [data]
    for row in reversed(rows):
        if isinstance(row, dict):
            key = row.get("key")
            if isinstance(key, str) and key.strip() and not key.startswith("PASTE_YOUR_API_KEY"):
                return key.strip()
    return ""


def _normalize_addresses(value) -> list[str]:
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, list):
        items = value
    else:
        return []
    out = []
    for item in items:
        if not isinstance(item, str):
            continue
        addr = item.strip()
        if not addr:
            continue
        if "://" in addr:
            addr = addr.split("://", 1)[1]
        addr = addr.rstrip("/")
        if addr and addr not in out:
            out.append(addr)
    return out


def _split_host_port(address: str, default_port: int) -> tuple:
    host, port = address, default_port
    if address.count(":") == 1 and not address.startswith("["):
        host, _, port_s = address.partition(":")
        port = int(port_s) if port_s.isdigit() else default_port
    return host, port


# ----- TLS -----------------------------------------------------------------------

def _verifying_context(root: str) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    for name in ("server_ca.crt", "ca.crt", "server.crt"):
        cafile = os.path.join(root, "certs", name)
        if os.path.isfile(cafile):
            try:
                ctx.load_verify_locations(cafile=cafile)
                break
            except Exception:
                pass
    ctx.check_hostname = False     # LAN addresses do not match cert CN/SAN (same as the client)
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def _unverified_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def build_candidates(settings: dict, root: str) -> list:
    """Ordered connection candidates: direct addresses first, then the relay.

    Each item: {kind, host, port, ssl_context, pin}. Direct addresses come first. The relay
    candidate mirrors the user's own decision (settings.json 'use_relay' must be true) and
    its TLS is fail-closed (CA verify or pin from settings.json); skipped otherwise.
    """
    candidates = []
    addresses = _normalize_addresses(settings.get("server_addresses"))
    for a in _normalize_addresses(settings.get("server_address")):
        if a not in addresses:
            addresses.append(a)
    direct_verify = bool(settings.get("direct_verify_ssl_certs", False))
    direct_pin = str(settings.get("direct_cert_pin_fingerprint") or "").strip()
    for addr in addresses:
        host, port = _split_host_port(addr, DEFAULT_DIRECT_PORT)
        if direct_pin.startswith("sha256/"):
            # (2026-12-18 H1) exact-fingerprint pin for the DIRECT link (same settings.json
            # value the main client reads); the pin is the whole trust decision, so the
            # chain check stays off (mirrors the relay-pin candidate below).
            ctx, pin = _unverified_context(), direct_pin
        elif direct_verify:
            ctx, pin = _verifying_context(root), ""
        else:
            ctx, pin = _unverified_context(), ""
        candidates.append({"kind": "direct", "host": host, "port": port,
                           "ssl_context": ctx, "pin": pin})

    relay_host = str(settings.get("relay_host") or "").strip()
    if settings.get("use_relay") is True and relay_host:
        try:
            relay_port = int(str(settings.get("relay_port") or "").strip() or DEFAULT_RELAY_PORT)
        except ValueError:
            relay_port = DEFAULT_RELAY_PORT
        verify = bool(settings.get("relay_verify_ssl_certs", False))
        pin = str(settings.get("relay_cert_pin_fingerprint") or "").strip()
        if verify:
            candidates.append({"kind": "relay", "host": relay_host, "port": relay_port,
                               "ssl_context": _verifying_context(root), "pin": ""})
        elif pin.startswith("sha256/"):
            candidates.append({"kind": "relay", "host": relay_host, "port": relay_port,
                               "ssl_context": _unverified_context(), "pin": pin})
        # neither -> fail closed: the relay is not offered
    return candidates


def _connect_first(candidates: list, log=print):
    last_error = None
    for cand in candidates:
        log(f"[UPDATER] Connecting ({cand['kind']}) {cand['host']}:{cand['port']} ...")
        ws = WebSocket(cand["host"], cand["port"], "/ws/client",
                       ssl_context=cand["ssl_context"], timeout=CONNECT_TIMEOUT,
                       pin=cand.get("pin", ""))
        try:
            ws.connect()
            ws.sock.settimeout(REQUEST_TIMEOUT)
            log(f"[UPDATER] Connected ({cand['kind']}).")
            return ws
        except Exception as e:
            last_error = e
            log(f"[UPDATER]   failed: {type(e).__name__}: {e}")
            try:
                ws.close()
            except Exception:
                pass
    raise UpdateError(f"could not reach the SERVER over any configured address: {last_error}")


# ----- frame helpers ---------------------------------------------------------------

def _send(conn, frame: dict) -> None:
    conn.send_text(json.dumps(frame))


def _recv(conn) -> dict:
    raw = conn.recv_text()
    if raw is None:
        raise UpdateError("SERVER closed the connection")
    try:
        frame = json.loads(raw)
    except ValueError:
        raise UpdateError("SERVER sent a non-JSON frame")
    if not isinstance(frame, dict):
        raise UpdateError("SERVER sent an unexpected frame")
    if frame.get("type") == "client_update_error":
        raise UpdateError("SERVER: " + str(frame.get("message", "update error")))
    return frame


def _expect(conn, wanted: str) -> dict:
    while True:
        frame = _recv(conn)
        if frame.get("type") == wanted:
            return frame


def _auth(conn, api_key: str) -> dict:
    _send(conn, {"type": "auth", "api_key": api_key, "role_type": "client"})
    while True:
        frame = _recv(conn)
        t = frame.get("type")
        if t == "auth_ok":
            return frame
        if t == "error":
            raise UpdateError("SERVER rejected the auth: " + str(frame.get("message", "")))


# ----- paths -----------------------------------------------------------------------

def safe_relpath(rel):
    """Validated relative POSIX path, or None when it is unsafe / protected."""
    if not isinstance(rel, str):
        return None
    rel = rel.replace("\\", "/").strip()
    if not rel or rel.startswith("/"):
        return None
    if ":" in rel.split("/")[0]:              # drive letter / URI scheme
        return None
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    low = [p.lower() for p in parts]
    if low[0] in PROTECTED_DIRS or any(p in PROTECTED_DIRS for p in low[:-1]):
        return None
    if low[-1] in PRESERVED_NAMES:
        return None
    if low[-1].endswith(EXCLUDED_SUFFIXES):
        return None
    return "/".join(parts)


def _local(root: str, rel: str) -> str:
    return os.path.join(root, *rel.split("/"))


def wipe_old_files(root: str, log=print) -> list:
    """Delete exactly the paths the previous install listed in client_files.txt."""
    try:
        with open(os.path.join(root, FILES_FILE), "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    deleted = []
    for line in lines:
        rel = safe_relpath(line.strip())
        if not rel:
            continue
        full = _local(root, rel)
        if os.path.isfile(full):
            try:
                os.remove(full)
                deleted.append(rel)
            except OSError as e:
                log(f"[UPDATER] Could not remove {rel}: {e}")
    log(f"[UPDATER] Removed {len(deleted)} old file(s).")
    return deleted


def parse_keep_spec(value):
    """Validated keep spec from client_update_started, or None when absent (old SERVER).

    {'dirs': [str], 'names': [str], 'suffixes': [str]} - any missing/invalid part
    makes the whole spec unusable and the legacy wipe_old_files path is used instead.
    """
    if not isinstance(value, dict):
        return None
    out = {}
    for key in ("dirs", "names", "suffixes"):
        items = value.get(key)
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            return None
        out[key] = tuple(i.lower() for i in items)
    return out


def wipe_not_kept(root: str, spec: dict, log=print) -> list:
    """Delete every file in CLIENT that the keep spec (plus the hardcoded sets) keeps.

    The keep spec travels in client_update_started, so the wipe rules follow the
    SERVER version instead of a frozen list on disk.
    """
    dirs = PROTECTED_DIRS | set(spec["dirs"])
    names = PRESERVED_NAMES | set(spec["names"])
    suffixes = tuple(spec["suffixes"]) + EXCLUDED_SUFFIXES
    deleted = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in dirs]
        for name in filenames:
            low = name.lower()
            if low in names or low.endswith(suffixes):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                os.remove(full)
                deleted.append(rel)
            except OSError as e:
                log(f"[UPDATER] Could not remove {rel}: {e}")
    log(f"[UPDATER] Removed {len(deleted)} old file(s).")
    return deleted


def _decode(frame: dict) -> bytes:
    encoding = frame.get("encoding")
    content = frame.get("content")
    if not isinstance(content, str):
        raise UpdateError(f"file frame without content: {frame.get('path')!r}")
    if encoding == "utf-8":
        return content.encode("utf-8")
    if encoding == "base64":
        try:
            return base64.b64decode(content)
        except Exception as e:
            raise UpdateError(f"bad base64 for {frame.get('path')!r}: {e}")
    raise UpdateError(f"unknown encoding {encoding!r} for {frame.get('path')!r}")


# ----- main flow -------------------------------------------------------------------

def run_update(root: str, connect=None, log=print, progress_every: int = 25) -> str:
    """Run the whole update against *root* (the CLIENT folder). Returns the final hash."""
    connect = connect or _connect_first
    settings = read_settings(root)
    api_key = read_api_key(root)
    if not api_key:
        raise UpdateError("no API key found in client_config/.api_client_keys.json")
    candidates = build_candidates(settings, root)
    if not candidates:
        raise UpdateError("no SERVER address configured in client_config/settings.json")

    log("[UPDATER] Starting CLIENT update ...")
    conn = connect(candidates, log)
    staging = os.path.join(root, *STAGING_PARTS)
    try:
        _auth(conn, api_key)
        _send(conn, {"type": "client_update_begin"})
        started = _expect(conn, "client_update_started")
        total = int(started.get("total_files") or 0)
        final_hash = str(started.get("final_hash") or "")
        if not final_hash:
            raise UpdateError("SERVER did not send a final hash")
        log(f"[UPDATER] SERVER offers {total} file(s), version {final_hash[:16]}")

        shutil.rmtree(staging, ignore_errors=True)
        os.makedirs(staging, exist_ok=True)
        keep = parse_keep_spec(started.get("keep"))
        if keep is None:
            wipe_old_files(root, log=log)      # older SERVER: wipe its client_files.txt list
        else:
            wipe_not_kept(root, keep, log=log)

        received = []
        for seq in range(1, total + 1):
            _send(conn, {"type": "client_update_next", "seq": seq})
            frame = _expect(conn, "client_update_file")
            if int(frame.get("seq") or 0) != seq:
                raise UpdateError(f"file seq mismatch: asked {seq}, got {frame.get('seq')!r}")
            rel = safe_relpath(frame.get("path"))
            if not rel:
                raise UpdateError(f"unsafe path from SERVER: {frame.get('path')!r}")
            data = _decode(frame)
            dest = _local(staging, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(data)
            if rel == "desktop.py":
                # Launcher first: a crash from here on leaves the pending check in place.
                with open(_local(root, rel), "wb") as f:
                    f.write(data)
            received.append(rel)
            if seq % progress_every == 0 or seq == total:
                log(f"[UPDATER] {seq}/{total} file(s)")

        # Asking for the file after the last one tells the SERVER the list is consumed.
        _send(conn, {"type": "client_update_next", "seq": total + 1})
        done = _expect(conn, "client_update_complete")
        if str(done.get("final_hash") or "") != final_hash:
            raise UpdateError("SERVER final hash changed during the update")

        # Everything received: move staged files into place.
        for rel in received:
            src = _local(staging, rel)
            dst = _local(root, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(src, dst)

        with open(os.path.join(root, STAMP_FILE), "w", encoding="utf-8", newline="\n") as f:
            f.write(final_hash + "\n")

        try:
            os.remove(os.path.join(root, PENDING_FILE))
        except OSError:
            pass
        shutil.rmtree(staging, ignore_errors=True)
        log(f"[UPDATER] Update complete: {len(received)} file(s), version {final_hash[:16]}")
        return final_hash
    finally:
        try:
            conn.close()
        except Exception:
            pass


def clear_staging(root: str) -> None:
    """Remove the staging folder after a failed attempt (pending.json stays)."""
    shutil.rmtree(os.path.join(root, *STAGING_PARTS), ignore_errors=True)


def timestamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")

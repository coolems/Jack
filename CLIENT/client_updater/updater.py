"""Frozen update flow: green light -> wipe -> pull in place -> write the stamp.

Reads only preserved files (settings.json, .api_client_keys.json, client_version.txt
and the legacy client_files.txt written by older SERVERs) and talks to the same
/ws/client endpoint the client uses:

    auth {client_hash} -> green light (auth_ok verdict, or client_version_check on
    the relay path) -> client_update_begin -> client_update_started
         -> wipe every file in CLIENT that the keep list does not protect
         -> for seq 1..total: client_update_next -> client_update_file -> write
            DIRECTLY to its final path, verifying size + sha256 when sent
         -> client_update_next {total+1} -> client_update_complete {final_hash}
         -> write client_version.txt, remove pending.json

No file is deleted before the green light passes. Any failure leaves pending.json
in place: the next launch re-runs the whole wipe + pull. Standard library only.
"""

import base64
import hashlib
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
SNAPSHOT_ENV = "COOLEMS_UPDATER_SNAPSHOT"

# Never sent, never written, never wiped from a server frame (same set the SERVER excludes).
PROTECTED_DIRS = frozenset({
    "client_updater", ".temp", "certs", "logs", "venv", "__pycache__",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".git", "node_modules", "runtimes",
    "webview_data",
})
# Exact POSIX prefixes that are never owned, never sent, never wiped (OCR runtime).
PROTECTED_PREFIXES = ("providers/llama",)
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


class UpToDate(Exception):
    """SERVER hash equals the local stamp: stale pending.json, no update needed."""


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


def read_stamp(root: str) -> str:
    """The stamp that travelled with this CLIENT copy ('' when missing)."""
    try:
        with open(os.path.join(root, STAMP_FILE), "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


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
    """IPv6-safe host/port split: '[::1]:8080' -> ('::1', 8080), 'host:8080' -> ('host', 8080)."""
    address = address.strip()
    if address.startswith("["):
        end = address.find("]")
        if end != -1:
            host = address[1:end]
            rest = address[end + 1:]
            if rest.startswith(":") and rest[1:].isdigit():
                return host, int(rest[1:])
            return host, default_port
    if address.count(":") == 1:
        host, _, port_s = address.partition(":")
        return host, int(port_s) if port_s.isdigit() else default_port
    return address, default_port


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


def _pin_from_pem_file(root: str, pin: str) -> str:
    """Resolve a pin given as a .pem/.crt path to 'sha256/<base64>' (stdlib DER hash).

    Returns '' when the value is not a readable certificate file.
    """
    if not (pin.endswith(".pem") or pin.endswith(".crt")):
        return ""
    candidates = [pin]
    if not os.path.isabs(pin):
        candidates.append(os.path.join(root, pin))
        candidates.append(os.path.join(root, "certs", os.path.basename(pin)))
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        start = text.find("-----BEGIN CERTIFICATE-----")
        if start == -1:
            continue
        start = text.find("\n", start)
        if start == -1:
            continue
        end = text.find("-----END CERTIFICATE-----", start)
        if end == -1:
            continue
        try:
            der = base64.b64decode("".join(text[start + 1:end].split()))
        except Exception:
            continue
        return "sha256/" + base64.b64encode(hashlib.sha256(der).digest()).decode("ascii")
    return ""


def _resolve_pin(root: str, value) -> str:
    """A 'sha256/...' pin as-is, a .pem/.crt path resolved to one, otherwise ''."""
    pin = str(value or "").strip()
    if pin.startswith("sha256/"):
        return pin
    return _pin_from_pem_file(root, pin)


def _direct_verify(settings: dict) -> bool:
    """Direct TLS verify: COOLEMS_DIRECT_VERIFY_SSL_CERTS env wins, then settings.json."""
    env = os.environ.get("COOLEMS_DIRECT_VERIFY_SSL_CERTS", "").strip().lower()
    if env:
        return env in ("1", "true", "yes", "on")
    return bool(settings.get("direct_verify_ssl_certs", False))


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
    direct_verify = _direct_verify(settings)
    direct_pin = _resolve_pin(root, settings.get("direct_cert_pin_fingerprint"))
    for addr in addresses:
        host, port = _split_host_port(addr, DEFAULT_DIRECT_PORT)
        if direct_pin:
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
        pin = _resolve_pin(root, settings.get("relay_cert_pin_fingerprint"))
        if verify:
            candidates.append({"kind": "relay", "host": relay_host, "port": relay_port,
                               "ssl_context": _verifying_context(root), "pin": ""})
        elif pin:
            candidates.append({"kind": "relay", "host": relay_host, "port": relay_port,
                               "ssl_context": _unverified_context(), "pin": pin})
        # neither -> fail closed: the relay is not offered
    return candidates


def _connect_first(candidates: list, log=print, api_key: str = "", local_stamp: str = ""):
    """Connect + auth on the first candidate that works; fail over on auth rejection too.

    Returns (conn, auth_frame). Auth happens before any wipe, so failing over is safe.
    """
    if not api_key:
        raise UpdateError("no API key - refusing to connect unauthenticated")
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
            auth_frame = _auth(ws, api_key, local_stamp)
            return ws, auth_frame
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


def _auth(conn, api_key: str, local_stamp: str = "") -> dict:
    _send(conn, {"type": "auth", "api_key": api_key, "role_type": "client",
                 "client_hash": local_stamp})
    while True:
        frame = _recv(conn)
        t = frame.get("type")
        if t == "auth_ok":
            return frame
        if t == "error":
            raise UpdateError("SERVER rejected the auth: " + str(frame.get("message", "")))


def _green_light(conn, auth_frame: dict, local_stamp: str) -> str:
    """Require a SERVER verdict that an update is needed. Returns the SERVER hash.

    Direct auth_ok carries the verdict; the relay path needs client_version_check.
    A frame without verdict fields is not a green light. Raises UpToDate when the
    SERVER hash equals the local stamp (stale pending.json).
    """
    verdict = auth_frame if isinstance(auth_frame, dict) else {}
    if "client_update_required" not in verdict and "client_hash" not in verdict:
        _send(conn, {"type": "client_version_check", "client_hash": local_stamp,
                     "req_id": "updater-green-light"})
        verdict = _expect(conn, "client_version_response")
    if "client_update_required" not in verdict and "client_hash" not in verdict:
        raise UpdateError("SERVER gave no version verdict (no green light)")
    server_hash = str(verdict.get("client_hash") or "")
    if verdict.get("client_update_required") is False or (server_hash and server_hash == local_stamp):
        raise UpToDate("SERVER version matches this copy - no update needed")
    if not server_hash:
        raise UpdateError("SERVER gave no client_hash in its version verdict")
    return server_hash


# ----- paths -----------------------------------------------------------------------

def _is_under_protected_prefix(rel: str) -> bool:
    low = rel.lower()
    return any(low == p or low.startswith(p + "/") for p in PROTECTED_PREFIXES)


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
    joined = "/".join(parts)
    if _is_under_protected_prefix(joined):
        return None
    return joined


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

    {'dirs', 'names', 'suffixes'} are required lists; 'prefixes' is optional
    (old SERVERs omit it - the hardcoded floor still protects providers/llama).
    """
    if not isinstance(value, dict):
        return None
    out = {}
    for key in ("dirs", "names", "suffixes"):
        items = value.get(key)
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            return None
        out[key] = tuple(i.lower() for i in items)
    prefixes = value.get("prefixes", [])
    if not isinstance(prefixes, list) or not all(isinstance(i, str) for i in prefixes):
        return None
    out["prefixes"] = tuple(p.lower().replace("\\", "/").strip("/") for p in prefixes)
    return out


def wipe_not_kept(root: str, spec: dict, log=print) -> list:
    """Delete every file in CLIENT that the keep spec (plus the hardcoded floor) keeps.

    The keep spec travels in client_update_started, so the wipe rules follow the
    SERVER version instead of a frozen list on disk. The floor (protected dirs,
    preserved names, suffixes, providers/llama prefix) can never be removed by
    a buggy keep spec. Empty directories left behind are pruned.
    """
    dirs = PROTECTED_DIRS | set(spec["dirs"])
    names = PRESERVED_NAMES | set(spec["names"])
    suffixes = tuple(spec["suffixes"]) + EXCLUDED_SUFFIXES
    prefixes = set(spec.get("prefixes", ())) | set(PROTECTED_PREFIXES)
    deleted = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in dirs]
        for name in filenames:
            low = name.lower()
            if low in names or low.endswith(suffixes):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if any(rel.lower() == p or rel.lower().startswith(p + "/") for p in prefixes):
                continue
            try:
                os.remove(full)
                deleted.append(rel)
            except OSError as e:
                log(f"[UPDATER] Could not remove {rel}: {e}")
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        if os.path.abspath(dirpath) == os.path.abspath(root):
            continue
        rel_parts = os.path.relpath(dirpath, root).split(os.sep)
        if any(p.lower() in PROTECTED_DIRS for p in rel_parts):
            continue
        try:
            os.rmdir(dirpath)
        except OSError:
            pass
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


def _verify_file(frame: dict, data: bytes) -> None:
    """Verify size + sha256 when the SERVER sent them (extra fields, old updaters ignore)."""
    size = frame.get("size")
    if size is not None:
        try:
            if int(size) != len(data):
                raise UpdateError(f"size mismatch for {frame.get('path')!r}: "
                                  f"expected {size}, got {len(data)}")
        except (TypeError, ValueError):
            raise UpdateError(f"bad size field for {frame.get('path')!r}: {size!r}")
    sha = frame.get("sha256")
    if isinstance(sha, str) and sha:
        if hashlib.sha256(data).hexdigest() != sha.lower():
            raise UpdateError(f"sha256 mismatch for {frame.get('path')!r}")


# ----- main flow -------------------------------------------------------------------

def _emit(progress, phase: str, done: int = 0, total: int = 0, current: str = "", detail: str = "") -> None:
    if progress is not None:
        try:
            progress(phase, done, total, current, detail)
        except Exception:
            pass


def run_update(root: str, connect=None, log=print, progress_every: int = 25,
               progress=None) -> str:
    """Run the whole update against *root* (the CLIENT folder). Returns the final hash.

    Raises UpToDate when the SERVER already matches the local stamp (pending.json
    is removed before raising, so a stale request never retries).
    """
    connect = connect or _connect_first
    settings = read_settings(root)
    api_key = read_api_key(root)
    if not api_key:
        raise UpdateError("no API key found in client_config/.api_client_keys.json")
    local_stamp = read_stamp(root)
    candidates = build_candidates(settings, root)
    if not candidates:
        raise UpdateError("no SERVER address configured in client_config/settings.json")

    _emit(progress, "checking", detail="Reading preserved config")
    log("[UPDATER] Starting CLIENT update ...")
    conn = None
    try:
        if connect is _connect_first:
            result = connect(candidates, log, api_key, local_stamp)
        else:
            result = connect(candidates, log)
        if isinstance(result, tuple):
            conn, auth_frame = result
        else:
            conn = result
            auth_frame = _auth(conn, api_key, local_stamp)
        try:
            server_hash = _green_light(conn, auth_frame, local_stamp)
        except UpToDate:
            try:
                os.remove(os.path.join(root, PENDING_FILE))
            except OSError:
                pass
            raise
        _emit(progress, "green_light", detail=f"SERVER offers version {server_hash[:16]}")
        log(f"[UPDATER] Green light: SERVER version {server_hash[:16]} "
            f"(this copy: {(local_stamp or 'none')[:16]})")

        _send(conn, {"type": "client_update_begin"})
        started = _expect(conn, "client_update_started")
        try:
            total = int(started.get("total_files") or 0)
        except (TypeError, ValueError):
            raise UpdateError(f"bad total_files in client_update_started: {started.get('total_files')!r}")
        final_hash = str(started.get("final_hash") or "")
        if not final_hash:
            raise UpdateError("SERVER did not send a final hash")
        if final_hash == local_stamp:
            try:
                os.remove(os.path.join(root, PENDING_FILE))
            except OSError:
                pass
            raise UpToDate("SERVER stream matches this copy - no update needed")
        if total <= 0:
            raise UpdateError(f"SERVER offered an empty update (total_files={total})")
        log(f"[UPDATER] SERVER offers {total} file(s), version {final_hash[:16]}")

        _emit(progress, "wiping", detail="Removing old files")
        keep = parse_keep_spec(started.get("keep"))
        if keep is None:
            wipe_old_files(root, log=log)      # older SERVER: wipe its client_files.txt list
        else:
            wipe_not_kept(root, keep, log=log)

        received = []
        downloaded_bytes = 0
        for seq in range(1, total + 1):
            _emit(progress, "downloading", seq - 1, total, detail=f"File {seq}/{total}")
            _send(conn, {"type": "client_update_next", "seq": seq})
            frame = _expect(conn, "client_update_file")
            try:
                got_seq = int(frame.get("seq") or 0)
            except (TypeError, ValueError):
                got_seq = None
            if got_seq != seq:
                raise UpdateError(f"file seq mismatch: asked {seq}, got {frame.get('seq')!r}")
            rel = safe_relpath(frame.get("path"))
            if not rel:
                raise UpdateError(f"unsafe path from SERVER: {frame.get('path')!r}")
            data = _decode(frame)
            _verify_file(frame, data)
            dest = _local(root, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(data)
            received.append(rel)
            downloaded_bytes += len(data)
            if seq % progress_every == 0 or seq == total:
                log(f"[UPDATER] {seq}/{total} file(s)")
            _emit(progress, "downloading", seq, total, rel, f"{downloaded_bytes} bytes")

        _emit(progress, "verifying", detail="Confirming final hash")
        _send(conn, {"type": "client_update_next", "seq": total + 1})
        done = _expect(conn, "client_update_complete")
        if str(done.get("final_hash") or "") != final_hash:
            raise UpdateError("SERVER final hash changed during the update")

        with open(os.path.join(root, STAMP_FILE), "w", encoding="utf-8", newline="\n") as f:
            f.write(final_hash + "\n")

        try:
            os.remove(os.path.join(root, PENDING_FILE))
        except OSError:
            pass
        _emit(progress, "done", len(received), total, detail=f"Version {final_hash[:16]}")
        log(f"[UPDATER] Update complete: {len(received)} file(s), version {final_hash[:16]}")
        return final_hash
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def clear_staging(root: str) -> None:
    """Remove the legacy staging folder after a failed attempt (pending.json stays)."""
    shutil.rmtree(os.path.join(root, *STAGING_PARTS), ignore_errors=True)


def timestamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")

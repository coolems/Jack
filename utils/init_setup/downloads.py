"""Download engine - resumable streaming with progress + size verification."""

import http.client
import os
import re
import ssl
import shutil
import socket
import sys
import time
import urllib.error
import urllib.request
import zipfile
from contextlib import closing

from .errors import InitError
from .ui import human, ok, warn


class DownloadBlockedBySsl(InitError):
    """The download could not even start because TLS certificate verification failed.

    The user's BROWSER can usually still reach the URL (Windows has its own CA store),
    so callers may offer a manual-download fallback instead of telling the user to fix
    Python's certificates. Carries the underlying error in ``cause``.
    """

    def __init__(self, message: str, cause: BaseException | None = None):
        super().__init__(message)
        self.cause = cause


def _http_get(url: str, resume_from: int = 0) -> tuple[int, int | None, object]:
    """Open *url* (following redirects). Returns (status, content_length, response)."""
    req = urllib.request.Request(url, headers={
        "User-Agent": f"coolems-init/1.0 (python-urllib)",
        **({"Range": f"bytes={resume_from}-"} if resume_from > 0 else {}),
    })
    try:
        resp = urllib.request.urlopen(req, timeout=120)
    except urllib.error.HTTPError as e:
        return e.code, None, e
    try:
        total = resp.headers.get("Content-Length")
        return resp.status, int(total) if total is not None else None, resp
    except ValueError as e:
        resp.close()
        raise OSError("Invalid Content-Length") from e


def _root_cause(e: Exception):
    """Unwrap URLError.reason and __cause__ chain down to the real underlying error."""
    cause = e.reason if isinstance(e, urllib.error.URLError) and getattr(e, "reason", None) else e
    seen = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        yield cause
        cause = getattr(cause, "__cause__", None)


def _is_no_internet(e: Exception) -> bool:
    """True when the failure is a DNS/name-resolution problem (machine offline)."""
    for cause in _root_cause(e):
        if isinstance(cause, socket.gaierror):
            return True
        low = str(cause).lower()
        if ("getaddrinfo" in low or "name or service not known" in low
                or re.search(r"errno\s*11001", low)          # Windows WSAHOST_NOT_FOUND (not any '11001' substring)
                or "temporary failure in name resolution" in low):
            return True
    return False


def _is_ssl_error(e: Exception) -> bool:
    """True when the failure is an SSL/TLS certificate problem (not a network drop)."""
    for cause in _root_cause(e):
        if isinstance(cause, ssl.SSLError):
            return True
        low = str(cause).lower()
        if "certificate_verify_failed" in low or "ssl certificate" in low:
            return True
    return False


def _offline_error(label: str, part: str) -> InitError:
    lines = [
        f"{label}: NO INTERNET CONNECTION - the download server could not be reached",
        "(name resolution failed, which usually means this machine is offline).",
        "  [!] Check your network/Wi-Fi (try opening https://github.com in a browser),",
        f"      then re-run init. Nothing was lost - any partial file kept at {part}",
        "      will be resumed automatically where it stopped.",
    ]
    return InitError("\n".join(lines))


def _error_text(cause: BaseException) -> str:
    """Human text of an error (OSError-family keeps its 'msg' arg, not the code)."""
    args = getattr(cause, "args", None) or ()
    if len(args) > 1 and isinstance(args[0], int):
        return str(args[1])
    if len(args) == 1:
        return str(args[0])
    return str(cause)


def _ssl_error(label: str, part: str, e: Exception) -> DownloadBlockedBySsl:
    root = next(iter(_root_cause(e)), e)
    msg = _error_text(root)
    low = msg.lower()
    if "unable to get local issuer certificate" in low or "missing ca certificates" in low:
        fix = [
            "  [!] Python on this machine cannot find its CA certificate bundle.",
            "      (This does NOT affect your web browser - only Python's downloads.)",
        ]
    else:
        fix = [
            "  [!] The server's certificate could not be validated. If you are behind a",
            "      corporate proxy / firewall that inspects HTTPS traffic, ask your IT team",
            "      to install their root CA into Windows - init will then work as-is.",
        ]
    lines = [f"{label}: SSL certificate verification failed ({msg})."] + fix + [
        f"  [!] Nothing was lost - any partial file kept at {part} will be resumed automatically."
    ]
    return DownloadBlockedBySsl("\n".join(lines), cause=e)


def _net_fail_error(label: str, part: str, e: Exception) -> InitError:
    return InitError(
        f"{label}: download failed after 5 tries ({e}). "
        f"Partial file kept at {part} - fix the network and re-run init to resume."
    )


def _handle_net_error(e: Exception, label: str, part: str, attempts: int) -> None:
    """Classify a download failure. Raises InitError for deterministic problems,
    otherwise prints a warning and sleeps before retrying (returns None)."""
    if sys.stdout.isatty():
        print()
    if _is_no_internet(e):
        raise _offline_error(label, part) from e
    if _is_ssl_error(e):
        # Retries won't help - certificate problems are deterministic.
        raise _ssl_error(label, part, e) from e
    if attempts >= 5:
        raise _net_fail_error(label, part, e) from e
    wait_s = min(2 ** attempts, 30)
    warn(f"{label}: connection problem ({e}) - retrying in {wait_s}s (attempt {attempts}/5)")
    time.sleep(wait_s)


def download_file(url: str, dest_path: str, expected_size: int | None = None, label: str = "",
                  progress=None) -> None:
    """Download *url* to *dest_path*. Resumable via <dest>.part; verifies final size.

    Safe to re-run after a network drop - it continues where it left off.
    Failures become InitError with a human-readable message (never a raw traceback);
    SSL/TLS certificate failures specifically raise DownloadBlockedBySsl so callers can
    offer a manual-download fallback (the user's browser usually still works).
    """
    if os.path.exists(dest_path):
        if expected_size is not None and os.path.getsize(dest_path) == expected_size:
            ok(f"{label or os.path.basename(dest_path)} already present ({human(expected_size)}) - skipped")
            if progress is not None:
                try:
                    progress(expected_size, expected_size, label or os.path.basename(dest_path))
                except Exception:
                    pass
            return
        warn(f"Existing {os.path.basename(dest_path)} has wrong size "
             f"({human(os.path.getsize(dest_path))}) - re-downloading from scratch")
        os.remove(dest_path)

    part = dest_path + ".part"
    label = label or os.path.basename(dest_path)
    t0 = time.time()
    attempts = 0
    is_tty = sys.stdout.isatty()
    while True:
        attempts += 1
        have = os.path.getsize(part) if os.path.exists(part) else 0

        # ---- connect phase (retried like mid-stream drops; offline/SSL => clean error) ----
        try:
            status, total, resp = _http_get(url, resume_from=have)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            _handle_net_error(e, label, part, attempts)
            continue

        try:
            with closing(resp):
                range_header = resp.headers.get("Content-Range", "")
                if status == 416 and have:
                    if expected_size == have and range_header == f"bytes */{have}":
                        os.replace(part, dest_path)
                        ok(f"{label}: partial file was already complete ({human(have)}) - finalized")
                        return
                    os.remove(part)
                    raise OSError("Server rejected saved download offset; restarting")
                if status == 206:
                    match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)", range_header)
                    start, end, size = map(int, match.groups()) if match else (-1, -1, -1)
                    if (not have or start != have or not start <= end < size
                            or (total is not None and total != end - start + 1)
                            or (expected_size is not None and size != expected_size)):
                        if have:
                            os.remove(part)
                        raise OSError("Invalid Content-Range; restarting download")
                    mode, got = "ab", have
                    response_end = end + 1
                elif status == 200:
                    mode, got, size = "wb", 0, total
                    response_end = total if total is not None else expected_size
                else:
                    raise InitError(f"{label}: HTTP {status} from server - cannot download")

                last_draw = 0.0
                last_prog = 0.0
                with open(part, mode) as f:
                    while True:
                        chunk = resp.read(1 << 20)   # 1 MiB
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
                        now = time.time()
                        if is_tty and (now - last_draw > 0.3 or (size and got >= size)):
                            last_draw = now
                            if size:
                                pct = 100.0 * got / size
                                spd = got / max(now - t0, 0.001)
                                eta_s = (size - got) / max(spd, 1)
                                print(f"\r  [DL] {label[:34]:<34} {pct:5.1f}%  "
                                      f"{human(got)}/{human(size)}  {human(spd)}/s  ETA {int(eta_s//60):d}:{int(eta_s%60):02d}",
                                      end="", flush=True)
                            else:
                                print(f"\r  [DL] {label[:34]:<34} {human(got)}  "
                                      f"{human(got / max(now - t0, 0.001))}/s", end="", flush=True)
                        if progress is not None and (now - last_prog > 0.3 or (size and got >= size)):
                            last_prog = now
                            try:
                                progress(got, size or expected_size, label)
                            except Exception:
                                pass
                if response_end is not None and got > response_end:
                    os.remove(part)
                    raise OSError("Response exceeded its advertised size; restarting download")
                if (response_end is not None and got < response_end
                        or size is not None and got < size):
                    raise OSError("Response ended before the download was complete")
        except (OSError, http.client.HTTPException) as e:
            _handle_net_error(e, label, part, attempts)
            continue

        if is_tty:
            print()

        final_size = os.path.getsize(part)
        if size is not None and final_size != size:
            raise InitError(f"{label}: size mismatch after download ({human(final_size)} of {human(size)})")
        if expected_size is not None and final_size != expected_size:
            raise InitError(
                f"{label}: downloaded file is {final_size} bytes but the known-good size is "
                f"{expected_size}. The file was NOT installed - re-run init to retry."
            )
        os.replace(part, dest_path)
        ok(f"{label}: {human(final_size)} in {time.time() - t0:.0f}s")
        if progress is not None:
            try:
                progress(final_size, final_size, label)
            except Exception:
                pass
        return


def extract_flat(zip_path: str, target_dir: str) -> int:
    """Extract a zip FLAT into *target_dir* (strips one nesting level if present).

    Returns number of files written. Refuses to touch paths that would escape the dir.
    """
    os.makedirs(target_dir, exist_ok=True)
    count = 0
    with zipfile.ZipFile(zip_path) as zf:
        for item in zf.infolist():
            if item.is_dir():
                continue
            name = item.filename.replace("\\", "/")
            # Strip a single leading folder (e.g. "llama-b10441-bin-win-cuda-12.4-x64/llama-server.exe").
            parts = [p for p in name.split("/") if p not in ("", ".", "..")]
            if len(parts) > 1:
                parts = parts[1:]
            if not parts or any(p.startswith("..") for p in parts):
                continue
            dest = os.path.join(target_dir, *parts)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with zf.open(item) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    return count


def extract_flat_tar(tar_path: str, target_dir: str) -> int:
    """Extract a .tar.gz FLAT into *target_dir* (strips one shared top-level folder).

    Linux llama.cpp release archives wrap every file in one folder
    (llama-b10441-bin-ubuntu-x64/...). Same rule as extract_flat(): strip that level so
    the llama-server binary sits DIRECTLY in target_dir. Refuses path escapes; regular
    files only (links are skipped). Returns the number of files written.
    """
    import tarfile

    os.makedirs(target_dir, exist_ok=True)
    count = 0
    with tarfile.open(tar_path, "r:*") as tf:
        members = [m for m in tf.getmembers() if m.isfile()]
        names = [m.name.replace("\\", "/") for m in members]
        tops = {n.split("/")[0] for n in names if "/" in n}
        strip = len(tops) == 1 and all("/" in n for n in names if n)
        for m, name in zip(members, names):
            parts = [p for p in name.split("/") if p not in ("", ".", "..")]
            if strip:
                parts = parts[1:]
            if not parts:
                continue
            dest = os.path.join(target_dir, *parts)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            src = tf.extractfile(m)
            if src is None:
                continue
            with src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            try:
                os.chmod(dest, m.mode & 0o777)
            except OSError:
                pass
            count += 1
    return count

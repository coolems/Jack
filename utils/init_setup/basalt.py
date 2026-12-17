"""Basalt engine install - the prebuilt release archive into <providers>/basalt.

Same layout the upstream README describes: unpack basalt-vX.Y.Z-<platform> into the
provider folder (bin/, serve/, tools/, data/, docs/, pyproject.toml, uv.lock), write
.basalt_version, then make the server's Python environment (.venv) with `uv sync` or a
Python 3.12+ venv + requirements.txt. Idempotent: an installed binary is skipped.
"""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.request

from .downloads import download_file, extract_flat, extract_flat_tar
from .errors import InitError
from .paths import ROOT, read_providers_dir

BASALT_REPO = "jesdga95/basalt"
RELEASES_API = f"https://api.github.com/repos/{BASALT_REPO}/releases?per_page=30"
BASALT_VERSION_FILE = ".basalt_version"


def basalt_home() -> str:
    """<providers>/basalt - the Basalt engine tree (bin/basalt, serve/, ...)."""
    return os.path.join(read_providers_dir(), "basalt")


def basalt_binary_name() -> str:
    return "basalt.exe" if os.name == "nt" else "basalt"


def basalt_binary_path() -> str:
    return os.path.join(basalt_home(), "bin", basalt_binary_name())


def basalt_installed() -> bool:
    """True when bin/basalt (bin/basalt.exe) is in place."""
    return os.path.exists(basalt_binary_path())


def _asset_suffix() -> str:
    """Release archive suffix for this OS/CPU (docs/platforms.md: Release archives)."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    arm = machine in ("arm64", "aarch64")
    if system == "windows":
        return "windows-arm64.zip" if arm else "windows-x64.zip"
    if system == "linux":
        return "linux-arm64.tar.gz" if arm else "linux-x64.tar.gz"
    raise InitError(
        f"Basalt has no prebuilt archive for this platform ({platform.system()} "
        f"{platform.machine()}); build it from source: https://github.com/{BASALT_REPO}"
    )


def _parse_version(tag: str):
    """(major, minor, patch) for a vX.Y.Z tag, else None."""
    parts = (tag or "").strip().lstrip("vV").split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def _fetch_releases() -> list:
    req = urllib.request.Request(RELEASES_API, headers={
        "User-Agent": "coolems-server-setup", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001 - shown as InitError in the wizard
        raise InitError(f"could not read the Basalt releases from GitHub ({e})") from e
    return data if isinstance(data, list) else []


def latest_release() -> dict:
    """Newest stable release carrying an archive for this platform.

    Returns {version, tag, asset: {name, size, url, sha256}} (sha256 from the release's
    asset digest; "" when GitHub gives none).
    """
    suffix = _asset_suffix()
    best = None
    for rel in _fetch_releases():
        if rel.get("draft") or rel.get("prerelease"):
            continue
        ver = _parse_version(rel.get("tag_name") or "")
        if ver is None:
            continue
        asset = next((a for a in (rel.get("assets") or [])
                      if str(a.get("name") or "").endswith(suffix)), None)
        if asset is None:
            continue
        if best is None or ver > best["version_tuple"]:
            best = {
                "version": ".".join(str(p) for p in ver),
                "version_tuple": ver,
                "tag": rel.get("tag_name"),
                "asset": {
                    "name": asset.get("name"),
                    "size": int(asset.get("size") or 0),
                    "url": asset.get("browser_download_url"),
                    "sha256": str(asset.get("digest") or "").replace("sha256:", ""),
                },
            }
    if best is None:
        raise InitError(f"no Basalt release with a *{suffix} archive was found on GitHub")
    return best


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _find_python312() -> str | None:
    """A Python 3.12+ executable for the Basalt .venv (uv is preferred when present)."""
    candidates = []
    if sys.version_info >= (3, 12):
        candidates.append(sys.executable)
    for name in ("python3.12", "python3.13", "python3.14", "python3", "python"):
        exe = shutil.which(name)
        if exe and exe not in candidates:
            candidates.append(exe)
    for exe in candidates:
        try:
            r = subprocess.run([exe, "-c", "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"],
                               capture_output=True, timeout=20)
            if r.returncode == 0:
                return exe
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _ensure_venv(folder: str, progress=None) -> str:
    """Best-effort .venv for `basalt serve` (docs: uv sync, else Python 3.12+ venv + pip)."""
    venv = os.path.join(folder, ".venv")
    py_names = ("Scripts/python.exe",) if os.name == "nt" else ("bin/python",)
    if any(os.path.exists(os.path.join(venv, *n.split("/"))) for n in py_names):
        return ".venv already present"

    def _run(argv):
        kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        return subprocess.run(argv, cwd=folder, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, **kwargs)

    if progress:
        try:
            progress(0, 0, "basalt: Python environment (.venv)")
        except Exception:  # noqa: BLE001 - progress must never break an install
            pass
    uv = shutil.which("uv")
    if uv:
        try:
            r = _run([uv, "sync"])
            if r.returncode == 0:
                return "uv sync"
        except OSError:
            pass
    py = _find_python312()
    if py is None:
        return "no .venv - install uv or Python 3.12+ and run `uv sync` in the folder"
    try:
        r = _run([py, "-m", "venv", venv])
        if r.returncode != 0:
            return "no .venv - `python -m venv` failed: " + (r.stderr or "").strip()[:200]
        vpy = os.path.join(venv, *py_names[0].split("/"))
        requirements = os.path.join(folder, "requirements.txt")
        if os.path.exists(requirements):
            _run([vpy, "-m", "pip", "install", "--disable-pip-version-check",
                  "--quiet", "-r", requirements])
        return "venv created from requirements.txt"
    except OSError as e:
        return f"no .venv - {e}"


def install_basalt_engine(progress=None) -> dict:
    """Download + unpack the Basalt release archive into <providers>/basalt (idempotent).

    progress: optional callback(done_bytes, total_bytes, label).
    Returns {"ok": True, "skipped": bool, "path": bin/basalt, "version": x.y.z, "message"}.
    """
    target = basalt_home()
    if basalt_installed():
        return {"ok": True, "skipped": True, "path": basalt_binary_path(),
                "message": f"{basalt_binary_name()} already present in {target}"}

    rel = latest_release()
    asset = rel["asset"]
    temp_dir = os.path.join(ROOT, ".temp")
    os.makedirs(temp_dir, exist_ok=True)
    archive = os.path.join(temp_dir, asset["name"])

    download_file(asset["url"], archive, expected_size=asset["size"] or None,
                  label=asset["name"], progress=progress)

    if asset["sha256"]:
        got = _sha256(archive)
        if got.lower() != asset["sha256"].lower():
            try:
                os.remove(archive)
            except OSError:
                pass
            raise InitError(f"Basalt {rel['version']} archive sha256 mismatch "
                            f"(got {got[:12]}…, release says {asset['sha256'][:12]}…) - "
                            "the download was NOT installed")

    if asset["name"].endswith(".zip"):
        n = extract_flat(archive, target)
    else:
        n = extract_flat_tar(archive, target)
    try:
        os.remove(archive)
    except OSError:
        pass

    if os.name != "nt":
        bin_dir = os.path.join(target, "bin")
        if os.path.isdir(bin_dir):
            for name in os.listdir(bin_dir):
                p = os.path.join(bin_dir, name)
                if os.path.isfile(p):
                    try:
                        os.chmod(p, os.stat(p).st_mode | 0o111)
                    except OSError:
                        pass

    if not basalt_installed():
        raise InitError(f"{basalt_binary_name()} is missing after extraction of "
                        f"{asset['name']} - not a Basalt release tree")

    with open(os.path.join(target, BASALT_VERSION_FILE), "w", encoding="utf-8", newline="\n") as f:
        f.write(rel["version"] + "\n")

    venv_msg = _ensure_venv(target, progress=progress)
    return {"ok": True, "skipped": False, "path": basalt_binary_path(),
            "version": rel["version"], "venv": venv_msg,
            "message": f"Basalt {rel['version']} installed into {target} "
                       f"({n} files, {venv_msg})"}

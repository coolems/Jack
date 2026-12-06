r"""Basalt provider setup - binaries into providers/basalt/code/, packs into models/.

Layout contract (same idea as llama's code/ refactor): every Basalt runtime file lives
under providers/basalt/code/ (code/bin/basalt.exe keeps the release archive's own tree),
packs (.basalt) live under providers/basalt/models/. Nothing here ever MOVES or deletes a
file - when a legacy flat bin\ serve\ tools\ data\ docs\ tree still exists it is only
COPied, so a RUNNING basalt.exe (files locked against deletion/rename but readable) keeps
working; on machines where that tree was already erased, code/ IS the install.

Init never asks about WHICH engine to use: gpu.choose_engine() decides from nvidia-smi
(RTX 5090-class -> basalt). When basalt is chosen its binaries are mirrored and the
default packs are downloaded automatically (a byte-identical local copy anywhere known
is reused instead of re-downloaded).
"""

import json
import os
import re
import shutil
import urllib.request

from .constants import (BASALT_CODE_DIRNAME, BASALT_CODE_FOLDERS, BASALT_GH_REPO,
                        BASALT_LOCAL_PACK_SOURCES, BASALT_MODELS_DIRNAME, BASALT_PACKS,
                        BASALT_PROVIDER_DIRNAME, basalt_release_zip_url)
from .downloads import download_file, extract_flat
from .errors import InitError
from .paths import ROOT
from .ui import human, info, ok, warn


def basalt_home() -> str:
    """providers/basalt - the Basalt provider root (same base as llama's)."""
    return os.path.join(ROOT, "providers", BASALT_PROVIDER_DIRNAME)


def basalt_present() -> bool:
    """True when this machine has a Basalt install folder at all."""
    return os.path.isdir(basalt_home())


def code_dir() -> str:
    """providers/basalt/code - where every Basalt runtime file lives."""
    return os.path.join(basalt_home(), BASALT_CODE_DIRNAME)


def server_exe_path(code_root: bool = True) -> str:
    """Full path of bin/basalt.exe inside code/ (or the legacy flat bin/)."""
    base = code_dir() if code_root else basalt_home()
    return os.path.join(base, "bin", "basalt.exe")


def resolve_server_exe() -> str:
    """The exe this machine should run: code/bin/basalt.exe when mirrored, else legacy bin/.

    Mirrors path_utils._get_code_dir()'s legacy fallback for llama - a pre-refactor
    install keeps working until its admin restarts and cleans up the flat copies.
    """
    exe = server_exe_path()
    if os.path.isfile(exe):
        return exe
    return server_exe_path(code_root=False)


def read_installed_version() -> str:
    """Version recorded in .basalt_version ('' when unknown)."""
    try:
        with open(os.path.join(basalt_home(), ".basalt_version"), encoding="utf-8") as f:
            return f.readline().strip()
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# Binaries -> code/  (COPY ONLY - the running engine must never be disturbed)
# ---------------------------------------------------------------------------

def _copy_tree(src: str, dst: str) -> tuple[int, int]:
    """Copy *src* into *dst* without deleting anything. Returns (copied, skipped_bytes).

    Files that cannot be opened for reading (locked by the running engine on some AV
    setups) are counted and reported instead of aborting - a partial code/ is better
    than killing the init run; the updater re-mirrors cleanly after a restart.
    """
    copied = skipped = 0
    for root, _dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        target_root = os.path.normpath(os.path.join(dst, rel)) if rel != "." else dst
        os.makedirs(target_root, exist_ok=True)
        for name in files:
            s = os.path.join(root, name)
            d = os.path.join(target_root, name)
            try:
                shutil.copy2(s, d)
                copied += 1
            except OSError:
                skipped += 1
    return copied, skipped


def copy_binaries_to_code(force: bool = False) -> None:
    """Mirror bin/ serve/ tools/ data/ docs/ from providers/basalt/ into code/. COPY ONLY.

    Never removes or renames anything in either tree, so a running basalt.exe (which
    holds its own files locked against deletion) is untouched. Re-running refreshes
    whatever changed; force=True ignores the 'already mirrored' shortcut.
    """
    home = basalt_home()
    dst = code_dir()
    exe_src = os.path.join(home, "bin", "basalt.exe")   # legacy flat tree, if it still exists
    version = read_installed_version()
    marker = os.path.join(dst, ".basalt_build")
    if not force and os.path.isfile(server_exe_path()) and os.path.isfile(marker):
        with open(marker, encoding="utf-8") as f:
            recorded = f.read().strip()
        if recorded == version:
            ok(f"Basalt binaries already in providers\\{BASALT_PROVIDER_DIRNAME}\\code\\ "
               f"(v{version}) - nothing to do")
            return
    if not os.path.isfile(exe_src):
        # Post-refactor installs have no flat tree: code\ IS the install. When code\ already
        # holds an engine just refresh the marker; otherwise fetch the newest release into it.
        if os.path.isfile(server_exe_path()):
            with open(marker, "w", encoding="utf-8") as f:
                f.write((version or "?") + "\n")
            ok(f"Basalt engine already in providers\\{BASALT_PROVIDER_DIRNAME}\\code\\ "
               f"(v{version or '?'}) - nothing to copy")
            return
        info(f"No Basalt engine in providers\\{BASALT_PROVIDER_DIRNAME}\\code\\ - "
             f"downloading the newest release into it ...")
        mirror_latest_release_into_code()
        return

    info(f"Copying Basalt runtime folders ({', '.join(BASALT_CODE_FOLDERS)}) into "
         f"providers\\{BASALT_PROVIDER_DIRNAME}\\code\\ ...")
    total_copied = total_skipped = 0
    for folder in BASALT_CODE_FOLDERS:
        src = os.path.join(home, folder)
        if not os.path.isdir(src):
            continue
        copied, skipped = _copy_tree(src, os.path.join(dst, folder))
        total_copied += copied
        total_skipped += skipped
    for name in ("LICENSE", "THIRD_PARTY_LICENSES", "README.md"):
        s = os.path.join(home, name)
        if os.path.isfile(s):
            try:
                shutil.copy2(s, os.path.join(dst, name))
            except OSError:
                pass

    with open(marker, "w", encoding="utf-8") as f:
        f.write((version or "?") + "\n")
    ok(f"Copied {total_copied} file(s) into providers\\{BASALT_PROVIDER_DIRNAME}\\code\\"
       + (f" ({total_skipped} locked/unreadable file(s) skipped - re-run after restarting Basalt)"
          if total_skipped else ""))
    if total_skipped:
        warn("Some running-engine files could not be read while copying. Restart Basalt and run "
             "ZZZ_BASALT_UPDATE.bat (or init again) so code/ gets a complete mirror.")


# ---------------------------------------------------------------------------
# Updater path: newest GitHub release -> mirror ONLY into code/ (never the flat tree)
# ---------------------------------------------------------------------------

def latest_release_tag() -> str:
    """Newest published non-prerelease tag of the Basalt repo ('vX.Y.Z'), via the redirect."""
    req = urllib.request.Request(
        f"https://github.com/{BASALT_GH_REPO}/releases/latest",
        headers={"User-Agent": "coolems-init/1.0"}, method="HEAD")
    try:
        resp = urllib.request.urlopen(req, timeout=30)
    except Exception as e:
        raise InitError(f"Cannot reach github.com/{BASALT_GH_REPO} ({e}). Check the network and retry.") from e
    loc = resp.headers.get("Location", "") or resp.geturl()
    resp.close()
    m = _TAG_RE.search(loc)
    if not m:
        raise InitError(f"github.com/{BASALT_GH_REPO} lists no usable release (redirect: {loc or 'none'}).")
    return m.group(1)


_TAG_RE = re.compile(r"/tag/v?(\d+\.\d+\.\d+)")

def mirror_latest_release_into_code() -> str:
    """Download the newest windows-x64 archive and mirror its runtime folders into code/.

    COPY-ONLY contract (same as copy_binaries_to_code): the legacy flat bin\\ serve\\ ...
    are never deleted or overwritten, so a running engine keeps working. Returns the new
    version string that now lives in code\\.
    """
    dst = code_dir()
    current = read_installed_version()
    tag = latest_release_tag()
    ver = tag.lstrip("v")
    if current == ver and os.path.isfile(os.path.join(dst, "bin", "basalt.exe")):
        ok(f"code\\ already holds the newest release (v{ver}) - nothing to do")
        return ver

    info(f"Newest Basalt release: {tag} (installed here: v{current or '?'})")
    url = basalt_release_zip_url(tag)
    zip_path = os.path.join(ROOT, ".temp", f"basalt-{ver}-windows-x64.zip")
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    download_file(url, zip_path, label=f"basalt-{ver}-windows-x64.zip")

    extract_dir = os.path.join(ROOT, ".temp", "basalt_update_extract")
    shutil.rmtree(extract_dir, ignore_errors=True)
    os.makedirs(extract_dir, exist_ok=True)
    n_files = extract_flat(zip_path, extract_dir)   # strips one nesting level if present
    src = extract_dir
    if not os.path.isfile(os.path.join(src, "bin", "basalt.exe")):
        for entry in os.listdir(extract_dir):       # archive may nest under one folder
            cand = os.path.join(extract_dir, entry)
            if os.path.isfile(os.path.join(cand, "bin", "basalt.exe")):
                src = cand
                break
    if not os.path.isfile(os.path.join(src, "bin", "basalt.exe")):
        shutil.rmtree(extract_dir, ignore_errors=True)
        raise InitError("The downloaded archive carries no bin/basalt.exe - not a Basalt release tree.")

    total_copied = 0
    for folder in BASALT_CODE_FOLDERS:
        s = os.path.join(src, folder)
        if not os.path.isdir(s):
            continue
        copied, _skipped = _copy_tree(s, os.path.join(dst, folder))
        total_copied += copied
    with open(os.path.join(dst, ".basalt_build"), "w", encoding="utf-8") as f:
        f.write(ver + "\n")
    try:
        os.remove(zip_path)
    except OSError:
        pass
    shutil.rmtree(extract_dir, ignore_errors=True)
    ok(f"Mirrored {total_copied} file(s) of v{ver} into providers\\{BASALT_PROVIDER_DIRNAME}\\code\\ "
       f"(from {n_files} extracted)")
    return ver


# ---------------------------------------------------------------------------
# Packs -> models/  (resumable; reuses byte-identical local copies; NO prompts at init)
# ---------------------------------------------------------------------------

def pack_present(fname: str, size: int) -> bool:
    """True when the default pack already sits complete in providers/basalt/models/."""
    dest = os.path.join(basalt_home(), BASALT_MODELS_DIRNAME, fname)
    return os.path.isfile(dest) and os.path.getsize(dest) == size


def find_local_pack_copy(size: int) -> str | None:
    """First known local path holding a byte-identical copy of the pack ('' -> none)."""
    for p in BASALT_LOCAL_PACK_SOURCES:
        try:
            if os.path.isfile(p) and os.path.getsize(p) == size:
                return p
        except OSError:
            continue
    return None


def download_default_packs() -> None:
    """Download every constants.BASALT_PACKS entry into providers/basalt/models/. Resumable.

    A byte-identical local copy listed in BASALT_LOCAL_PACK_SOURCES is COPIED instead of
    re-downloaded (the source file is never moved or deleted).
    """
    models_root = os.path.join(basalt_home(), BASALT_MODELS_DIRNAME)
    os.makedirs(models_root, exist_ok=True)
    for label, repo, fname, size in BASALT_PACKS:
        dest = os.path.join(models_root, fname)
        info(f"Basalt pack [{label}] {fname} ({human(size)}) -> providers\\{BASALT_PROVIDER_DIRNAME}\\models\\")
        _download_resumable(repo, fname, dest, size)


def _download_resumable(repo: str, fname: str, dest: str, expected_size: int) -> None:
    """Resumable streaming download via the shared init engine (Range resume + retries)."""
    if os.path.exists(dest) and os.path.getsize(dest) == expected_size:
        ok(f"{fname}: already present ({human(expected_size)}) - skipped")
        return
    local = find_local_pack_copy(expected_size)
    if local:
        info(f"Reusing local copy {local} (byte-identical) - copying instead of downloading ...")
        tmp = dest + ".part"
        try:
            shutil.copy2(local, tmp)
            os.replace(tmp, dest)
            ok(f"{fname}: copied from local source ({human(expected_size)})")
            return
        except OSError as e:
            warn(f"Local copy could not be used ({e}) - falling back to the download.")
            try:
                os.remove(tmp)
            except OSError:
                pass
    url = f"https://huggingface.co/{repo}/resolve/main/{fname}?download=true"
    try:
        download_file(url, dest, expected_size=expected_size, label=fname)
    except Exception as e:                       # keep the partial file for the next run
        raise InitError(
            f"{fname}: {e}\n"
            f"      Partial progress is kept - re-run init to continue where it stopped."
        ) from e


# ---------------------------------------------------------------------------
# Node config defaults (called by wiring.py; never overwrites an existing file)
# ---------------------------------------------------------------------------

def write_default_node_config() -> None:
    """Write DEFAULT settings for the local Basalt node (config/basalt_node.json).

    Mirrors llama's config/llama_node.json contract: sane defaults, admin configs win.
    The starter bat reads this file only for port/display purposes - the run config in
    cli/ stays what ZZZ_BASALT_CLI_*.bat writes.
    """
    import socket

    path = os.path.join(ROOT, "config", "basalt_node.json")
    if os.path.exists(path):
        ok("config/basalt_node.json: already present (admin/custom) - kept as-is")
        return
    cfg = {
        "name": socket.gethostname(),
        "exe": server_exe_path(),
        "run_config_dir": os.path.join(basalt_home(), "cli"),
        "bind": "0.0.0.0",
        "port": 8088,
        "auto_start": False,   # Basalt packs are huge; the admin starts them explicitly.
    }
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
        ok("config/basalt_node.json: default node written (Basalt nodes start explicitly)")
    except OSError as e:
        warn(f"Could not write config/basalt_node.json ({e})")
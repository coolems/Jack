"""llama.cpp binaries - auto-installed into providers/llama/code/ (NO prompts at init).

Init never asks how to get the binaries: when llama-server.exe is missing the pinned build
is downloaded automatically and extracted FLAT into providers/llama/code/. Manual-download
instructions are printed ONLY as a fallback when Python's TLS stack cannot reach GitHub or
the extraction somehow fails - then we block until the user places the file by hand.
"""

import os
import time

from .constants import (CODE_DIRNAME, CUDART_ZIP_124, CUDART_ZIP_SIZE, LLAMA_BUILD,
                        GH_RELEASE_BASE, LLAMA_ZIP_CPU, LLAMA_ZIP_CPU_SIZE,
                        LLAMA_ZIP_CUDA, LLAMA_ZIP_CUDA_SIZE)
from .downloads import DownloadBlockedBySsl, download_file, extract_flat
from .errors import InitError
from .paths import ROOT
from .ui import human, info, ok, warn


def code_dir() -> str:
    """providers/llama/code - where every downloaded llama file lives (flat layout)."""
    return os.path.join(ROOT, "providers", "llama", CODE_DIRNAME)


def server_exe_path() -> str:
    """Full path of llama-server.exe inside the code folder."""
    return os.path.join(code_dir(), "llama-server.exe")


def _wait_for_manual_llama(exe: str) -> None:
    """Block until the user has placed llama-server.exe in *exe*'s folder (or quits).

    Only reachable on the manual fallback paths - normal init runs fully automatic.
    """
    print()
    while not os.path.exists(exe):
        try:
            raw = input(f"  Waiting for you... when llama-server.exe is in place press Enter to check (or 'q' to quit): ").strip()
        except EOFError:
            raise InitError("Aborted - put llama-server.exe into providers/llama/code/ and re-run init.")
        if raw.lower() == "q":
            raise InitError("Aborted - put llama-server.exe into providers/llama/code/ and re-run init (it will then skip this step).")
        time.sleep(1)
    ok(f"Found {exe}")


GH_RELEASE_PAGE = f"https://github.com/ggml-org/llama.cpp/releases/tag/{LLAMA_BUILD}"


def _manual_instructions(gpu_mode: bool) -> None:
    """Print where to get the binaries by hand and exactly where to unzip them."""
    print()
    info("Download a recent Windows x64 build here (we pin " + LLAMA_BUILD + "):")
    info(f"   https://github.com/ggml-org/llama.cpp/releases  -> release {LLAMA_BUILD}")
    if gpu_mode:
        info(f"   Pick the CUDA asset for your toolkit version, e.g.: {LLAMA_ZIP_CUDA}")
        # The pinned zip already bundles the CUDA runtime DLLs; older/newer releases may not.
        need_cudart_hint = ("If that build does NOT include cublas/cudart 12.* DLLs, also download "
                            f"{CUDART_ZIP_124} and extract it into the same folder.")
    else:
        info("   No NVIDIA GPU detected - any CPU build works, but keep the pinned one for parity:")
        info(f"   {GH_RELEASE_PAGE}")
        need_cudart_hint = ""
    info("Then extract the zip contents FLAT into:  providers\\llama\\code\\")
    info("   (so llama-server.exe sits DIRECTLY in that folder - no subfolder).")
    if need_cudart_hint:
        warn(need_cudart_hint)
    warn(f"IMPORTANT: newer builds must still support --spec-type draft-mtp and --fit. "
         f"If unsure, pick {LLAMA_BUILD}.")


def _write_build_marker(ls_dir: str) -> None:
    """Record which pinned build now lives in code/ (providers/llama/code/.llama_build)."""
    try:
        with open(os.path.join(ls_dir, ".llama_build"), "w", encoding="utf-8") as f:
            f.write(f"{LLAMA_BUILD}\n")
    except OSError:
        pass


def install_llama_libs(gpu_name: str | None, force: bool = False) -> None:
    """Install the pinned llama.cpp build into providers/llama/code/ - fully automatic.

    force=True re-downloads even when llama-server.exe already exists (used by the updater).
    """
    ls_dir = code_dir()
    os.makedirs(ls_dir, exist_ok=True)
    exe = server_exe_path()
    if os.path.exists(exe) and not force:
        ok(f"llama-server.exe already present in providers/llama/code/ - nothing to do "
           f"(run ZZZ_LLAMA_UPDATE.bat there any time to upgrade)")
        return

    gpu_mode = gpu_name is not None
    root = ROOT
    temp_dir = os.path.join(root, ".temp")
    os.makedirs(temp_dir, exist_ok=True)
    zip_name = "llama-b10441-bin-win-cuda-12.4-x64.zip" if gpu_mode else "llama-b10441-bin-win-cpu-x64.zip"
    zip_url = LLAMA_ZIP_CUDA if gpu_mode else LLAMA_ZIP_CPU
    zip_size = LLAMA_ZIP_CUDA_SIZE if gpu_mode else LLAMA_ZIP_CPU_SIZE
    zip_path = os.path.join(temp_dir, zip_name)

    info(f"Downloading llama.cpp {LLAMA_BUILD} ({'CUDA 12.4' if gpu_mode else 'CPU'} build, ~{human(zip_size)})...")
    try:
        download_file(zip_url, zip_path, expected_size=zip_size, label=zip_name)
    except DownloadBlockedBySsl as e:
        # Python's TLS verification fails on this machine (missing CA bundle / MITM proxy),
        # but the user's BROWSER usually still works - point him to a manual download.
        print()
        warn(str(e))
        _manual_instructions(gpu_mode)
        _wait_for_manual_llama(exe)
        return

    n = extract_flat(zip_path, ls_dir)
    ok(f"Extracted {n} files into providers/llama/code/ (flat layout)")
    try:
        os.remove(zip_path)                      # reclaim the ~1.3 GB zip now that it is extracted
    except OSError:
        pass

    # CUDA runtime DLLs - only needed when the machine has no CUDA 12 toolkit yet.
    if gpu_mode:
        need_cudart = not any(
            d.startswith(("cublas64_12", "cudart64_12")) for d in os.listdir(ls_dir) if d.endswith(".dll")
        )
        if need_cudart:
            info("No CUDA 12 runtime DLLs found - downloading cudart-llama (CUDA 12.4, ~373 MB)...")
            cudart_zip = os.path.join(temp_dir, "cudart-llama-bin-win-cuda-12.4-x64.zip")
            download_file(CUDART_ZIP_124, cudart_zip, expected_size=CUDART_ZIP_SIZE, label="cudart 12.4")
            n2 = extract_flat(cudart_zip, ls_dir)
            ok(f"Extracted {n2} CUDA runtime files into providers/llama/code/")
            try:
                os.remove(cudart_zip)
            except OSError:
                pass

    if not os.path.exists(exe):
        raise InitError("llama-server.exe is still missing after extraction - check the zip contents and re-run init.")
    _write_build_marker(ls_dir)
    ok("llama.cpp binaries installed into providers/llama/code/")
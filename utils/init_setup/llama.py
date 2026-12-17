"""llama.cpp binaries - download the pinned build for this platform into <providers>/llama.

Windows: win-cuda-12.4 zip (GPU) or win-cpu zip, plus the cudart zip when the CUDA 12
runtime DLLs are missing. Linux x64: ubuntu-vulkan tar.gz (GPU) or ubuntu-x64 tar.gz.
All assets come from the pinned release LLAMA_BUILD (verified sizes/hashes upstream).
"""

import os
import platform
import shutil

from .constants import (
    CUDART_ZIP_124, CUDART_ZIP_SIZE, LLAMA_BUILD,
    LLAMA_TAR_UBUNTU_CPU, LLAMA_TAR_UBUNTU_CPU_SIZE,
    LLAMA_TAR_UBUNTU_VULKAN, LLAMA_TAR_UBUNTU_VULKAN_SIZE,
    LLAMA_ZIP_CPU, LLAMA_ZIP_CPU_SIZE, LLAMA_ZIP_CUDA, LLAMA_ZIP_CUDA_SIZE,
)
from .downloads import DownloadBlockedBySsl, download_file, extract_flat, extract_flat_tar
from .errors import InitError
from .paths import ROOT, read_providers_dir


def llama_home() -> str:
    """<providers>/llama - where the llama.cpp binaries + models live."""
    return os.path.join(read_providers_dir(), "llama")


def llama_binary_name() -> str:
    return "llama-server.exe" if os.name == "nt" else "llama-server"


def _asset_for_platform(gpu_mode: bool):
    """(url, size, archive filename, kind) for this platform + GPU mode."""
    if os.name == "nt":
        if gpu_mode:
            return (LLAMA_ZIP_CUDA, LLAMA_ZIP_CUDA_SIZE,
                    "llama-b10441-bin-win-cuda-12.4-x64.zip", "zip")
        return LLAMA_ZIP_CPU, LLAMA_ZIP_CPU_SIZE, "llama-b10441-bin-win-cpu-x64.zip", "zip"

    if platform.system() == "Linux" and platform.machine().lower() in ("x86_64", "amd64"):
        if gpu_mode:
            return (LLAMA_TAR_UBUNTU_VULKAN, LLAMA_TAR_UBUNTU_VULKAN_SIZE,
                    "llama-b10441-bin-ubuntu-vulkan-x64.tar.gz", "tar")
        return (LLAMA_TAR_UBUNTU_CPU, LLAMA_TAR_UBUNTU_CPU_SIZE,
                "llama-b10441-bin-ubuntu-x64.tar.gz", "tar")

    raise InitError(
        f"No pinned llama.cpp asset for this platform ({platform.system()} {platform.machine()}). "
        f"Download a {LLAMA_BUILD} build from https://github.com/ggml-org/llama.cpp/releases and "
        f"extract it flat into {llama_home()}."
    )


def install_llama_binaries(gpu_name: str | None, progress=None) -> dict:
    """Download + extract the pinned llama.cpp build into <providers>/llama (idempotent).

    progress: optional callback(done_bytes, total_bytes, label).
    Returns {"ok": True, "skipped": bool, "path": exe, "message": str}.
    """
    target = llama_home()
    exe = os.path.join(target, llama_binary_name())
    if os.path.exists(exe):
        return {"ok": True, "skipped": True, "path": exe,
                "message": f"{llama_binary_name()} already present in {target}"}

    gpu_mode = gpu_name is not None
    url, size, fname, kind = _asset_for_platform(gpu_mode)
    temp_dir = os.path.join(ROOT, ".temp")
    os.makedirs(temp_dir, exist_ok=True)
    archive = os.path.join(temp_dir, fname)

    try:
        download_file(url, archive, expected_size=size, label=fname, progress=progress)
    except DownloadBlockedBySsl as e:
        raise InitError(f"{e}\n  Fix Python's TLS certificates or download {url} manually "
                        f"and extract it flat into {target}.") from e

    if kind == "zip":
        n = extract_flat(archive, target)
    else:
        n = extract_flat_tar(archive, target)
    try:
        os.remove(archive)
    except OSError:
        pass

    # Windows CUDA: the cudart Dlls are a separate zip when no CUDA 12 toolkit is installed.
    if os.name == "nt" and gpu_mode:
        need_cudart = not any(
            d.startswith(("cublas64_12", "cudart64_12"))
            for d in os.listdir(target) if d.endswith(".dll")
        )
        if need_cudart:
            cudart_zip = os.path.join(temp_dir, "cudart-llama-bin-win-cuda-12.4-x64.zip")
            download_file(CUDART_ZIP_124, cudart_zip, expected_size=CUDART_ZIP_SIZE,
                          label="cudart 12.4", progress=progress)
            extract_flat(cudart_zip, target)
            try:
                os.remove(cudart_zip)
            except OSError:
                pass

    # Linux: tar archives keep the exec bit via chmod above, but ensure it for safety.
    if os.name != "nt":
        for name in os.listdir(target):
            p = os.path.join(target, name)
            if not os.path.isfile(p):
                continue
            if name == llama_binary_name() or ".so" in name:
                try:
                    os.chmod(p, os.stat(p).st_mode | 0o111)
                except OSError:
                    pass

    if not os.path.exists(exe):
        raise InitError(f"{llama_binary_name()} is missing after extraction - check the archive "
                        f"contents ({fname}) and retry setup.")
    return {"ok": True, "skipped": False, "path": exe,
            "message": f"llama.cpp {LLAMA_BUILD} installed into {target} ({n} files)"}

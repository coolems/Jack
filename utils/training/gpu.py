"""GPU / VRAM probing for the training panel (server-side).

No hard third-party dependency: the primary path parses ``nvidia-smi`` (present on any
CUDA machine), and ``psutil`` provides a graceful CPU-only fallback when there is no GPU
or no driver. The returned shape is stable so the UI/agent can rely on it regardless of
the backend that produced it:

    {
      "available": true,
      "driver": "nvidia-smi",
      "gpus": [{"index":0, "name":"...", "total_mb":..., "used_mb":..., "free_mb":...,
                "util_percent":..., "temp_c":...}],
      "total_mb": ..., "used_mb": ..., "free_mb": ..., "util_percent": ...
    }
"""

import shutil
import subprocess
from typing import Any, Dict, List, Optional

_HEADERS = ["index", "name", "memory.total", "memory.used", "memory.free",
            "utilization.gpu", "temperature.gpu"]


def _run_nvidia_smi() -> Optional[List[Dict[str, Any]]]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    query = ",".join(_HEADERS)
    try:
        out = subprocess.run(
            [exe, f"--query-gpu={query}", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    gpus: List[Dict[str, Any]] = []
    for line in out.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < len(_HEADERS):
            continue
        # GPU names can contain commas (e.g. "NVIDIA GeForce RTX 2080 Ti, Rev. A"), so
        # `parts[1]` is not the whole name. The numeric columns are always the LAST five,
        # so reassemble the name from everything between the index and those five.
        name = ",".join(parts[1:-5])
        tail = parts[-5:]
        try:
            gpus.append({
                "index": int(float(parts[0])),
                "name": name,
                "total_mb": int(float(tail[0])),
                "used_mb": int(float(tail[1])),
                "free_mb": int(float(tail[2])),
                "util_percent": int(float(tail[3])),
                "temp_c": _parse_temp(tail[4]),
            })
        except (ValueError, IndexError):
            continue
    return gpus


def _parse_temp(raw: str):
    """temperature.gpu may be '[N/A]' or a float like '43.45'."""
    v = (raw or "").strip()
    if v in ("", "[N/A]", "N/A"):
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def get_gpu_status() -> Dict[str, Any]:
    """Return a stable GPU status dict (see module docstring). Never raises."""
    gpus = _run_nvidia_smi()
    if gpus:
        total = sum(g["total_mb"] for g in gpus)
        used = sum(g["used_mb"] for g in gpus)
        free = sum(g["free_mb"] for g in gpus)
        util = int(round(sum(g["util_percent"] for g in gpus) / len(gpus))) if gpus else 0
        return {
            "available": True,
            "driver": "nvidia-smi",
            "gpus": gpus,
            "total_mb": total,
            "used_mb": used,
            "free_mb": free,
            "util_percent": util,
        }

    # No NVIDIA GPU / no driver: degrade to CPU-only reporting so the panel still answers.
    cpu = _cpu_fallback()
    return {
        "available": False,
        "driver": "psutil" if cpu else "none",
        "gpus": [],
        "total_mb": 0,
        "used_mb": 0,
        "free_mb": 0,
        "util_percent": 0,
        "cpu": cpu,
    }


def _params_from_name(base: str) -> float:
    """Approximate parameter count from a base model repo/id string."""
    b = (base or "").lower()
    if "70b" in b or "72b" in b:
        return 70e9
    if "32b" in b:
        return 32e9
    if "27b" in b:
        return 27e9
    if "14b" in b:
        return 14e9
    if "9b" in b:
        return 9e9
    if "8b" in b or "7b" in b:
        return 8e9
    if "4b" in b:
        return 4e9
    if "3b" in b:
        return 3e9
    if "2b" in b:
        return 2e9
    if "1b" in b:
        return 1e9
    return 7e9


def estimate_vram_gb(config: Optional[Dict[str, Any]] = None) -> float:
    """Rough peak-VRAM estimate for a training config (no torch import).

    This is a planning number for the VRAM start gate, not a guarantee. QLoRA/LoRA use
    the existing per-size heuristic scaled by sequence length and method. FFT is
    computed from parameter count: ~10 bytes/param with adamw_8bit (bf16 weights + fp32
    grads + 8-bit Adam states + residual) plus an activation allowance, because full
    fine-tuning is dominated by optimizer states rather than the quantized weights.
    """
    config = config or {}
    base = (config.get("base_model") or "").lower()
    seq = int(config.get("max_seq_length") or 2048)
    method = (config.get("method") or "qlora").lower()

    if method == "fft":
        params = _params_from_name(base)
        activations_gb = 2.0 * max(1.0, seq / 2048.0)
        return round(params * 10.0 / 1e9 + activations_gb, 1)

    if "70b" in base or "72b" in base:
        base_gb = 40.0
    elif "32b" in base:
        base_gb = 28.0
    elif "27b" in base:
        base_gb = 24.0
    elif "14b" in base:
        base_gb = 17.0
    elif "9b" in base:
        base_gb = 13.0
    elif "4b" in base or "3b" in base or "2b" in base or "1b" in base:
        base_gb = 9.0
    else:
        base_gb = 16.0

    base_gb *= max(1.0, seq / 2048.0)
    if method == "lora":
        base_gb *= 1.6
    return round(base_gb, 1)


def gpu_gate(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """VRAM start gate: estimated need vs current free VRAM, with a recommendation."""
    status = get_gpu_status()
    need_gb = estimate_vram_gb(config)
    reserve_gb = 1.5
    free_gb = status.get("free_mb", 0) / 1024.0 if status.get("available") else 0.0
    ok = bool(status.get("available") and free_gb >= need_gb + reserve_gb)
    message = ""
    if not status.get("available"):
        message = "No GPU detected on the server."
    elif ok:
        message = "Enough free VRAM to start."
    else:
        message = (f"Estimated need ~{need_gb} GB + {reserve_gb} GB reserve, "
                   f"but only ~{free_gb:.1f} GB is free. Free the GPU or pick a smaller preset.")
    return {
        "available": status.get("available"),
        "need_gb": need_gb,
        "free_gb": round(free_gb, 1),
        "reserve_gb": reserve_gb,
        "ok": ok,
        "message": message,
    }


def _cpu_fallback() -> Optional[Dict[str, Any]]:
    try:
        import psutil  # already a hard requirement of the project
    except Exception:  # pragma: no cover - defensive
        return None
    try:
        vm = psutil.virtual_memory()
        return {
            "ram_total_mb": int(vm.total // (1024 * 1024)),
            "ram_used_mb": int(vm.used // (1024 * 1024)),
            "ram_percent": vm.percent,
        }
    except Exception:  # pragma: no cover - defensive
        return None

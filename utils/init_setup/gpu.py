"""Hardware detection: GPUs (every card, VRAM, live load, architecture), RAM, CPU + the VRAM tier table."""

import ctypes
import os
import platform
import subprocess


# --------------------------------------------------------------------------- GPU

def _run_nvidia_smi(query: str, timeout: int = 8):
    """Raw nvidia-smi CSV lines (list[str]) or None when nvidia-smi is missing/fails."""
    try:
        out = subprocess.run(
            ["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    return [ln for ln in out.stdout.splitlines() if ln.strip()]


def _parse_compute_cap(raw) -> float | None:
    try:
        text = str(raw).strip().strip("[]")
        if not text or text.upper() == "N/A":
            return None
        return float(text)
    except (TypeError, ValueError):
        return None


def _name_is_blackwell(name: str) -> bool:
    """Name heuristics for Blackwell cards (used when the driver reports no compute_cap)."""
    n = (name or "").upper()
    if "BLACKWELL" in n:
        return True
    if "RTX 50" in n:                       # RTX 5050..5090 consumer Blackwell
        return True
    for token in ("B100", "B200", "GB200", "B300", "RTX PRO 6000", "RTX PRO 5000"):
        if token in n:
            return True
    return False


def is_blackwell(name: str, compute_cap) -> bool:
    """True when the card is NVIDIA Blackwell (compute capability 10.x/12.x or a known name)."""
    cc = _parse_compute_cap(compute_cap)
    if cc is not None:
        return int(cc) in (10, 12)
    return _name_is_blackwell(name)


def list_gpus() -> list[dict]:
    """Every NVIDIA GPU: index, name, vram_mb, used_mb, util_pct, compute_cap, arch. Never raises."""
    lines = _run_nvidia_smi("index,name,memory.total,memory.used,utilization.gpu,compute_cap")
    has_cc = lines is not None
    if lines is None:
        lines = _run_nvidia_smi("index,name,memory.total,memory.used,utilization.gpu")
    if lines is None:
        return []
    gpus = []
    for line in lines:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 5:
            continue
        try:
            idx = int(parts[0])
            vram = int(float(parts[2]))
            used = int(float(parts[3]))
            util = float(parts[4])
        except ValueError:
            continue
        cc = _parse_compute_cap(parts[5]) if (has_cc and len(parts) > 5) else None
        gpus.append({
            "index": idx, "name": parts[1], "vram_mb": vram, "used_mb": used,
            "util_pct": util, "compute_cap": cc,
            "arch": "blackwell" if is_blackwell(parts[1], cc) else "other",
        })
    return gpus


def detect_gpu() -> tuple[str | None, int | None]:
    """Primary GPU (name, vram_mb) or (None, None) when no NVIDIA GPU / nvidia-smi."""
    gpus = list_gpus()
    if not gpus:
        return None, None
    return gpus[0]["name"], gpus[0]["vram_mb"]


# --------------------------------------------------------------------------- RAM / CPU

def _ram_windows() -> tuple[int, int]:
    """(total_mb, available_mb) via GlobalMemoryStatusEx."""
    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    st = _MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(st)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
    return int(st.ullTotalPhys // (1024 * 1024)), int(st.ullAvailPhys // (1024 * 1024))


def _ram_linux() -> tuple[int, int]:
    """/proc/meminfo MemTotal/MemAvailable in MB."""
    total = avail = 0
    try:
        with open("/proc/meminfo", "r", encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1]) // 1024
                elif line.startswith("MemAvailable:"):
                    avail = int(line.split()[1]) // 1024
    except OSError:
        pass
    return total, avail


def ram_info() -> dict:
    """{total_mb, available_mb, used_mb}. Never raises."""
    try:
        total, avail = _ram_windows() if os.name == "nt" else _ram_linux()
    except Exception:  # noqa: BLE001 - stats must never break a status call
        total, avail = 0, 0
    return {"total_mb": total, "available_mb": avail, "used_mb": max(0, total - avail)}


def _cpu_name() -> str:
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        except Exception:  # noqa: BLE001 - fall back to platform
            pass
    else:
        try:
            with open("/proc/cpuinfo", "r", encoding="ascii", errors="replace") as f:
                for line in f:
                    if line.lower().startswith("model name"):
                        return line.split(":", 1)[1].strip()
        except OSError:
            pass
    return platform.processor() or platform.machine() or "unknown"


def cpu_info() -> dict:
    """{name, logical_cores}."""
    return {"name": _cpu_name(), "logical_cores": os.cpu_count() or 0}


def detect_hardware() -> dict:
    """Full live snapshot for the Setup tab: gpus, ram, cpu, primary gpu + arch. Never raises."""
    gpus = list_gpus()
    primary = gpus[0] if gpus else None
    arch = primary["arch"] if primary else "none"
    return {
        "gpus": gpus,
        "gpu_name": primary["name"] if primary else None,
        "vram_mb": primary["vram_mb"] if primary else None,
        "arch": arch,
        "blackwell": bool(primary and primary["arch"] == "blackwell"),
        "ram": ram_info(),
        "cpu": cpu_info(),
        "os": f"{platform.system()} {platform.release()}",
    }


# --------------------------------------------------------------------------- tiers

# GPU tiers (VRAM in MB). ctx = CONTEXT_WINDOW_TOKENS value to patch into config/config.py.
#
# (2026-11 review fix A3) Tier A is 185_000, NOT the old 181_072: config/config.py ships
# CONTEXT_WINDOW_TOKENS = 185000, and init is the ONLY thing that ever rewrites that
# constant. A fresh init on a >=28 GB card used to patch it back DOWN to 181072 while the
# shipped default says 185000 - the two numbers disagreed, and the comment in config.py
# says the value MUST equal the --ctx-size the deployed llama-server runs with (that drift
# caused the 2026-08-16 truncated tool-call crash). Tier A now equals the shipped default,
# so init leaves the constant untouched (wiring.py step 6e reports "already 185000").
def tier_for_vram(vram_mb: int | None) -> dict:
    if vram_mb is None:                      # no NVIDIA GPU found
        return {"id": "CPU", "quant": "IQ1_M", "ctx": 32768,
                "note": "no NVIDIA GPU detected - CPU mode (slow), smallest usable model"}
    gb = vram_mb / 1024.0
    if gb >= 28:
        return {"id": "A", "quant": "Q6_K",   "ctx": 185_000, "note": "~185K context"}
    if gb >= 20:
        return {"id": "B", "quant": "Q5_K_S", "ctx": 98_304,  "note": "~96K context"}
    if gb >= 13:
        return {"id": "C", "quant": "Q3_K_XL","ctx": 65_536,  "note": "~64K context"}
    if gb >= 8:
        ctx = 32_768 if vram_mb < 9_000 else 65_536
        return {"id": "D", "quant": "IQ1_M",  "ctx": ctx,     "note": "~64K context (32K under 9 GB)"}
    return {"id": "E", "quant": "IQ1_M",      "ctx": 32_768,  "note": "~32K context - tight VRAM, expect OOM risk on big chats"}

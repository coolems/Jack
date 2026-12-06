"""GPU detection + VRAM tier table + which-engine decision."""

import subprocess

from .constants import BASALT_MIN_VRAM_GB


def detect_gpu() -> tuple[str | None, int | None]:
    """Return (gpu_name, vram_mb) or (None, None) when no NVIDIA GPU / nvidia-smi."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=15,
        )
        if out.returncode == 0 and out.stdout.strip():
            name_part, mem_part = out.stdout.splitlines()[0].split(",")
            return name_part.strip(), int(mem_part.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None, None


def choose_engine(gpu_name: str | None, vram_mb: int | None) -> str:
    """Which engine init sets up on THIS machine: 'basalt' or 'llama'.

    RTX 5090-class cards (>= BASALT_MIN_VRAM_GB VRAM) run Basalt with its NVFP4 pack -
    that is the whole point of a 32 GB card. Every other card (and CPU-only machines)
    get llama.cpp with its automatic quant pick. The decision is fully automatic -
    init never asks about it.
    """
    if vram_mb is not None and vram_mb >= BASALT_MIN_VRAM_GB * 1024:
        return "basalt"
    return "llama"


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
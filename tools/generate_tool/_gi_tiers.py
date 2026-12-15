"""generate_image - GPU tier selection: probe the card, pick the model line and budget.

Same-package dep of generate_image.py, delivered by the SERVER in shared_deps; the CLIENT
loader merges every public name into the tool's exec globals.
"""

import json
import logging
import os
import subprocess

# SERVER local-dev import; on the CLIENT the loader strips it and injects the constants.
from config import IMAGE_GEN_TIER_OVERRIDE, IMAGE_SUBPROCESS_TIMEOUT

logger = logging.getLogger("COOLEMS.Tools.Generate")




# ---------------------------------------------------------------------------
# Model repos (Hugging Face, Apache 2.0 / free for commercial use). The GPU tier
# table below picks which one each machine downloads and loads.
# ---------------------------------------------------------------------------

#: High-tier text2img model - Qwen/Qwen-Image (20B MMDiT + Qwen2.5-VL-7B encoder), the
#: strongest open image model in the lineup. Runs FP8-stored with cpu offload on >= 24 GB
#: cards; also the config source for the GGUF tiers (text encoder / VAE / scheduler).
QWEN_MODEL_ID = "Qwen/Qwen-Image"

#: Multi-image edit model - Qwen-Image-Edit-2511 (QwenImageEditPlusPipeline). Accepts a
#: LIST of input images and reasons over all of them together (character / multi-person
#: consistency). Used for every img2img / multi-image call on every tier.
_QWEN_EDIT_MODEL_ID = "Qwen/Qwen-Image-Edit-2511"

#: GGUF quantized checkpoints (Apache 2.0, unsloth Dynamic 2.0). The low tier uses Q3_K_S
#: (~8.8 GB) and the mid tier Q4_K_S (~12.3 GB); the high tier uses the fp8 diffusers repo
#: above instead. Each tier downloads ONLY its own file via hf_hub_download(filename=...).
_QWEN_GGUF_REPO = "unsloth/Qwen-Image-GGUF"
_QWEN_GGUF_LOW_FILE = "qwen-image-Q3_K_S.gguf"
_QWEN_GGUF_MID_FILE = "qwen-image-Q4_K_S.gguf"

#: GGUF quantized EDIT checkpoints (same repo family, QwenImageEditPlusPipeline weights).
_QWEN_EDIT_GGUF_REPO = "unsloth/Qwen-Image-Edit-2511-GGUF"
_QWEN_EDIT_GGUF_LOW_FILE = "qwen-image-edit-2511-Q3_K_S.gguf"
_QWEN_EDIT_GGUF_MID_FILE = "qwen-image-edit-2511-Q4_K_S.gguf"


# ---------------------------------------------------------------------------
# GPU-adaptive tiering (2026-09-12 / SANA-Sprint v7 2026-09-13): probe the client PC,
# then pick model files + pipeline mode so generation is comfortable from a 6 GB
# laptop card to a 5090.
# ---------------------------------------------------------------------------

#: Every repo this tool may cache - migrate_legacy_model_cache must never move away
#: a cache that already holds ANY of these (the Qwen base, the Edit-2511 repo, and the
#: two GGUF repos).
KNOWN_MODEL_IDS = [
        QWEN_MODEL_ID,
        _QWEN_EDIT_MODEL_ID,
        _QWEN_GGUF_REPO,
        _QWEN_EDIT_GGUF_REPO,
    ]


def known_model_ids() -> list:
    """Cache ids to protect from legacy-cache migration."""
    return list(KNOWN_MODEL_IDS)

# Tier -> pipeline choice. VRAM thresholds follow MEASURED peak usage (2026-09-13):
#   * Z-Image bf16 resident peaks ~23 GB  -> only for >= 24 GB cards (5090/A6000).
#     (v6 put 16 GB cards here - they would have OOM'd; fixed in v7.)
#   * SANA-Sprint resident @<=1024px peaks ~11 GB -> fits any >= 12 GB card
#     (laptop 4080, desktop 3070/3060 12GB, laptop 4090) with headroom.
#   * SANA-Sprint + cpu offload peaks ~5.3 GB -> any smaller card; resolution clamp
#     keeps activations small (laptop 4070 8GB, laptop 3060 6GB).
TIER_MODELS = {
    "high": {
        # >= 24 GB: Qwen/Qwen-Image FP8 storage + cpu offload - the strongest open model
        # in the lineup; multi-image via the separate Edit-2511 repo (edit_model_id).
        "model_id": QWEN_MODEL_ID,
        "edit_model_id": _QWEN_EDIT_MODEL_ID,
        "dtype": "fp8",
        "offload": True,
        "max_pixels": 1760 * 992,   # = 1,745,920 px (Qwen-Image native ceiling)
        "pipeline": "qwen_image",
    },
    "mid": {
        # 12-23.9 GB: Qwen-Image in Q4_K_S GGUF (~12.3 GB transformer) + cpu offload.
        # The GGUF transformer is loaded via from_single_file and injected into a pipeline
        # built from the base repo (config_repo); multi-image uses the Edit-2511 GGUF.
        "model_id": _QWEN_GGUF_REPO,
        "gguf_file": _QWEN_GGUF_MID_FILE,
        "config_repo": QWEN_MODEL_ID,
        "edit_model_id": _QWEN_EDIT_GGUF_REPO,
        "edit_gguf_file": _QWEN_EDIT_GGUF_MID_FILE,
        "dtype": "gguf",
        "offload": True,
        "max_pixels": 1024 * 1024,
        "pipeline": "qwen_image",
    },
    "low": {
        # < 12 GB: Qwen-Image in Q3_K_S GGUF (~8.8 GB transformer) + cpu offload - the
        # smallest Qwen footprint. Same load path as mid; multi-image uses the Edit GGUF.
        "model_id": _QWEN_GGUF_REPO,
        "gguf_file": _QWEN_GGUF_LOW_FILE,
        "config_repo": QWEN_MODEL_ID,
        "edit_model_id": _QWEN_EDIT_GGUF_REPO,
        "edit_gguf_file": _QWEN_EDIT_GGUF_LOW_FILE,
        "dtype": "gguf",
        "offload": True,
        "max_pixels": 768 * 512,
        "pipeline": "qwen_image",
    },
}

#: Fallback budget (s) for offloaded first runs when the server constant is absent.
#: v21: raised 900 -> 1800 - the high tier's Qwen/Qwen-Image loads a ~40 GB FP8-stored
#: transformer through cpu offload and then runs ~50 FlowMatchEuler steps; first warm on a
#: cold page cache can exceed 900 s even on good hardware.
_OFFLOAD_TIMEOUT_FALLBACK = 1800


def probe_gpu() -> dict:
    """Probe the client's NVIDIA GPU(s) via nvidia-smi (stdlib only - no torch).

    Returns {'name', 'vram_mib', 'compute_cap'} for the GPU with the MOST total VRAM
    (multi-GPU machines pick the biggest), or {} when nvidia-smi is missing, fails or
    reports nothing usable. Callers treat an empty result as 'unknown hardware' and
    keep the legacy high-tier behavior - probing must never break generation.
    """
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,compute_cap",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
            # nvidia-smi writes UTF-8; text=True without an explicit encoding uses the
            # Windows locale default (cp1252) and raises UnicodeDecodeError in
            # subprocess's reader thread on non-Latin GPU names, which then reads as
            # 'no GPU found' and silently downgrades the tier choice.
            encoding="utf-8", errors="replace")
    except Exception as e:
        logger.debug(f"  GPU probe failed (nvidia-smi): {e}")
        return {}
    best = None
    for line in (r.stdout or "").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        name = parts[0]
        try:
            vram_mib = int(float(parts[1]))
        except ValueError:
            continue
        compute_cap = parts[2].strip() if len(parts) > 2 else ""
        if vram_mib <= 0:
            continue
        if best is None or vram_mib > best["vram_mib"]:
            best = {"name": name, "vram_mib": vram_mib, "compute_cap": compute_cap}
    return best or {}


def classify_tier(gpu_info: dict) -> str:
    """Map probed VRAM to a tier (boundaries from measured peak usage - see TIER_MODELS).

    Unknown hardware -> 'high' (the pre-tiering legacy path is preserved exactly).
    """
    if not gpu_info:
        return "high"
    vram_mib = int(gpu_info.get("vram_mib") or 0)
    if vram_mib >= 24 * 1024:
        return "high"
    if vram_mib >= 12 * 1024:
        return "mid"
    return "low"


#: Minimum VRAM (MiB) a card needs to run each tier WITHOUT OOMing - measured peak usage.
#: Used only as the SAFETY NET for IMAGE_GEN_TIER_OVERRIDE: if the user pins a tier their
#: GPU cannot afford, generate_image keeps the auto-classified tier instead of crashing.
TIER_MIN_VRAM_MIB = {
    "high": 24 * 1024,   # Qwen/Qwen-Image fp8 + cpu offload (20B MMDiT + 7B encoder)
    "mid": 12 * 1024,    # Qwen-Image Q4_K_S GGUF + cpu offload
    "low": 0,            # Qwen-Image Q3_K_S GGUF + cpu offload - fits any card
}


def _load_client_settings() -> dict:
    """The CLIENT's config/settings.json as a dict, or {} when unavailable.

     Shared by the Runtime-tab readers below (_client_image_gen_tier and
    client_image_gen_resolution). Path resolution: 1. <CWD>/client_config/settings.json
    normal CLIENT run (CWD = CLIENT dir); 2. <local_ai>/CLIENT/client_config/settings.json
    SERVER-side layout. A read problem must never break generation.
    """
    try:
        candidates = [os.path.join(os.getcwd(), "client_config", "settings.json")]
        try:
            module_dir = os.path.dirname(os.path.abspath(__file__))
            local_ai_root = os.path.dirname(os.path.dirname(module_dir))  # generate_tool -> tools -> local_ai
            candidates.append(os.path.join(local_ai_root, "CLIENT", "client_config", "settings.json"))
        except Exception:
            pass

        for candidate in candidates:
            try:
                if os.path.isfile(candidate):
                    with open(candidate, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    return data if isinstance(data, dict) else {}
            except Exception:
                continue
    except Exception as e:
        logger.debug(f"  Could not read CLIENT settings.json: {e}")
    return {}


def _client_image_gen_tier() -> str:
    """The per-machine tier pick from the CLIENT Settings UI, or ''.

    The Runtime tab writes 'image_gen_tier' into <CLIENT>/client_config/settings.json via
    POST /api/settings. This reads that file LIVE on every call - same live-read
    pattern web_search.py uses for search_engines.json - so a pick in the UI applies
    to the very next generation without any restart or SERVER round-trip.

    Returns '' when the key is absent or not a known tier name, so callers fall back
    to the SERVER-shipped constant below. A read problem must never break generation.

    """
    data = _load_client_settings()
    if not data:
        return ""
    tier = str(data.get("image_gen_tier") or "").strip().lower()
    return tier if tier in ("auto", "high", "mid", "low") else ""


def client_image_gen_resolution():
    """(width, height) the user set as DEFAULT in Settings > Runtime, or None.

     The Runtime tab stores 'image_gen_width' / 'image_gen_height' (px,
    32..4096, validated by POST /api/settings) in <CLIENT>/client_config/settings.json. Read
    LIVE on every call - a save applies to the very next generation without restart.
    Returns None for any missing/invalid value so callers keep their own defaults
    (600x400). A read problem must never break generation.
    """
    try:
        data = _load_client_settings()
        w = int(str(data.get("image_gen_width") or "").strip())
        h = int(str(data.get("image_gen_height") or "").strip())
    except (TypeError, ValueError):
        return None
    if not (32 <= w <= 4096 and 32 <= h <= 4096):
        return None
    return w, h


def tier_override() -> str:
    """The user's pinned model line, or 'auto'.

    Priority: the per-machine pick from the CLIENT Settings UI Runtime tab
    ('image_gen_tier' in <CLIENT>/client_config/settings.json - read live on every call) wins;
    when that key is absent/invalid it falls back to IMAGE_GEN_TIER_OVERRIDE, delivered
    by the SERVER via config_constants (injected exec global on the CLIENT, imported
    directly in local dev). Anything that is not a known tier name is treated as 'auto'
    with a warning - a typo must never break generation.
    """
    client_tier = _client_image_gen_tier()
    if client_tier:
        return client_tier

    v = globals().get("IMAGE_GEN_TIER_OVERRIDE")  # noqa: B009 - injected symbol by design
    if isinstance(v, str):
        t = v.strip().lower()
        if t in TIER_MODELS:
            return t
        if t and t != "auto":
            logger.warning(f"  IMAGE_GEN_TIER_OVERRIDE={v!r} is not a known tier "
                           f"(expected 'auto'|'high'|'mid'|'low') - using auto classification")
    return "auto"


def tier_config_for(tier: str) -> dict:
    """The pipeline config for a tier, preferring the SERVER-shipped manifest table.

    A legacy server's TOOL_MANIFEST (and earlier) carries no 'pipeline' field in its
    tiers - in that case the in-file TIER_MODELS is used, so new client behavior never
    depends on a manifest upgrade. Unknown tiers fall back to the safe high config.
    """
    m = globals().get("TOOL_MANIFEST")  # noqa: B009 - injected symbol by design
    if isinstance(m, dict):
        table = m.get("tier_models")
        if isinstance(table, dict) and tier in table and isinstance(table[tier], dict) \
                and table[tier].get("model_id"):
            return dict(table[tier])
    return dict(TIER_MODELS.get(tier) or TIER_MODELS["high"])


def effective_timeout(cfg: dict) -> int:
    """Subprocess budget for the generation step.

    IMAGE_SUBPROCESS_TIMEOUT - a warm resident model generates in seconds. Offloaded
    tiers (high Qwen/Qwen-Image on every call, low SANA-Sprint below 12 GB) get a larger
    budget: the first run warms slowly and, on a fresh machine, may still be finishing
    its multi-GB download here when pre-flight was skipped offline. The server constant
    IMAGE_SUBPROCESS_TIMEOUT_OFFLOAD wins when injected; otherwise the in-file fallback
    applies.
    """
    if cfg.get("offload"):
        v = globals().get("IMAGE_SUBPROCESS_TIMEOUT_OFFLOAD")  # noqa: B009
        if isinstance(v, int) and v > 0:
            return v
        return _OFFLOAD_TIMEOUT_FALLBACK
    try:
        t = IMAGE_SUBPROCESS_TIMEOUT  # noqa: F821 - injected on client / imported on server
        if isinstance(t, int) and t > 0:
            return t
    except NameError:
        pass
    return 300

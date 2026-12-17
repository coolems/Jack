"""Model catalog for the Setup tab + first-run provider wiring.

Two tables, picked by the detected GPU architecture:
  * non-Blackwell -> providers llama + strata, Unsloth GGUF quants of Qwen3.8-27B
  * Blackwell     -> providers llama + strata + basalt, the Basalt Qwen4-35B-A3B packs
                     PLUS the same GGUF table (Basalt listed first)

List order is "best for this machine first":
  * Basalt packs: the auto choice pinned first, then the quality order the docs rank them in
    (NVFP4 -> MXFP8 -> STQ 3.000 -> STQ 2.750 -> STQ 2.500).
  * GGUF quants: the auto choice (largest quant that fits VRAM) first, then the other in-VRAM
    quants largest-first, then the RAM-spill ones largest-first, then the too-big ones smallest-first.

Sizes and fit numbers come from the docs:
  * Basalt (providers/basalt/docs/models/qwen4-35b-a3b.md + docs/precision/qwen4-35b-a3b.md):
    routed experts per pack, "fixed non-expert VRAM overhead is about 4.5 GiB with DFlash 2 or
    4.0 GiB with --drafter mtp before KV cache", the 96 GB card note for MXFP8 and the 16/12/8 GB
    target tiers of the STQ packs. The NVFP4 file is 39.0 GiB, MXFP8 57.62 GiB, STQ 26.56 /
    25.62 / 24.68 GiB.
  * GGUF: the Hugging Face blob URLs built from the repo/filename pairs in constants.QUANTS
    (sizes verified via the HF tree API).
"""

from .constants import HF_OCR_REPO, OCR_FILES, QUANTS

HF_BLOB = "https://huggingface.co/{repo}/blob/main/{filename}"
HF_RESOLVE = "https://huggingface.co/{repo}/resolve/main/{filename}"

# Provider configs the wizard creates in <providers>/<name>/provider.json.
PROVIDERS_BY_ARCH = {
    "blackwell": ("llama", "strata", "basalt"),
    "other": ("llama", "strata"),
    "none": ("llama", "strata"),
}

# docs: "Fixed non-expert VRAM overhead is about 4.5 GiB with DFlash 2 ... before KV cache".
BASALT_EXPERT_OVERHEAD_GIB = 4.5

# Basalt Qwen4-35B-A3B packs.
#   experts_gib  - routed experts in VRAM (docs table), None when the docs give no number
#   min_vram_gib - GPU tier the pack needs for ALL experts in VRAM (docs)
#   rank         - quality order: 1 = best (NVFP4), then MXFP8, then the STQ packs
BASALT_QWEN4_PACKS = [
    {
        "pack": "Qwen4-35B-A3B NVFP4 (published)", "filename": "Qwen4-35B-A3B-NVFP4.basalt",
        "repo": "jesdga/Qwen4-35B-A3B-Basalt", "size_gib": 39.0, "target": "16 GB+ (all experts on 32 GB)",
        "note": "default pack - NVFP4 experts, int8 dense, IQ4_NL n-gram table",
        "experts_gib": 16.88, "min_vram_gib": 22.0, "rank": 1,
        "why": "Blackwell: 16.88 GiB experts + 4.5 GiB overhead stay in VRAM - fastest pack, "
               "NVFP4 tensor cores + DFlash 2, up to 1M context",
    },
    {
        "pack": "Qwen4-35B-A3B MXFP8", "filename": "Qwen4-35B-A3B-MXFP8.basalt",
        "repo": "jesdga/Qwen4-35B-A3B-Basalt", "size_gib": 57.62, "target": "96 GB card (all experts in VRAM)",
        "note": "closer to BF16, slower",
        "experts_gib": None, "min_vram_gib": 96.0, "rank": 2,
        "why": "96 GB card holds every expert: MXFP8 experts (KLD 0.0390) are closest to BF16",
    },
    {
        "pack": "Qwen4-35B-A3B STQ 3.000bpw (16 GB)", "filename": "Qwen4-35B-A3B-STQ-3.000bpw-16GB.basalt",
        "repo": "florian862-art/Qwen4-35B-A3B-STQ-Basalt", "size_gib": 26.56, "target": "16 GB",
        "note": "community STQ pack, experts 11.39 GiB",
        "experts_gib": 11.39, "min_vram_gib": 16.0, "rank": 3,
        "why": "Blackwell with under 22 GiB VRAM: STQ 3.000bpw keeps all 11.39 GiB experts on a 16 GB card",
    },
    {
        "pack": "Qwen4-35B-A3B STQ 2.750bpw (12 GB)", "filename": "Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt",
        "repo": "florian862-art/Qwen4-35B-A3B-STQ-Basalt", "size_gib": 25.62, "target": "12 GB",
        "note": "community STQ pack, experts 10.46 GiB",
        "experts_gib": 10.46, "min_vram_gib": 12.0, "rank": 4,
        "why": "Blackwell with 12-16 GiB VRAM: STQ 2.750bpw keeps 10.46 GiB experts in VRAM",
    },
    {
        "pack": "Qwen4-35B-A3B STQ 2.500bpw (8 GB)", "filename": "Qwen4-35B-A3B-STQ-2.500bpw-8GB.basalt",
        "repo": "florian862-art/Qwen4-35B-A3B-STQ-Basalt", "size_gib": 24.68, "target": "8 GB",
        "note": "community STQ pack, experts 9.52 GiB",
        "experts_gib": 9.52, "min_vram_gib": 8.0, "rank": 5,
        "why": "Blackwell with 8-12 GiB VRAM: STQ 2.500bpw is the smallest pack that still fits in VRAM",
    },
]


def providers_for_arch(arch: str) -> list[str]:
    """Provider names the wizard adds for this GPU architecture."""
    return list(PROVIDERS_BY_ARCH.get(arch or "none", PROVIDERS_BY_ARCH["none"]))


def _mem_gb(vram_mb, ram_mb) -> tuple[float, float]:
    return (float(vram_mb or 0) / 1024.0, float(ram_mb or 0) / 1024.0)


# --------------------------------------------------------------------------- GGUF (llama)

def _raw_unsloth_rows(vram_mb, ram_mb) -> list[dict]:
    vram_gb, ram_gb = _mem_gb(vram_mb, ram_mb)
    budget_gb = vram_gb * 0.9 + ram_gb * 0.5      # weights that fit in VRAM + a RAM spill
    rows = []
    for label, filename, size, repo in QUANTS:
        size_gb = size / 1e9
        rows.append({
            "label": label, "filename": filename, "repo": repo, "size_bytes": size,
            "size_gb": round(size_gb, 1),
            "url": HF_BLOB.format(repo=repo, filename=filename),
            "fits": size_gb <= budget_gb,
            "in_vram": size_gb <= vram_gb * 0.9,
        })
    return rows


def _pick_quant(rows: list[dict]) -> tuple[dict, str]:
    """Best GGUF quant: largest in VRAM -> largest with RAM spill -> the smallest."""
    by_size = sorted(rows, key=lambda r: r["size_bytes"])
    in_vram = [r for r in by_size if r["in_vram"]]
    if in_vram:
        return in_vram[-1], "largest quant that fits in VRAM"
    fits = [r for r in by_size if r["fits"]]
    if fits:
        return fits[-1], "largest quant that fits with RAM spill"
    return by_size[0], "smallest quant - tight VRAM/RAM"


def unsloth_rows(vram_mb, ram_mb) -> list[dict]:
    """Unsloth GGUF rows (Qwen3.8-27B) ordered best-for-this-machine first.

    Each row carries `recommended` (the auto choice) plus `fits` / `in_vram`.
    """
    rows = _raw_unsloth_rows(vram_mb, ram_mb)
    pick, _reason = _pick_quant(rows)
    for r in rows:
        r["recommended"] = r["label"] == pick["label"]

    def _key(r):
        if r["recommended"]:
            return (0, 0)
        if r["in_vram"]:
            return (1, -r["size_bytes"])
        if r["fits"]:
            return (2, -r["size_bytes"])
        return (3, r["size_bytes"])

    rows.sort(key=_key)
    return rows


def best_quant_for(vram_mb, ram_mb) -> dict:
    """Best Unsloth GGUF quant for this machine (recomputed from live hardware)."""
    pick, reason = _pick_quant(_raw_unsloth_rows(vram_mb, ram_mb))
    return {"label": pick["label"], "filename": pick["filename"],
            "size_bytes": pick["size_bytes"], "size_gb": pick["size_gb"],
            "in_vram": pick["in_vram"], "fits": pick["fits"], "reason": reason}


# --------------------------------------------------------------------------- Basalt (Blackwell)

def _basalt_fit(p: dict, vram_gb: float, ram_gb: float) -> tuple[bool, bool]:
    """(in_vram, fits): experts + 4.5 GiB overhead inside VRAM, else experts spilling to RAM."""
    need = float(p.get("min_vram_gib") or 0)
    in_vram = vram_gb >= need
    experts = p.get("experts_gib")
    fits = in_vram or (experts is not None and vram_gb >= 8.0
                       and ram_gb >= float(experts) + 16.0)
    return in_vram, fits


def best_basalt_for(vram_mb, ram_mb) -> dict | None:
    """Best Basalt Qwen4-35B-A3B pack for this GPU, or None when no pack fits its VRAM."""
    vram_gb, ram_gb = _mem_gb(vram_mb, ram_mb)
    packs = sorted(BASALT_QWEN4_PACKS, key=lambda p: p["rank"])
    if vram_gb >= 92.0:
        pick = next(p for p in packs if "MXFP8" in p["filename"])
        return {**pick, "reason": pick["why"]}
    for p in packs:
        if vram_gb >= float(p.get("min_vram_gib") or 0):
            return {**p, "reason": p["why"]}
    return None


def basalt_rows(vram_mb, ram_mb, recommended_filename: str | None = None) -> list[dict]:
    """Basalt Qwen4-35B-A3B packs ordered best-for-this-machine first (Blackwell only).

    The auto choice is pinned first, the rest keep the docs quality order (rank). Each row
    carries `recommended`, `in_vram` (all experts in VRAM) and `fits` (experts spill to RAM).
    """
    vram_gb, ram_gb = _mem_gb(vram_mb, ram_mb)
    if recommended_filename is None:
        best = best_basalt_for(vram_mb, ram_mb)
        recommended_filename = best["filename"] if best else ""
    rows = []
    for p in BASALT_QWEN4_PACKS:
        in_vram, fits = _basalt_fit(p, vram_gb, ram_gb)
        rows.append({
            **p,
            "size_bytes": int(p["size_gib"] * 1024 ** 3),
            "url": HF_BLOB.format(repo=p["repo"], filename=p["filename"]),
            "download_url": HF_RESOLVE.format(repo=p["repo"], filename=p["filename"]),
            "in_vram": in_vram, "fits": fits,
            "recommended": p["filename"] == recommended_filename,
        })
    rows.sort(key=lambda r: (0 if r["recommended"] else 1, r["rank"]))
    return rows


# --------------------------------------------------------------------------- the auto choice

def best_model_for(arch: str, vram_mb, ram_mb) -> dict:
    """Best model for this machine, recomputed from live hardware on every SERVER start.

    Blackwell -> a Basalt Qwen4-35B-A3B pack (best_basalt_for, GGUF when no pack fits);
    any other card / no GPU -> the best Unsloth GGUF quant (best_quant_for).
    Returns {kind, provider, label, filename, url, size_gb, in_vram, fits, reason}.
    """
    if (arch or "") == "blackwell":
        pack = best_basalt_for(vram_mb, ram_mb)
        if pack is not None:
            return {
                "kind": "basalt", "provider": "basalt", "label": pack["pack"],
                "filename": pack["filename"],
                "url": HF_BLOB.format(repo=pack["repo"], filename=pack["filename"]),
                "size_gb": pack["size_gib"], "in_vram": True, "fits": True,
                "reason": pack["reason"],
            }
    q = best_quant_for(vram_mb, ram_mb)
    return {"kind": "gguf", "provider": "llama", **q}


# Order of the per-provider dropdowns (the recommended provider is always moved first).
_PROVIDER_ORDER = ("basalt", "llama", "strata")


def provider_choices(arch: str, vram_mb, ram_mb) -> list[dict]:
    """One dropdown group per provider kind for the Setup tab (recommended provider first).

    Each group: {provider, title, recommended, default, models: [{value, label, size, fits,
    in_vram, url, recommended}]}.  basalt -> Basalt pack filenames; llama / strata -> the
    Unsloth GGUF quant labels (strata serves the same GGUF files as llama).
    """
    providers = providers_for_arch(arch)
    best = best_model_for(arch, vram_mb, ram_mb)
    gguf = unsloth_rows(vram_mb, ram_mb)
    gguf_default = next((r["label"] for r in gguf if r["recommended"]),
                        gguf[0]["label"] if gguf else "")
    groups = []
    if "basalt" in providers:
        rows = basalt_rows(vram_mb, ram_mb,
                           best["filename"] if best["kind"] == "basalt" else None)
        default = next((r["filename"] for r in rows if r["recommended"]),
                       rows[0]["filename"] if rows else "")
        groups.append({
            "provider": "basalt", "title": "Basalt — Qwen4-35B-A3B packs",
            "recommended": best["kind"] == "basalt", "default": default,
            "models": [{
                "value": r["filename"], "label": r["pack"],
                "size": f"{r['size_gib']} GiB",
                "fits": bool(r["fits"]), "in_vram": bool(r["in_vram"]),
                "url": r["url"], "recommended": bool(r["recommended"]),
            } for r in rows],
        })
    for provider, title in (("llama", "llama.cpp — Qwen3.8-27B GGUF"),
                            ("strata", "Strata — Qwen3.8-27B GGUF")):
        if provider not in providers:
            continue
        groups.append({
            "provider": provider, "title": title,
            "recommended": best["kind"] == "gguf" and best["provider"] == provider,
            "default": gguf_default,
            "models": [{
                "value": r["label"], "label": r["label"], "size": f"{r['size_gb']} GB",
                "fits": bool(r["fits"]), "in_vram": bool(r["in_vram"]),
                "url": r["url"], "recommended": bool(r["recommended"]),
            } for r in gguf],
        })
    groups.sort(key=lambda g: (0 if g["recommended"] else 1,
                               _PROVIDER_ORDER.index(g["provider"])))
    return groups


# --------------------------------------------------------------------------- OCR model

OCR_MODELS = [
    {
        "value": "glm-ocr-q8_0",
        "label": "GLM-OCR Q8_0",
        "note": "the OCR model we use today - Q8_0 quant + its vision projector",
        "repo": HF_OCR_REPO,
        "files": OCR_FILES,
    },
]


def _ocr_download_urls(entry: dict) -> dict:
    """Direct download links of the OCR files (same form steps.ocr_selection_info uses).

    Returns {"model": url, "mmproj": url} - the links the Setup tab prefills in the
    custom OCR fields so the user sees where the current OCR model comes from.
    """
    urls = {}
    for fname, _size in entry["files"]:
        key = "mmproj" if "mmproj" in fname.lower() else "model"
        urls[key] = HF_RESOLVE.format(repo=entry["repo"], filename=fname) + "?download=true"
    return urls


def ocr_choices() -> dict:
    """OCR model dropdown for the Setup tab: the model in use today is the default.

    Returns {default, choices: [{value, label, size, size_bytes, url, files,
    download_urls, default}]}.
    """
    choices = []
    for m in OCR_MODELS:
        size = sum(int(s) for _f, s in m["files"])
        choices.append({
            "value": m["value"], "label": m["label"], "note": m["note"],
            "size": f"{size / 1e9:.2f} GB", "size_bytes": size,
            "url": f"https://huggingface.co/{m['repo']}",
            "files": [f for f, _s in m["files"]],
            "download_urls": _ocr_download_urls(m),
            "default": m["value"] == OCR_MODELS[0]["value"],
        })
    return {"default": OCR_MODELS[0]["value"], "choices": choices}


def ocr_model_entry(value: str) -> dict:
    """The OCR_MODELS entry for a dropdown value (KeyError when unknown)."""
    for m in OCR_MODELS:
        if m["value"] == (value or "").strip().lower():
            return m
    raise KeyError(f"unknown OCR model '{value}'")


def model_catalog(arch: str, vram_mb, ram_mb) -> dict:
    """{providers, recommended, choices, gguf, basalt, ocr} for the Setup tab model picker."""
    providers = providers_for_arch(arch)
    best = best_model_for(arch, vram_mb, ram_mb)
    return {
        "providers": providers,
        "recommended": best,
        "choices": provider_choices(arch, vram_mb, ram_mb),
        "gguf": unsloth_rows(vram_mb, ram_mb),
        "basalt": (basalt_rows(vram_mb, ram_mb,
                               best["filename"] if best["kind"] == "basalt" else None)
                   if "basalt" in providers else []),
        "ocr": ocr_choices(),
    }

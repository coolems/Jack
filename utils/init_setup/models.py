"""Default model downloads into providers/llama/models/ (NO prompts at init).

The quant is picked AUTOMATICALLY from the detected GPU tier (gpu.tier_for_vram):
Q4_K_M on any decent card, IQ1_M for small/no-GPU cards. On RTX 5090-class machines
init chooses the Basalt engine instead and never calls this module at all. When llama
IS chosen the main GGUF, its vision projector (mmproj) and the GLM-OCR files are always
fetched - there is nothing to decide here. Re-running init resumes/fetches whatever is
still missing.
"""

import os

from .constants import (DEFAULT_QUANT_MIN_VRAM_GB, DOWNLOAD_OCR_DEFAULT, HF_MMPROJ_FILE,
                        HF_OCR_REPO, MMPROJ_SIZE, OCR_FILES, QUANTS)
from .downloads import download_file
from .gpu import tier_for_vram
from .ui import human, ok


def pick_default_quant(gpu_name: str | None, vram_mb: int | None) -> tuple[dict, dict]:
    """Pick (quant_entry, tier) automatically from the VRAM tier - NO user input."""
    tier = tier_for_vram(vram_mb)
    if vram_mb is not None and vram_mb >= DEFAULT_QUANT_MIN_VRAM_GB * 1024:
        quant_label = "Q4_K_M"          # good quality/size balance for any decent card
    else:
        quant_label = tier["quant"]     # small / no-GPU cards get the tier's smallest usable quant
    entry = next((q for q in QUANTS if q[0] == quant_label), QUANTS[0])
    return entry, tier


def download_model_files(ctx: dict) -> None:
    """Downloads main model + mmproj + OCR into providers/llama/models/. Fills ctx keys.

    No MTP renaming happens here - both unsloth's and Dirk's GGUFs ship the MTP head
    baked into the file, and server-side detection reads it from the GGUF header
    (app/providers/llama/model_utils.py::_is_mtp_model), so the original filename works.
    """
    quant, fname, size, repo = ctx["quant_entry"]
    model_folder = ctx["model_folder"]
    os.makedirs(model_folder, exist_ok=True)

    found_p = os.path.join(model_folder, fname)
    if not (os.path.exists(found_p) and os.path.getsize(found_p) == size):
        url = f"https://huggingface.co/{repo}/resolve/main/{fname}?download=true"
        download_file(url, found_p, expected_size=size, label=fname)
    else:
        ok(f"{fname} already present ({human(size)}) - skipped")
    ctx["final_model_name"] = fname
    ctx["model_path"] = found_p

    # ---- vision projector (mmproj) - lives NEXT TO the main model so the server's
    # _find_generic_mmproj() picks it up from the model folder automatically.
    mmproj_p = os.path.join(model_folder, HF_MMPROJ_FILE)
    if not (os.path.exists(mmproj_p) and os.path.getsize(mmproj_p) == MMPROJ_SIZE):
        url = f"https://huggingface.co/{repo}/resolve/main/{HF_MMPROJ_FILE}?download=true"
        download_file(url, mmproj_p, expected_size=MMPROJ_SIZE, label=HF_MMPROJ_FILE)
    else:
        ok(f"{HF_MMPROJ_FILE} already present ({human(MMPROJ_SIZE)}) - skipped")

    # ---- OCR model (default on; constants.DOWNLOAD_OCR_DEFAULT controls it) ----
    if ctx.get("want_ocr", DOWNLOAD_OCR_DEFAULT):
        ocr_folder = os.path.join(ctx["models_root"], "glm_ocr")
        os.makedirs(ocr_folder, exist_ok=True)
        for ofname, osize in OCR_FILES:
            url = f"https://huggingface.co/{HF_OCR_REPO}/resolve/main/{ofname}?download=true"
            download_file(url, os.path.join(ocr_folder, ofname), expected_size=osize, label=ofname)
        ctx["ocr_folder"] = ocr_folder
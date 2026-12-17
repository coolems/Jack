"""Model downloads for the setup wizard (main model, vision projector, OCR model)."""

import os

from .constants import HF_MMPROJ_FILE, HF_OCR_REPO, MMPROJ_SIZE, OCR_FILES, QUANTS
from .downloads import download_file
from .paths import read_providers_dir


def quant_entry(label: str) -> tuple:
    """(label, filename, size, repo) for a QUANTS label (raises KeyError when unknown)."""
    for entry in QUANTS:
        if entry[0] == label:
            return entry
    raise KeyError(f"unknown quant '{label}'")


def models_root() -> str:
    """<providers>/llama/models."""
    return os.path.join(read_providers_dir(), "llama", "models")


def model_folder_for(label: str) -> str:
    """Folder the chosen quant downloads into (same layout the old init used)."""
    return os.path.join(models_root(), f"qwen38-27b-{label.lower()}")


def download_main_model(label: str, progress=None) -> dict:
    """Download the main .gguf for *label*. Returns {filename, path, size, skipped}."""
    q_label, fname, size, repo = quant_entry(label)
    folder = model_folder_for(q_label)
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, fname)
    skipped = os.path.exists(dest) and os.path.getsize(dest) == size
    url = f"https://huggingface.co/{repo}/resolve/main/{fname}?download=true"
    download_file(url, dest, expected_size=size, label=fname, progress=progress)
    return {"label": q_label, "filename": fname, "path": dest, "size": size,
            "skipped": skipped, "repo": repo}


def download_mmproj(label: str, progress=None) -> dict:
    """Download the vision projector (mmproj-F16.gguf) next to the main model file."""
    q_label, _fname, _size, repo = quant_entry(label)
    folder = model_folder_for(q_label)
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, HF_MMPROJ_FILE)
    skipped = os.path.exists(dest) and os.path.getsize(dest) == MMPROJ_SIZE
    url = f"https://huggingface.co/{repo}/resolve/main/{HF_MMPROJ_FILE}?download=true"
    download_file(url, dest, expected_size=MMPROJ_SIZE, label=HF_MMPROJ_FILE, progress=progress)
    return {"filename": HF_MMPROJ_FILE, "path": dest, "size": MMPROJ_SIZE, "skipped": skipped}


def basalt_models_root() -> str:
    """<providers>/basalt/models."""
    return os.path.join(read_providers_dir(), "basalt", "models")


def download_basalt_model(filename: str, url: str, progress=None) -> dict:
    """Download one Basalt pack into <providers>/basalt/models/<filename>.

    The docs give only a rounded pack size, so there is no expected_size check: the
    download verifies against Content-Length and an already-present file is skipped.
    """
    folder = basalt_models_root()
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, filename)
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        size = os.path.getsize(dest)
        if progress is not None:
            try:
                progress(size, size, filename)
            except Exception:  # noqa: BLE001 - progress must never break a download
                pass
        return {"filename": filename, "path": dest, "size": size, "skipped": True}
    download_file(url, dest, label=filename, progress=progress)
    return {"filename": filename, "path": dest, "size": os.path.getsize(dest), "skipped": False}


def download_custom_model(url: str, dest: str, progress=None) -> dict:
    """Download a user-supplied model link straight to *dest* (Setup tab custom model).

    No known size, so the download verifies against Content-Length; an existing non-empty
    file is skipped. Returns {filename, path, size, skipped}.
    """
    folder = os.path.dirname(dest)
    os.makedirs(folder, exist_ok=True)
    filename = os.path.basename(dest)
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        size = os.path.getsize(dest)
        if progress is not None:
            try:
                progress(size, size, filename)
            except Exception:  # noqa: BLE001 - progress must never break a download
                pass
        return {"filename": filename, "path": dest, "size": size, "skipped": True}
    download_file(url, dest, label=filename, progress=progress)
    return {"filename": filename, "path": dest, "size": os.path.getsize(dest), "skipped": False}


def ocr_folder() -> str:
    """<providers>/llama/models/glm_ocr - folder of the default OCR model pack."""
    return os.path.join(models_root(), "glm_ocr")


def custom_ocr_folder() -> str:
    """<providers>/llama/models/ocr_custom - user supplied OCR model + vision projector."""
    return os.path.join(models_root(), "ocr_custom")


def download_ocr(progress=None) -> dict:
    """Download the GLM-OCR model + projector into <providers>/llama/models/glm_ocr."""
    folder = ocr_folder()
    os.makedirs(folder, exist_ok=True)
    files = []
    for fname, size in OCR_FILES:
        dest = os.path.join(folder, fname)
        skipped = os.path.exists(dest) and os.path.getsize(dest) == size
        url = f"https://huggingface.co/{HF_OCR_REPO}/resolve/main/{fname}?download=true"
        download_file(url, dest, expected_size=size, label=fname, progress=progress)
        files.append({"filename": fname, "path": dest, "size": size, "skipped": skipped})
    return {"folder": folder, "files": files}


def download_ocr_selection(sel: dict, progress=None) -> dict:
    """Download one OCR selection (steps.ocr_selection_info() dict) into its folder.

    Catalog packs carry known sizes; a custom selection has none (Content-Length check).
    An already-downloaded file is skipped. Returns {folder, files, model_file}.
    """
    folder = sel["folder"]
    os.makedirs(folder, exist_ok=True)
    files = []
    for dl in sel["downloads"]:
        dest = dl["dest"]
        size = int(dl.get("size_bytes") or 0)
        present = os.path.getsize(dest) if os.path.exists(dest) else 0
        skipped = present > 0 and (size == 0 or present == size)
        download_file(dl["url"], dest, expected_size=size or None,
                      label=dl["label"], progress=progress)
        files.append({"filename": os.path.basename(dest), "path": dest,
                      "size": size or (os.path.getsize(dest) if os.path.exists(dest) else 0),
                      "skipped": skipped})
    return {"folder": folder, "files": files, "model_file": sel["model_file"]}

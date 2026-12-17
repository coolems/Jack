"""Callable first-run setup steps for the SERVER UI wizard (no console prompts).

The console ZZZ_initial_init flow is gone: app/server_ui/setup.py runs these blocking
functions in a worker thread and reports their progress to the Setup tab.

Every function here is idempotent: an already-downloaded file or installed binary is
skipped, so re-running the wizard after an interruption resumes where it stopped.
"""

import glob
import json
import os

from .catalog import HF_RESOLVE, BASALT_QWEN4_PACKS, best_model_for, model_catalog, providers_for_arch
from .constants import QUANTS
from .gpu import detect_hardware, tier_for_vram
from .llama import install_llama_binaries, llama_binary_name, llama_home
from .models import (
    basalt_models_root, download_basalt_model, download_main_model, download_mmproj,
    download_ocr, download_ocr_selection, model_folder_for, models_root, quant_entry,
)
from .paths import ROOT, read_providers_dir
from .wiring import wire_configs

API_KEYS_FILE = os.path.join(ROOT, "config", ".api_keys.json")


def gpu_status() -> dict:
    """Detected NVIDIA GPU + VRAM tier + the quant menu + the best model for this machine.

    recommended / recommended_kind / recommended_provider come from best_model_for(): a Basalt
    pack on Blackwell (when one fits the VRAM), the best Unsloth GGUF quant otherwise.
    recommended_gguf is the best GGUF label (the wizard's llama.cpp download menu).
    """
    hw = detect_hardware()
    vram_mb = hw.get("vram_mb")
    tier = tier_for_vram(vram_mb)
    best = best_model_for(hw.get("arch", "none"), vram_mb, (hw.get("ram") or {}).get("total_mb"))
    gguf_label = best["label"] if best["kind"] == "gguf" else None
    if gguf_label is None:
        from .catalog import best_quant_for
        gguf_label = best_quant_for(vram_mb, (hw.get("ram") or {}).get("total_mb"))["label"]
    quants = [{"label": q, "filename": f, "size": s, "repo": r}
              for (q, f, s, r) in QUANTS]
    return {"gpu_name": hw.get("gpu_name"), "vram_mb": vram_mb, "tier": tier,
            "quants": quants, "recommended": best["label"],
            "recommended_kind": best["kind"], "recommended_provider": best["provider"],
            "recommended_gguf": gguf_label,
            "recommended_reason": best["reason"],
            "recommended_in_vram": bool(best["in_vram"])}


def hardware_status() -> dict:
    """Live hardware snapshot for the Setup tab (GPUs, VRAM load, RAM, CPU)."""
    return detect_hardware()


def models_for_hardware() -> dict:
    """Provider list + Basalt / GGUF model tables (best for this machine first) + the choice."""
    hw = detect_hardware()
    vram_mb = hw.get("vram_mb")
    ram_mb = (hw.get("ram") or {}).get("total_mb")
    return {
        "arch": hw.get("arch", "none"),
        "blackwell": bool(hw.get("blackwell")),
        "vram_mb": vram_mb,
        "ram_mb": ram_mb,
        **model_catalog(hw.get("arch", "none"), vram_mb, ram_mb),
    }


def _api_key_entries() -> list:
    try:
        with open(API_KEYS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def has_real_api_key() -> bool:
    """True when .api_keys.json holds at least one non-placeholder key."""
    for e in _api_key_entries():
        if isinstance(e, dict):
            key = str(e.get("key", "")).strip()
            if key and "PASTE" not in key.upper() and "EXAMPLE" not in key.upper():
                return True
    return False


def has_llama_binary() -> bool:
    return os.path.exists(os.path.join(llama_home(), llama_binary_name()))


def has_basalt_binary() -> bool:
    """True when the Basalt engine (bin/basalt) is installed in <providers>/basalt."""
    from .basalt import basalt_installed
    return basalt_installed()


def _model_files() -> list:
    """(filename, folder) for model files on disk: .gguf under <providers>/llama/models and
    .basalt packs under <providers>/basalt/models (flat + one level; projectors skipped)."""
    out = []
    for root, pattern in ((models_root(), "*.gguf"), (basalt_models_root(), "*.basalt")):
        for glob_pattern in (pattern, os.path.join("*", pattern)):
            for p in sorted(glob.glob(os.path.join(root, glob_pattern))):
                name = os.path.basename(p)
                low = name.lower()
                if "mmproj" in low or "projector" in low:
                    continue
                out.append((name, os.path.dirname(p)))
    return out


def local_models() -> list:
    """Model file names on disk: .gguf (llama/strata) and .basalt packs."""
    return [name for name, _folder in _model_files()]


def local_model_dirs() -> list:
    """Folders that hold at least one model file (models_root() when none is found)."""
    dirs = list(dict.fromkeys(folder for _name, folder in _model_files()))
    return dirs or [models_root()]


def setup_checks() -> dict:
    """What is already in place (drives needs_setup + the dashboard setup card)."""
    return {
        "api_key": has_real_api_key(),
        "llama_binary": has_llama_binary(),
        "basalt_binary": has_basalt_binary(),
        "models": local_models(),
        "providers_dir": read_providers_dir(),
        "llama_home": llama_home(),
        "models_root": models_root(),
        "models_dirs": local_model_dirs(),
    }


def run_llama_step(gpu_name, progress=None) -> dict:
    """Download + extract the pinned llama.cpp build into <providers>/llama."""
    return install_llama_binaries(gpu_name, progress=progress)


def run_basalt_engine_step(progress=None) -> dict:
    """Download + unpack the Basalt release archive into <providers>/basalt (idempotent)."""
    from .basalt import install_basalt_engine
    return install_basalt_engine(progress=progress)


def run_model_step(label: str, progress=None) -> dict:
    return download_main_model(label, progress=progress)


def run_mmproj_step(label: str, progress=None) -> dict:
    return download_mmproj(label, progress=progress)


def ocr_selection_info(model: str = "", custom_model_url: str = "",
                       custom_mmproj_url: str = "") -> dict:
    """Details for one Setup OCR selection -> folder + download list.

    *model* is a catalog OCR value ("" = the default pack, GLM-OCR Q8_0, the model used
    today). When *custom_model_url* is given the OCR model + its vision projector (both
    links required) are downloaded into <models>/ocr_custom.
    Raises KeyError for an unknown catalog value, ValueError for a bad/missing link.
    """
    from urllib.parse import unquote, urlparse

    from .catalog import ocr_model_entry
    from .models import custom_ocr_folder, ocr_folder

    model = (model or "").strip().lower()
    custom_model_url = (custom_model_url or "").strip()
    custom_mmproj_url = (custom_mmproj_url or "").strip()
    if custom_model_url or custom_mmproj_url:
        folder = custom_ocr_folder()
        dls, names = [], {}
        for url, what in ((custom_model_url, "model"), (custom_mmproj_url, "vision projector")):
            if not url:
                raise ValueError(f"custom OCR needs a download link for its {what}")
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError(f"custom OCR {what} link must be an http(s) URL")
            fname = unquote(os.path.basename(parsed.path)).strip()
            if not fname or fname in (".", "..") or "/" in fname or "\\" in fname:
                raise ValueError(f"custom OCR {what} link must point to a file")
            if fname.lower() in names:
                raise ValueError("custom OCR model and vision projector need different file names")
            names[fname.lower()] = what
            dls.append({"url": url, "dest": os.path.join(folder, fname),
                        "size_bytes": 0, "label": fname})
        return {"kind": "ocr", "model": os.path.basename(dls[0]["dest"]),
                "label": os.path.basename(dls[0]["dest"]), "custom": True,
                "folder": folder, "model_file": os.path.basename(dls[0]["dest"]),
                "downloads": dls}
    entry = ocr_model_entry(model or "glm-ocr-q8_0")
    folder = ocr_folder()
    dls = [{"url": f"https://huggingface.co/{entry['repo']}/resolve/main/{fname}?download=true",
            "dest": os.path.join(folder, fname), "size_bytes": int(size), "label": fname}
           for fname, size in entry["files"]]
    model_file = next((f for f, _s in entry["files"] if "mmproj" not in f.lower()),
                      entry["files"][0][0])
    return {"kind": "ocr", "model": entry["value"], "label": entry["label"], "custom": False,
            "folder": folder, "model_file": model_file, "downloads": dls}


def run_ocr_step(sel: dict | None = None, progress=None) -> dict:
    """Download the selected OCR model (+ vision projector); None = the default GLM-OCR pack."""
    if sel is None:
        return download_ocr(progress=progress)
    res = download_ocr_selection(sel, progress=progress)
    res.update({"label": sel["label"], "custom": bool(sel.get("custom"))})
    return res


def build_wire_context(email: str, api_key: str, quant_label: str, tier: dict,
                       ocr_folder_path: str = "") -> dict:
    """The ctx dict wire_configs() consumes (same shape the old init built) for a GGUF quant."""
    q_label, fname, _size, _repo = quant_entry(quant_label)
    folder = model_folder_for(q_label)
    ctx = {
        "root": ROOT,
        "email": email,
        "api_key": api_key,
        "model_kind": "gguf",
        "final_model_name": fname,
        "model_path": os.path.join(folder, fname),
        "model_folder": folder,
        "tier": tier,
    }
    if ocr_folder_path:
        ctx["ocr_folder"] = ocr_folder_path
    return ctx


def build_wire_context_for(selection: dict | None, email: str, api_key: str, tier: dict,
                           ocr_folder_path: str = "") -> dict:
    """wire_configs() ctx from one selection_info() dict (None = no model was downloaded).

    model_kind tells wiring.py whether llama-specific pieces (allowed_models, last loaded
    model) may be written: only "gguf" selections feed the llama engine.
    """
    ctx = {
        "root": ROOT,
        "email": email,
        "api_key": api_key,
        "model_kind": "none",
        "final_model_name": "",
        "model_path": "",
        "model_folder": "",
        "tier": tier,
    }
    if selection:
        ctx.update({
            "model_kind": selection["kind"],
            "final_model_name": selection["filename"],
            "model_path": selection["path"],
            "model_folder": selection["folder"],
        })
    if ocr_folder_path:
        ctx["ocr_folder"] = ocr_folder_path
    return ctx


def run_wire_step(ctx: dict) -> dict:
    """Write the config files (api key, profiles, last model, context)."""
    wire_configs(ctx)
    return {"ok": True, "model_path": ctx["model_path"]}


# --------------------------------------------------------------------------- model selections

def _custom_selection_info(provider: str, url: str) -> dict:
    """selection_info() for a user supplied download link (custom model for any provider).

    The filename is read from the URL path and the file lands in <providers>/<provider>/
    models/custom (basalt -> <providers>/basalt/models). kind = gguf for *.gguf, basalt
    for *.basalt, otherwise "custom" (downloaded + wired into the provider config only).
    Raises ValueError for an invalid link.
    """
    from urllib.parse import unquote, urlparse

    from .models import basalt_models_root, models_root

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("custom model link must be an http(s) URL")
    filename = unquote(os.path.basename(parsed.path)).strip()
    if (not filename or filename in (".", "..")
            or "/" in filename or "\\" in filename):
        raise ValueError("custom model link must point to a file (no filename in the URL)")
    if provider == "basalt":
        folder = basalt_models_root()
    elif provider == "llama":
        folder = os.path.join(models_root(), "custom")
    else:
        folder = os.path.join(read_providers_dir(), provider, "models", "custom")
    low = filename.lower()
    kind = "gguf" if low.endswith(".gguf") else ("basalt" if low.endswith(".basalt") else "custom")
    return {"provider": provider, "kind": kind, "model": filename, "label": filename,
            "filename": filename, "folder": folder, "path": os.path.join(folder, filename),
            "download_url": url, "size_bytes": 0, "custom": True}


def selection_info(provider: str, model: str, custom_url: str = "") -> dict:
    """Details for one Setup model selection (provider + model value) -> paths + download url.

    basalt -> *model* is a pack filename; llama / strata -> *model* is a QUANTS label.
    When *custom_url* is given the model is a user supplied download link instead.
    Raises KeyError for an unknown provider, quant or pack filename, ValueError for a bad link.
    """
    provider = (provider or "").strip().lower()
    model = (model or "").strip()
    custom_url = (custom_url or "").strip()
    if provider not in ("llama", "strata", "basalt"):
        raise KeyError(f"unknown provider '{provider}'")
    if custom_url:
        return _custom_selection_info(provider, custom_url)
    if provider == "basalt":
        pack = next((p for p in BASALT_QWEN4_PACKS if p["filename"] == model), None)
        if pack is None:
            raise KeyError(f"unknown basalt pack '{model}'")
        folder = basalt_models_root()
        return {"provider": "basalt", "kind": "basalt", "model": model, "label": pack["pack"],
                "filename": model, "folder": folder, "path": os.path.join(folder, model),
                "download_url": HF_RESOLVE.format(repo=pack["repo"], filename=model),
                "size_bytes": int(pack["size_gib"] * 1024 ** 3)}
    if provider in ("llama", "strata"):
        q_label, fname, size, repo = quant_entry(model)
        folder = model_folder_for(q_label)
        return {"provider": provider, "kind": "gguf", "model": q_label, "label": q_label,
                "filename": fname, "folder": folder, "path": os.path.join(folder, fname),
                "download_url": HF_RESOLVE.format(repo=repo, filename=fname) + "?download=true",
                "size_bytes": size}
    raise KeyError(f"unknown provider '{provider}'")


def run_basalt_model_step(filename: str, progress=None) -> dict:
    """Download one Basalt pack into <providers>/basalt/models."""
    info = selection_info("basalt", filename)
    res = download_basalt_model(info["filename"], info["download_url"], progress=progress)
    res.update({"label": info["label"], "provider": "basalt"})
    return res


def run_custom_model_step(sel: dict, progress=None) -> dict:
    """Download a custom (user linked) model selection into the provider's model folder."""
    from .models import download_custom_model

    res = download_custom_model(sel["download_url"], sel["path"], progress=progress)
    res.update({"label": sel["label"], "provider": sel["provider"]})
    return res


# --------------------------------------------------------------------------- providers

_PROVIDER_PORTS = {"llama": 5000, "strata": 8081, "basalt": 8082}
_BASALT_DEFAULT_URL = ("https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt/resolve/main/"
                       "Qwen4-35B-A3B-NVFP4.basalt")


def _provider_placeholder(name: str, port: int, model_path: str = "", download_url: str = "",
                          filename: str = "") -> dict:
    """provider.json seed for the wizard - starter .bat defaults for args / ctx / basalt knobs."""
    from . import starter_defaults

    cfg = {
        "name": name, "type": name, "description": f"{name} provider", "enabled": True,
        "server": {"host": "127.0.0.1", "port": port},
        "model": {"path": model_path, "download_url": download_url, "filename": filename,
                  "ctx": starter_defaults.model_ctx(name)},
        "launch": {"command": "", "args": starter_defaults.launch_args(name), "env": {}, "cwd": ""},
        "auto_start": False,
    }
    if name == "basalt":
        cfg["basalt"] = starter_defaults.basalt_run()
    return cfg


def run_providers_step(arch: str, model_path: str = "", quant_label: str = "", progress=None,
                       selections: list | None = None) -> dict:
    """Create <providers>/<name>/provider.json for the providers this hardware gets.

    non-Blackwell -> llama + strata; Blackwell -> llama + strata + basalt. A provider's
    model points at the model selected for it in the wizard (*selections* = selection_info()
    dicts); basalt falls back to the Qwen4 NVFP4 pack, the others to the legacy
    model_path/quant_label arguments. Existing provider.json files are never overwritten.
    Also adds every created provider endpoint to config/local_servers.json when that
    server type is not in the list yet.
    """
    providers_dir = read_providers_dir()
    names = providers_for_arch(arch)
    by_provider = {s["provider"]: s for s in (selections or [])}
    download_url = filename = ""
    if quant_label:
        try:
            _l, filename, _s, repo = quant_entry(quant_label)
            download_url = f"https://huggingface.co/{repo}/resolve/main/{filename}"
        except Exception:  # noqa: BLE001 - provider presets must not fail the wizard
            download_url = filename = ""
    created, kept = [], []
    for name in names:
        folder = os.path.join(providers_dir, name)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "provider.json")
        if os.path.exists(path):
            kept.append(name)
            continue
        sel = by_provider.get(name)
        if sel is not None:
            # basalt packs live in a folder (model.path is the folder + filename);
            # llama / strata point straight at the model file.
            sel_path = sel["folder"] if name == "basalt" else sel["path"]
            cfg = _provider_placeholder(name, _PROVIDER_PORTS[name], sel_path,
                                        sel["download_url"], sel["filename"])
        elif name == "basalt":
            cfg = _provider_placeholder(name, _PROVIDER_PORTS[name],
                                        os.path.join(folder, "models"),
                                        _BASALT_DEFAULT_URL, "Qwen4-35B-A3B-NVFP4.basalt")
        else:
            cfg = _provider_placeholder(name, _PROVIDER_PORTS[name],
                                        model_path or os.path.join(folder, "models"),
                                        download_url, filename)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
        created.append(name)
        if progress:
            progress(0, 0, f"{name}/provider.json written")

    local_path = os.path.join(ROOT, "config", "local_servers.json")
    try:
        with open(local_path, "r", encoding="utf-8") as f:
            entries = json.load(f)
        if not isinstance(entries, list):
            entries = []
    except (OSError, ValueError):
        entries = []
    have = {(str(e.get("host", "")).lower(), e.get("port")) for e in entries if isinstance(e, dict)}
    have_desc = {str(e.get("description", "")).strip().lower()
                 for e in entries if isinstance(e, dict)}
    changed = False
    for name in names:
        key = ("127.0.0.1", _PROVIDER_PORTS[name])
        if key in have or name in have_desc:
            continue                         # this server type is already in the list
        entries.append({"name": name, "host": "127.0.0.1", "port": _PROVIDER_PORTS[name],
                        "description": name})
        changed = True
    if changed:
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        with open(local_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(entries, f, indent=2)
            f.write("\n")
    return {"ok": True, "providers": names, "created": created, "kept": kept,
            "local_servers": local_path if changed else "",
            "message": "providers: " + ", ".join(names) + f" (created {len(created)})"}

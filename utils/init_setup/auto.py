"""`--auto` startup provisioning (code.py --auto): make the SERVER startable without asking.

Checks what is missing and installs/wires only that, in this order:
    llama.cpp binaries -> best model for this machine (+ vision projector) -> OCR model ->
    provider configs -> auto-start of the provider that has the model -> admin API key +
    profiles wiring -> license (private)
Anything already present is left untouched, so a configured server just runs the configs
and profiles it has. Every step is idempotent (same functions the Setup wizard uses).

When the function returns, the SERVER has an active admin API key (email admin@localhost),
wired profiles, a provider config with auto_start=true for the model on disk and a license -
the normal boot then brings the relay and that provider (its model server) up.
"""

import glob
import json
import logging
import os
import secrets

logger = logging.getLogger("COOLEMS.Auto")

# Values the shipped example profiles carry until the first setup wires a real install.
_PLACEHOLDER_MARKERS = ("YOUR-MODEL", "PATH\\TO", "PATH/TO")


def _key_entries() -> list:
    """Rows of config/.api_keys.json ([] when missing/unreadable)."""
    from .steps import API_KEYS_FILE
    try:
        with open(API_KEYS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _is_real_key(entry) -> bool:
    """True for a usable (non-placeholder) key row."""
    if not isinstance(entry, dict):
        return False
    key = str(entry.get("key") or "").strip()
    return bool(key) and "PASTE" not in key.upper() and "EXAMPLE" not in key.upper()


def _admin_key() -> str:
    """Key of the active admin row in config/.api_keys.json ("" when there is none)."""
    for entry in _key_entries():
        if (_is_real_key(entry)
                and str(entry.get("role") or "").strip().lower() == "admin"
                and entry.get("is_active", True)):
            return str(entry["key"]).strip()
    return ""


def _has_placeholder(value) -> bool:
    """True when any string in the profiles structure is still a shipped placeholder."""
    if isinstance(value, str):
        up = value.upper()
        return any(m in up for m in _PLACEHOLDER_MARKERS)
    if isinstance(value, dict):
        return any(_has_placeholder(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_placeholder(v) for v in value)
    return False


def _profiles_ok() -> bool:
    """True when config/profiles.json exists and is wired (no placeholder OCR/model left)."""
    from .paths import ROOT
    try:
        with open(os.path.join(ROOT, "config", "profiles.json"), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or not any(isinstance(v, dict) for v in data.values()):
        return False
    return not _has_placeholder(data)


def _basalt_present() -> bool:
    from .models import basalt_models_root
    return bool(glob.glob(os.path.join(basalt_models_root(), "*.basalt")))


def _mmproj_present(label: str) -> bool:
    from .models import model_folder_for
    return bool(glob.glob(os.path.join(model_folder_for(label), "mmproj*.gguf")))


def _ocr_present(sel: dict) -> bool:
    return all(os.path.exists(d["dest"]) and os.path.getsize(d["dest"]) > 0
               for d in sel["downloads"])


def _license_present() -> bool:
    from .licensing import STATE_FILE
    return os.path.exists(STATE_FILE)


def _existing_selections() -> list[dict]:
    """selection_info() for a model already on disk (first known GGUF quant, else a Basalt pack)."""
    from . import steps as st
    from .catalog import BASALT_QWEN4_PACKS
    from .constants import QUANTS
    from .models import basalt_models_root

    labels = {q[1]: q[0] for q in QUANTS}          # filename -> quant label
    for fname in st.local_models():
        label = labels.get(fname)
        if label:
            return [st.selection_info("llama", label)]
    known = {p["filename"] for p in BASALT_QWEN4_PACKS}
    for path in sorted(glob.glob(os.path.join(basalt_models_root(), "*.basalt"))):
        fname = os.path.basename(path)
        if fname in known:
            return [st.selection_info("basalt", fname)]
    return []


def _enable_provider_autostart(selections: list[dict]) -> list[str]:
    """Set auto_start=true in <providers>/<name>/provider.json for the selected providers.

    Those are the providers that actually have their model on disk: the supervisor (Auto
    start providers tab) then starts them on every SERVER start and restarts them if they
    close. Returns the provider names whose file was changed.
    """
    from .paths import read_providers_dir

    providers_dir = read_providers_dir()
    enabled = []
    for name in dict.fromkeys(s["provider"] for s in selections):
        path = os.path.join(providers_dir, name, "provider.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(cfg, dict) or cfg.get("auto_start") is True:
            continue
        cfg["auto_start"] = True
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                json.dump(cfg, f, indent=2)
                f.write("\n")
        except OSError:
            continue
        enabled.append(name)
    return enabled


def run_auto_setup(progress=None) -> dict:
    """Fix whatever is missing for a first start; return {ok, actions, kept, model, arch, ...}."""
    from . import steps as st
    from .catalog import best_model_for
    from .gpu import tier_for_vram

    hw = st.hardware_status()
    arch = hw.get("arch", "none")
    vram_mb = hw.get("vram_mb")
    ram_mb = (hw.get("ram") or {}).get("total_mb")
    tier = tier_for_vram(vram_mb)
    actions, kept, selections = [], [], []

    # 1) engine for the model this machine will run: the Basalt engine for a Basalt pack,
    #    the llama.cpp binaries for a GGUF model
    best = best_model_for(arch, vram_mb, ram_mb)
    existing = _existing_selections()
    kind = existing[0]["kind"] if existing else best["kind"]
    if kind == "basalt":
        if not st.has_basalt_binary():
            st.run_basalt_engine_step(progress=progress)
            actions.append("Basalt engine")
        else:
            kept.append("Basalt engine")
    elif not st.has_llama_binary():
        st.run_llama_step(hw.get("gpu_name"), progress=progress)
        actions.append("llama.cpp binaries")
    else:
        kept.append("llama.cpp binaries")

    # 2) model - only when no model file exists yet (gguf or basalt pack)
    if not existing:
        if best["kind"] == "basalt":
            sel = st.selection_info("basalt", best["filename"])
            st.run_basalt_model_step(sel["filename"], progress=progress)
            selections.append(sel)
        else:
            sel = st.selection_info("llama", best["label"])
            st.run_model_step(sel["label"], progress=progress)
            st.run_mmproj_step(sel["label"], progress=progress)
            selections.append(sel)
        actions.append("model " + best["label"])
    else:
        kept.append("model")
        selections.extend(existing)

    # 2b) vision projector next to an existing GGUF selection
    for sel in selections:
        if sel["kind"] == "gguf" and not _mmproj_present(sel["model"]):
            st.run_mmproj_step(sel["model"], progress=progress)
            actions.append("vision projector (mmproj)")

    # 3) OCR model (the default GLM-OCR pack)
    ocr_sel = st.ocr_selection_info("")
    if not _ocr_present(ocr_sel):
        st.run_ocr_step(ocr_sel, progress=progress)
        actions.append("OCR model " + ocr_sel["label"])
    else:
        kept.append("OCR model")

    # 4) provider configs for this hardware (+ local_servers.json entries)
    providers_res = st.run_providers_step(arch, selections=selections, progress=progress)
    if providers_res.get("created"):
        actions.append("provider configs: " + ", ".join(providers_res["created"]))
    else:
        kept.append("provider configs")

    # 4b) auto-start the provider(s) that have their model -> provider + model server up
    autostart = _enable_provider_autostart(selections)
    if autostart:
        actions.append("auto-start provider: " + ", ".join(autostart))
    else:
        kept.append("provider auto-start")

    # 5) admin API key + profiles wiring (always leaves a working admin client + profiles)
    api_key = _admin_key()
    if not api_key or not _profiles_ok():
        api_key = api_key or secrets.token_hex(32)
        ctx = st.build_wire_context_for(selections[0] if selections else None,
                                        email="admin@localhost", api_key=api_key, tier=tier,
                                        ocr_folder_path=ocr_sel["folder"])
        st.run_wire_step(ctx)
        actions.append("credentials & profiles")
    else:
        kept.append("credentials & profiles")

    # 6) license - private by default
    if not _license_present():
        from .licensing import save_choice
        save_choice("private", email="admin@localhost")
        actions.append("license (private)")
    else:
        kept.append("license")

    logger.info("[AUTO] admin client ready - email=admin@localhost api_key=%s", api_key)
    return {"ok": True, "actions": actions, "kept": kept, "model": best["label"], "arch": arch,
            "admin_email": "admin@localhost", "admin_api_key": api_key, "autostart": autostart}

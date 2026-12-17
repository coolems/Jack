"""Config wiring after a successful setup (SERVER side only).

Writes the SERVER's own config files from the wizard's answers:
  * config/.api_keys.json         the admin API key (placeholder rows replaced)
  * config/profiles.json          allowed_models + ocr_model per role
  * config/.last_model_loaded.json  so the SERVER boots straight into the chosen model
  * config/config.py              CONTEXT_WINDOW_TOKENS <- tier value
"""

import json
import os
import re

from .ui import ok, warn, write_json


def _is_placeholder_key(entry: dict) -> bool:
    key = str(entry.get("key", ""))
    return (not key) or ("PASTE" in key.upper()) or ("EXAMPLE" in key.upper())


# Shipped example profile values (allowed_models) that a real install must not keep.
_MODEL_PLACEHOLDERS = ("YOUR-MODEL", "PATH\\TO", "PATH/TO")


def _is_placeholder_model(value) -> bool:
    """True when an allowed_models entry is still a shipped example placeholder."""
    return isinstance(value, str) and any(m in value.upper() for m in _MODEL_PLACEHOLDERS)


def wire_configs(ctx: dict) -> None:
    root = ctx["root"]
    api_key = ctx["api_key"]
    email = ctx["email"]

    # ---- 1. API key into config/.api_keys.json ----
    server_entry = {
        "key": api_key,
        "email": email,
        "role": "admin",
        "date_acquired": None,
        "is_active": True,
        "max_connections": 10,
        "last_used": None,
    }
    server_path = os.path.join(root, "config", ".api_keys.json")
    if not os.path.exists(server_path):
        write_json(server_path, [server_entry])
        ok("config/.api_keys.json: created with new API key")
    else:
        try:
            with open(server_path, "r", encoding="utf-8") as f:
                entries = json.load(f)
            if not isinstance(entries, list):
                entries = []
        except (json.JSONDecodeError, OSError):
            warn("config/.api_keys.json unreadable - rewriting from scratch")
            entries = []
        kept = [e for e in entries if isinstance(e, dict) and not _is_placeholder_key(e)]
        changed = len(kept) != len(entries)
        if not any(e.get("key") == api_key for e in kept):
            kept.append(server_entry)
            changed = True
        if changed:
            write_json(server_path, kept)
            ok("config/.api_keys.json: API key installed")
        else:
            ok("config/.api_keys.json: already in sync - untouched")

    # ---- 2. profiles.json -> model filename + OCR folder ----
    prof_path = os.path.join(root, "config", "profiles.json")
    profiles = None
    if os.path.exists(prof_path):
        try:
            with open(prof_path, "r", encoding="utf-8") as f:
                profiles = json.load(f)
            if not isinstance(profiles, dict):
                raise ValueError("not a dict")
        except (json.JSONDecodeError, OSError, ValueError) as e:
            warn(f"profiles.json unreadable ({e}) - left for manual fix; model folder is {ctx['model_folder']}")
            profiles = None
    else:
        warn(f"profiles.json not found - model folder is {ctx['model_folder']}")

    if isinstance(profiles, dict):
        changed_roles = []
        model_name = str(ctx.get("final_model_name") or "")
        # A GGUF model feeds the llama engine, a Basalt pack the basalt engine; both are
        # profile-allowed by filename (model_resolver strips only the .gguf suffix).
        has_model = ctx.get("model_kind", "gguf") in ("gguf", "basalt") and bool(model_name)
        for role, profile in profiles.items():
            if not isinstance(profile, dict):
                continue
            before = (profile.get("allowed_models"), profile.get("ocr_model"))
            profile.pop("allowed_models_folders", None)
            existing_models = profile.get("allowed_models")
            if existing_models is None:
                pass  # admin ("all models") stays all
            elif isinstance(existing_models, list):
                cleaned = [m for m in existing_models if not _is_placeholder_model(m)]
                if has_model and model_name not in cleaned:
                    cleaned.append(model_name)
                profile["allowed_models"] = cleaned
            elif has_model:
                profile["allowed_models"] = [model_name]
            profile["ocr_model"] = ctx.get("ocr_folder") or ""
            if before != (profile.get("allowed_models"), profile.get("ocr_model")):
                changed_roles.append(role)
        if changed_roles:
            write_json(prof_path, profiles)
            ok("profiles.json: model/OCR paths rewired for " + ", ".join(sorted(changed_roles)))
        else:
            ok("profiles.json: already pointing at the right model - untouched")

    # ---- 3. pre-seed last-loaded model so the SERVER boots straight into it ----
    last_path = os.path.join(root, "config", ".last_model_loaded.json")
    has_gguf_model = ctx.get("model_kind", "gguf") == "gguf" and bool(ctx.get("final_model_name"))
    if not has_gguf_model:
        ok(".last_model_loaded.json: no llama.cpp (GGUF) model was selected - left as-is")
    else:
        payload = {"model": ctx["final_model_name"], "path": ctx["model_path"]}
        current = None
        if os.path.exists(last_path):
            try:
                with open(last_path, "r", encoding="utf-8") as f:
                    current = json.load(f)
            except (json.JSONDecodeError, OSError):
                current = None
        if current != payload:
            write_json(last_path, payload)
            ok(f".last_model_loaded.json: SERVER will boot into {ctx['final_model_name']}")

    # ---- 4. patch CONTEXT_WINDOW_TOKENS to the tier value ----
    cfg_py = os.path.join(root, "config", "config.py")
    want_ctx = ctx["tier"]["ctx"]
    try:
        with open(cfg_py, "r", encoding="utf-8") as f:
            src = f.read()
        new_src, n = re.subn(r"(CONTEXT_WINDOW_TOKENS:\s*int\s*=\s*)\d+", rf"\g<1>{want_ctx}", src, count=1)
        if n == 0:
            warn("Could not find CONTEXT_WINDOW_TOKENS in config/config.py - left as-is")
        elif new_src != src:
            with open(cfg_py, "w", encoding="utf-8", newline="\n") as f:
                f.write(new_src)
            ok(f"config/config.py: CONTEXT_WINDOW_TOKENS -> {want_ctx} (tier {ctx['tier']['id']})")
        else:
            ok(f"config/config.py: CONTEXT_WINDOW_TOKENS already {want_ctx} - untouched")
    except OSError as e:
        warn(f"Could not patch config/config.py: {e}")

"""First-run setup wizard backend - status, start, job progress.

    GET  /api/setup/status   needs_setup + checks + GPU/tier/quant menu + current job
    POST /api/setup/start    start the wizard job (downloads + wiring in a worker thread)
    GET  /api/setup/job      the current/last job with per-step status + progress

The heavy lifting lives in utils/init_setup/steps.py (stdlib-only, callable steps).
"""

import asyncio
import logging
import secrets
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

logger = logging.getLogger("COOLEMS.ServerUI.Setup")

router = APIRouter(prefix="/api/setup", tags=["setup"])

_JOB = None
_JOB_SEQ = 0
# Best model for this machine, decided once on every SERVER start (see compute_startup_choice).
_STARTUP_CHOICE: dict = {}


class ModelSelectionIn(BaseModel):
    provider: str = ""
    model: str = ""
    custom_url: str = ""           # user supplied download link (replaces model when set)
    skip: bool = False             # model already on disk: skip the download, wire it only


class SetupStartIn(BaseModel):
    models: list[ModelSelectionIn] = []
    quant: str = ""                # legacy single GGUF choice (llama) - used when models is empty
    download_model: bool = True    # legacy switch for quant
    download_mmproj: bool = True
    download_ocr: bool = True
    ocr_skip: bool = False          # OCR files already on disk: skip the download, wire only
    ocr_model: str = ""             # catalog OCR value ("" = the default, GLM-OCR Q8_0)
    ocr_custom_model_url: str = ""  # custom OCR model link (needs ocr_custom_mmproj_url)
    ocr_custom_mmproj_url: str = "" # custom OCR vision projector link
    email: str = "admin@localhost"
    license_choice: str = "private"
    license_email: str = ""
    company: str = ""
    users_requested: int = 0
    request_text: str = ""


_STEP_TITLES = {
    "llama": "llama.cpp binaries",
    "basalt_engine": "Basalt engine",
    "mmproj": "Vision projector (mmproj)",
    "ocr": "OCR model (GLM-OCR)",
    "providers": "Provider configs (llama/strata/basalt)",
    "wire": "Credentials & config wiring",
    "license": "License",
}


def _job_snapshot():
    if _JOB is None:
        return None
    return {
        "id": _JOB["id"], "state": _JOB["state"], "current": _JOB["current"],
        "steps": [dict(s) for s in _JOB["steps"]], "error": _JOB["error"],
        "result": dict(_JOB.get("result") or {}),
        "started_at": _JOB["started_at"], "finished_at": _JOB["finished_at"],
    }


def compute_startup_choice() -> dict:
    """Best model for this machine - called on every SERVER start (app startup event).

    Recomputed from live hardware + the model catalog (never stored on disk), so the
    recommendation follows the machine the SERVER runs on.
    """
    from utils.init_setup import steps as st
    from utils.init_setup.catalog import best_model_for

    hw = st.hardware_status()
    best = best_model_for(hw.get("arch", "none"), hw.get("vram_mb"),
                          (hw.get("ram") or {}).get("total_mb"))
    best["arch"] = hw.get("arch", "none")
    best["computed_at"] = time.time()
    _STARTUP_CHOICE.clear()
    _STARTUP_CHOICE.update(best)
    logger.info("[SETUP] best model for this machine: %s (%s) - %s",
                best["label"], best["provider"], best["reason"])
    return dict(best)


def _startup_choice() -> dict:
    """The choice made at SERVER start (computed now when the app never ran its startup)."""
    if not _STARTUP_CHOICE:
        return compute_startup_choice()
    return dict(_STARTUP_CHOICE)


def needs_setup_info() -> dict:
    """{needs_setup, reasons, checks, gpu, tier, quants, recommended} - shared with /api/status."""
    from utils.init_setup import steps as st

    from utils.init_setup.catalog import best_quant_for, providers_for_arch
    from utils.init_setup.constants import QUANTS
    from utils.init_setup.gpu import tier_for_vram

    checks = st.setup_checks()
    hw = st.hardware_status()
    gpu_name, vram_mb = hw.get("gpu_name"), hw.get("vram_mb")
    tier = tier_for_vram(vram_mb)
    choice = _startup_choice()
    quants = [{"label": q, "filename": f, "size": s, "repo": r} for (q, f, s, r) in QUANTS]
    gguf_label = choice["label"]
    if choice.get("kind") != "gguf":
        gguf_label = best_quant_for(vram_mb, (hw.get("ram") or {}).get("total_mb"))["label"]
    try:
        import config as cfg
        backend = cfg.normalize_server_backend(getattr(cfg, "SERVER_BACKEND", "local"))
    except Exception:  # noqa: BLE001
        backend = "local"

    reasons = []
    if not checks["api_key"]:
        reasons.append("no_api_key")
    if (backend in ("local", "dynamic") and not checks["llama_binary"]
            and not checks.get("basalt_binary")):
        reasons.append("no_engine")
    needs = bool(reasons)
    warnings = []
    if backend in ("local", "dynamic") and not checks["models"]:
        warnings.append("no_model")
    return {
        "needs_setup": needs, "reasons": reasons, "warnings": warnings,
        "checks": checks,
        "gpu": {"name": gpu_name, "vram_mb": vram_mb},
        "arch": hw.get("arch", "none"), "blackwell": bool(hw.get("blackwell")),
        "providers": providers_for_arch(hw.get("arch", "none")),
        "tier": tier, "quants": quants,
        "recommended": choice["label"], "recommended_reason": choice["reason"],
        "recommended_kind": choice.get("kind"), "recommended_provider": choice.get("provider"),
        "recommended_gguf": gguf_label,
        "recommended_in_vram": bool(choice["in_vram"]),
        "startup_choice": choice,
    }


@router.get("/hardware")
def setup_hardware():
    """Live hardware snapshot (all GPUs + VRAM load, RAM, CPU) - the UI refreshes it every 5 s."""
    from utils.init_setup import steps as st
    return {"ok": True, "hardware": st.hardware_status()}


@router.get("/models")
def setup_models():
    """Provider list + model tables + per-provider dropdown groups (choices, best first).

    Every model row carries its download destination (filename, path) so the Setup tab can
    tell the user where to copy a model when he checks "Skip download".
    """
    from utils.init_setup import steps as st
    data = st.models_for_hardware()
    for group in data.get("choices", []):
        for row in group.get("models", []):
            try:
                info = st.selection_info(group["provider"], row["value"])
            except (KeyError, ValueError):
                continue
            row["filename"] = info["filename"]
            row["path"] = info["path"]
    ocr = data.get("ocr") or {}
    try:
        ocr_info = st.ocr_selection_info("")
        ocr["folder"] = ocr_info["folder"]
        for c in ocr.get("choices", []):
            c["folder"] = ocr_info["folder"]
            c["files"] = [d["label"] for d in ocr_info["downloads"]]
    except (KeyError, ValueError):
        pass
    return {"ok": True, **data}


def _license_info() -> dict:
    """Current license state for the Setup tab (reads config/license_state.json, no network)."""
    from app import license_server

    state = license_server.load_state()
    cache = state.get("last_check") or {}
    confirmed = bool(cache.get("licensed")) and not license_server.is_expired(cache)
    return {
        "choice": state.get("choice") or "",
        "email": (state.get("email") or "").strip(),
        "company": (state.get("company") or "").strip(),
        "confirmed": confirmed,
        "checked_at": cache.get("checked_at") or "",
    }


@router.get("/status")
def setup_status():
    info = needs_setup_info()
    return {"ok": True, **info, "license": _license_info(), "job": _job_snapshot()}


@router.get("/job")
def setup_job():
    return {"ok": True, "job": _job_snapshot()}


@router.post("/license/resend")
async def setup_license_resend():
    """Send the license confirmation again (private: one-time e-mail link; company: re-check).

    Runs one fresh check against the license endpoint right now, so a user who lost the
    confirmation e-mail gets a new one without re-running the whole setup.
    """
    from app import license_server

    state = license_server.load_state()
    choice = state.get("choice")
    if not choice:
        raise HTTPException(status_code=400,
                            detail="No license is registered yet - choose one in "
                                   "Credentials & license and run setup.")
    email = (state.get("email") or "").strip()
    if choice == "private" and not email:
        raise HTTPException(status_code=400,
                            detail="No license e-mail is saved - run setup again with a "
                                   "valid e-mail address.")

    try:
        result = await asyncio.to_thread(license_server.perform_check)
    except license_server.LicenseCheckError as e:
        raise HTTPException(status_code=502, detail=f"License check failed: {e}") from e

    status = (result or {}).get("status")
    reason = (result or {}).get("reason") or ""
    offline = bool((result or {}).get("offline"))
    if offline:
        message = "License endpoint unreachable - the check will be retried automatically."
    elif status == "licensed":
        message = "License confirmed."
    elif choice == "private":
        message = f"Confirmation e-mail sent again to {email} - open the link in it to confirm."
    else:
        message = f"License not confirmed yet ({reason or 'pending'})."

    logger.info("[SETUP] license resend: choice=%s status=%s reason=%s offline=%s",
                choice, status, reason, offline)
    return {"ok": True, "status": status, "reason": reason, "offline": offline,
            "message": message, "license": _license_info()}


def _step(step_id: str, title: str) -> dict:
    return {"id": step_id, "title": title, "status": "pending", "message": "", "progress": None}


def _build_steps(opts: dict) -> list:
    """Job steps: the engine(s) the checked providers need, one step per selected model, ..."""
    providers = {s["provider"] for s in opts["selections"]}
    need_basalt = "basalt" in providers
    need_llama = any(p in ("llama", "strata") for p in providers) or not need_basalt
    steps = []
    if need_llama:
        steps.append(_step("llama", _STEP_TITLES["llama"]))
    if need_basalt:
        steps.append(_step("basalt_engine", _STEP_TITLES["basalt_engine"]))
    for sel in opts["selections"]:
        steps.append(_step(f"model:{sel['provider']}:{sel['model']}",
                           f"Model — {sel['provider']} {sel['label']}"))
    if opts["download_mmproj"] and any(s["kind"] == "gguf" and not s.get("custom")
                                       for s in opts["selections"]):
        steps.append(_step("mmproj", _STEP_TITLES["mmproj"]))
    if opts.get("ocr") or opts["download_ocr"]:
        ocr_label = (opts.get("ocr") or {}).get("label") or ""
        steps.append(_step("ocr", f"OCR model — {ocr_label}" if ocr_label else _STEP_TITLES["ocr"]))
    steps.append(_step("providers", _STEP_TITLES["providers"]))
    steps.append(_step("wire", _STEP_TITLES["wire"]))
    steps.append(_step("license", _STEP_TITLES["license"]))
    return steps


def _sync_step(step_id: str, opts: dict, progress) -> dict:
    """Run one wizard step (blocking - called in a worker thread)."""
    from utils.init_setup import steps as st

    if step_id == "llama":
        return st.run_llama_step(opts.get("gpu_name"), progress=progress)
    if step_id == "basalt_engine":
        return st.run_basalt_engine_step(progress=progress)
    if step_id.startswith("model:"):
        _prefix, provider, model = step_id.split(":", 2)
        sel = next((s for s in opts["selections"]
                    if s["provider"] == provider and s["model"] == model), None)
        if sel is None:
            raise RuntimeError(f"unknown model selection '{step_id}'")
        if sel.get("skip"):
            return {"skipped": True, "path": sel["path"],
                    "message": f"skipped download - copy {sel['filename']} into {sel['folder']}"}
        if sel.get("custom"):
            return st.run_custom_model_step(sel, progress=progress)
        if sel["kind"] == "basalt":
            return st.run_basalt_model_step(sel["filename"], progress=progress)
        return st.run_model_step(sel["label"], progress=progress)
    if step_id == "mmproj":
        labels = []
        for sel in opts["selections"]:
            if sel["kind"] == "gguf" and not sel.get("custom") and sel["label"] not in labels:
                labels.append(sel["label"])
        results = [st.run_mmproj_step(label, progress=progress) for label in labels]
        return {"message": "mmproj: " + ", ".join(labels), "files": results}
    if step_id == "ocr":
        if opts.get("ocr_skip"):
            folder = (opts.get("ocr") or {}).get("folder", "")
            return {"skipped": True, "folder": folder,
                    "message": f"skipped download - copy the OCR model into {folder}"}
        return st.run_ocr_step(opts.get("ocr"), progress=progress)
    if step_id == "providers":
        return st.run_providers_step(opts.get("arch") or "none",
                                     selections=opts["selections"], progress=progress)
    if step_id == "wire":
        ctx = st.build_wire_context_for(
            opts.get("primary"), email=opts["email"], api_key=opts["api_key"],
            tier=opts["tier"], ocr_folder_path=(opts.get("ocr") or {}).get("folder", ""),
        )
        return st.run_wire_step(ctx)
    if step_id == "license":
        from utils.init_setup.licensing import save_choice
        return save_choice(opts.get("license_choice", "private"),
                           email=opts.get("license_email", ""),
                           company=opts.get("company", ""),
                           users_requested=opts.get("users_requested", 0),
                           request_text=opts.get("request_text", ""))
    raise RuntimeError(f"unknown setup step '{step_id}'")


def _normalize_models(body: SetupStartIn, arch: str) -> list[dict]:
    """Validate the wizard's model selections -> list of selection_info() dicts.

    *body.models* is the list of checked (provider, model) pairs; an entry with a
    *custom_url* is a custom model (link) instead of a catalog entry. When the list is
    empty the legacy single *quant* (llama GGUF) choice is honoured; an empty selection is
    allowed (the user chose not to download any model).
    """
    from utils.init_setup import steps as st
    from utils.init_setup.catalog import providers_for_arch
    from utils.init_setup.constants import QUANTS

    allowed = set(providers_for_arch(arch))
    labels = {q[0] for q in QUANTS}
    raw = []
    for m in (body.models or []):
        provider = (m.provider or "").strip().lower()
        model = (m.model or "").strip()
        custom_url = (m.custom_url or "").strip()
        if custom_url:
            raw.append((provider, "", custom_url))
        elif provider or model:
            raw.append((provider, model, ""))
    if not raw and body.download_model and (body.quant or "").strip():
        raw.append(("llama", body.quant.strip(), ""))

    out, seen = [], set()
    for provider, model, custom_url in raw:
        if not provider:
            raise HTTPException(status_code=400,
                                detail="each model selection needs a provider")
        if provider not in allowed:
            raise HTTPException(
                status_code=400,
                detail=f"provider '{provider}' is not available for this machine "
                       f"(available: {', '.join(sorted(allowed))})")
        if not custom_url:
            if not model:
                raise HTTPException(status_code=400,
                                    detail="each model selection needs a provider and a model")
            if provider in ("llama", "strata") and model not in labels:
                raise HTTPException(status_code=400,
                                    detail=f"unknown quant '{model}' for provider '{provider}'")
        try:
            info = st.selection_info(provider, model, custom_url=custom_url)
        except (KeyError, ValueError) as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        key = (provider, info["model"], info["download_url"])
        if key in seen:
            continue
        seen.add(key)
        out.append(info)
    # A "Skip download" choice keeps the selection (engine config + wiring) but downloads nothing.
    skips = [(m.provider or "").strip().lower() for m in (body.models or []) if m.skip]
    for info in out:
        if info["provider"] in skips:
            info["skip"] = True
    return out


def _pick_primary(selections: list[dict]) -> dict | None:
    """The selection that feeds the llama-specific wiring (GGUF preferred: llama -> strata)."""
    if not selections:
        return None
    for provider in ("llama", "strata"):
        for sel in selections:
            if sel["kind"] == "gguf" and sel["provider"] == provider:
                return sel
    return selections[0]


async def _run_job(job: dict, opts: dict) -> None:
    loop = asyncio.get_running_loop()
    try:
        for step in job["steps"]:
            sid = step["id"]
            job["current"] = sid
            step["status"] = "running"

            def progress(done, total, label, _step=step):
                _step["progress"] = {"done": int(done), "total": int(total or 0),
                                     "label": str(label or "")}

            try:
                result = await loop.run_in_executor(
                    None, lambda s=sid, cb=progress: _sync_step(s, opts, cb))
                step["status"] = "done"
                step["message"] = str((result or {}).get("message", "")) or "done"
                job["result"].setdefault("steps", {})[sid] = result
            except Exception as e:  # noqa: BLE001 - shown in the wizard
                step["status"] = "error"
                step["message"] = f"{type(e).__name__}: {e}"
                job["state"] = "error"
                job["error"] = f"{sid}: {step['message']}"
                logger.error("[SETUP] step %s failed: %s", sid, e)
                job["finished_at"] = time.time()
                return
        job["state"] = "done"
        job["current"] = None
        job["finished_at"] = time.time()
        logger.info("[SETUP] wizard finished successfully")
    except Exception as e:  # noqa: BLE001 - never lose the job state
        job["state"] = "error"
        job["error"] = f"{type(e).__name__}: {e}"
        job["finished_at"] = time.time()


@router.post("/start")
async def setup_start(body: SetupStartIn):
    global _JOB, _JOB_SEQ

    if _JOB is not None and _JOB["state"] == "running":
        raise HTTPException(status_code=409, detail="a setup job is already running")

    from utils.init_setup import steps as st

    hw = st.hardware_status()
    arch = hw.get("arch", "none")
    selections = _normalize_models(body, arch)
    email = (body.email or "").strip() or "admin@localhost"

    ocr_sel = None
    if body.download_ocr:
        try:
            ocr_sel = st.ocr_selection_info(
                body.ocr_model, body.ocr_custom_model_url, body.ocr_custom_mmproj_url)
        except (KeyError, ValueError) as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    gpu = st.gpu_status()
    opts = {
        "arch": arch,
        "selections": selections,
        "primary": _pick_primary(selections),
        "download_mmproj": bool(body.download_mmproj),
        "download_ocr": bool(body.download_ocr),
        "ocr_skip": bool(body.ocr_skip),
        "ocr": ocr_sel,
        "email": email,
        "api_key": secrets.token_hex(32),
        "gpu_name": gpu["gpu_name"],
        "tier": gpu["tier"],
        "license_choice": (body.license_choice or "private").strip().lower(),
        "license_email": (body.license_email or "").strip(),
        "company": (body.company or "").strip(),
        "users_requested": int(body.users_requested or 0),
        "request_text": (body.request_text or "")[:4000],
    }
    if opts["license_choice"] not in ("private", "company"):
        raise HTTPException(status_code=400, detail="license_choice must be 'private' or 'company'")

    _JOB_SEQ += 1
    job = {
        "id": _JOB_SEQ,
        "state": "running",
        "current": None,
        "steps": _build_steps(opts),
        "error": "",
        "result": {
            "email": email, "api_key": opts["api_key"],
            "models": [{"provider": s["provider"], "model": s["model"], "path": s["path"]}
                       for s in selections],
            "ocr": ({"model": ocr_sel["model"], "folder": ocr_sel["folder"]} if ocr_sel else None),
        },
        "started_at": time.time(),
        "finished_at": None,
    }
    _JOB = job
    asyncio.create_task(_run_job(job, opts), name="coolems-setup-job")
    return {"ok": True, "job": _job_snapshot()}

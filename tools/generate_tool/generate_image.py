"""Generate Image - GPU-adaptive diffusion pipeline, run as a subprocess.

SELF-UNPACKING TOOL
This tool is MINIMAL on the SERVER: this single .py file plus a tiny tool_manifest.json in
its folder are all that ships to the CLIENT. The heavy runtime (a dedicated venv with
torch/diffusers, plus the worker script embedded below as WORKER_SOURCE) is created ON THE
USER MACHINE at first use, CLIENT-INTERNAL and never in the user's working folder:

    <CLIENT_DIR>/tools/runtimes/generate_tool/
        image_worker.py     <- written from WORKER_SOURCE (hash-verified)
        requirements.txt    <- from TOOL_MANIFEST['requirements']
        .deps_installed     <- marker: pip install already ran for this venv
        venv/               <- dedicated virtual env, REUSED across iterations
        hf_cache/           <- Hugging Face model weights (~10-30 GB), via HF_HOME

The unfold step is the generic bootstrap in tools/tool_bootstrap.py: ensure_tool_runtime()
is idempotent, so an existing healthy runtime is reused and only the FIRST generation pays
setup cost. Model weights are never shipped by us - they come from Hugging Face, and every
file the tool needs lives inside its own runtime folder, so deleting that folder removes
the whole tool (venv + weights) and a fresh machine re-downloads into it.

The pre-flight download streams live progress: the prep script runs huggingface_hub with a
tqdm class (PROGRESS_TQDM_SOURCE) that prints one compact JSON line per ~0.5 s per bar -
{"type":"count"|"total"|"phase",...} - merged by ensure_model_cached() into
.setup_progress.json (stage 'model'). The MODEL_READY / MODEL_NOT_READY line contract and
the non-fatal semantics are unchanged: tracking is informational and can never break the
download or the generation.

GPU-ADAPTIVE TIERING
At every call the PC is probed first (nvidia-smi, stdlib only) and the model files +
pipeline mode are chosen to fit the GPU, so one tool works from a 6 GB laptop card to a
5090. Every tier runs Qwen-Image (Apache 2.0); they differ only by quantization:
    high (>= 24 GB)   Qwen-Image in FP8 storage + cpu offload - the strongest open model in
                      the lineup, ~50 FlowMatchEuler steps, true_cfg_scale 4.0.
    mid  (12-23.9 GB) Qwen-Image in Q4_K_S GGUF (~12.3 GB transformer) + cpu offload.
    low  (< 12 GB)    Qwen-Image in Q3_K_S GGUF (~8.8 GB transformer) + cpu offload - the
                      smallest Qwen footprint.
GGUF tiers load the quantized transformer via QwenImageTransformer2DModel.from_single_file
+ GGUFQuantizationConfig and inject it into a pipeline built from the base repo (config_repo),
so the text encoder / VAE / scheduler come from there.
MULTI-IMAGE: every img2img call uses Qwen-Image-Edit-2511 (QwenImageEditPlusPipeline), which
accepts a LIST of input images and reasons over all of them together - pass several paths in
'reference_images' and the model understands each one.

USER-DEFINED TIER OVERRIDE
config/config.py IMAGE_GEN_TIER_OVERRIDE ('auto'|'high'|'mid'|'low', default 'low') pins
the model line instead of pure auto-classification - a 5090 user can run the small
SANA-Sprint line for seconds-fast images and a ~10 GB download. Delivered to the CLIENT as
an injected exec global. SAFETY: if the probed GPU cannot host the pinned tier, the tool
reports the mismatch and runs the tier the hardware supports rather than failing.

DEFAULT RESOLUTION
width/height omitted -> the user's Settings > Runtime values, read LIVE from the CLIENT
settings.json (default 600x400); an explicit caller value always wins. The worker snaps to
tier-safe multiples (32 on high/low, 16 on mid) and clamps to the tier's max_pixels budget
either way, so an oversized request renders smaller and is upscaled to the exact size.
"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "generate_image",
        "description": "Generate an image from a text prompt, optionally editing/combining ONE OR MORE reference images (Qwen-Image-Edit-2511 understands all inputs together). Saves PNG in .temp/images/ and returns the image data. width/height default to user settings (600x400), snapped and clamped to the GPU tier's pixel budget; oversized requests render clamped and upscale to exact size.",
        "parameters": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "Text description of the image."
                },
                "height": {
                    "type": "integer",
                    "description": "Height px; omit unless user asked for a size."
                },
                "width": {
                    "type": "integer",
                    "description": "Width px; omit unless user asked for a size."
                },
                "num_inference_steps": {
                    "type": "integer",
                    "description": "Inference steps.",
                    "default": 9
                },
                "guidance_scale": {
                    "type": "number",
                    "description": "Guidance scale.",
                    "default": 0.0
                },
                "output_filename": {
                    "type": "string",
                    "description": "Output name without extension."
                },
                "reference_images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "One or more reference image paths (inside working_root). The model receives and understands ALL of them together - use this to combine/edit multiple images."
                },
                "reference_image": {
                    "type": "string",
                    "description": "Single reference image path (back-compat; prefer reference_images for multiple)."
                },
                "strength": {
                    "type": "number",
                    "description": "img2img strength 0.0-1.0 (ignored by Qwen-Image-Edit, which is instruction-based).",
                    "default": 0.6
                }
            },
            "required": ["prompt"]
        }
    }
}

import json
import logging
import subprocess

# SERVER local-dev import. On the CLIENT this line is stripped by the loader and the
# constant arrives via tools_response 'config_constants' (injected into exec globals).
from config import IMAGE_GEN_TIER_OVERRIDE, IMAGE_SUBPROCESS_TIMEOUT  # noqa: F401

from ._gi_tiers import (TIER_MIN_VRAM_MIB, classify_tier, client_image_gen_resolution,
                        effective_timeout, probe_gpu, tier_config_for, tier_override)
from ._gi_model_cache import bootstrap_timeout, ensure_model_cached
from ._gi_model_prep import tool_env
from ._gi_worker_source import WORKER_SOURCE
# Delivery-only imports: the SERVER ships a same-package dep only when the TOOL source
# imports it, and the CLIENT shares every installed dep's public names with its siblings.
# These three are used by the sibling deps, not by generate_image() itself.
from ._gi_progress_source import PROGRESS_TQDM_SOURCE  # noqa: F401
from ._gi_model_bars import match_known_file  # noqa: F401
from ._gi_model_merge import merge_model_progress  # noqa: F401

logger = logging.getLogger("COOLEMS.Tools.Generate")



# ---------------------------------------------------------------------------
# Tool manifest (mirrors tools/generate_tool/tool_manifest.json on the SERVER). The SERVER ships its copy
# with tool_code_response; the loader injects it into exec globals as TOOL_MANIFEST, which
# _active_manifest() prefers. This in-file dict is only the FALLBACK for a legacy server
# that does not ship one.

_DEFAULT_MANIFEST = {
        "name": "generate_image",
        "version": 26,  # mirrors tools/generate_tool/tool_manifest.json - only used when a legacy SERVER ships no TOOL_MANIFEST at all
        "runtime_name": "generate_tool",
        "requirements": ["torch==2.9.1+cu128", "diffusers>=0.40", "transformers", "accelerate>=0.17.0", "gguf"],
        "extra_index_urls": ["https://download.pytorch.org/whl/cu128"],
    }

WORKER_FILENAME = "image_worker.py"

def _active_manifest() -> dict:
    """The SERVER-shipped TOOL_MANIFEST global when present, else the in-file default."""
    m = globals().get("TOOL_MANIFEST")  # noqa: B009 - injected symbol by design
    if isinstance(m, dict) and m.get("runtime_name"):
        return m
    return _DEFAULT_MANIFEST


def generate_image(
    prompt: str,
    height: int = None,
    width: int = None,
    num_inference_steps: int = 9,
    guidance_scale: float = 0.0,
    output_filename: str = "generated_image",
    reference_images: list = None,
    reference_image: str = None,
    strength: float = 0.6
) -> dict:
    """Generate an image via the GPU-adaptive pipeline (subprocess in the tool venv).

    PROBES THE CLIENT'S NVIDIA GPU FIRST and picks tier-appropriate model files plus
    pipeline mode, so any card from a 6 GB laptop 3060 to a 5090 runs comfortably.
    Every tier runs Qwen-Image (Apache 2.0), differing only by quantization:
      high  (>= 24 GB)   Qwen-Image in FP8 + cpu offload.
      mid   (12-23.9 GB) Qwen-Image in Q4_K_S GGUF + cpu offload.
      low   (< 12 GB)    Qwen-Image in Q3_K_S GGUF + cpu offload (smallest footprint).
    Multi-image: pass several paths in reference_images - Qwen-Image-Edit-2511 receives
    and reasons over ALL of them together.

    width/height omitted -> the user's Settings > Runtime values, read LIVE from the
    CLIENT settings.json (default 600x400); an explicit caller value always wins. The
    worker snaps to tier-safe multiples and clamps to the tier's max_pixels budget either
    way. config IMAGE_GEN_TIER_OVERRIDE ('auto'|'high'|'mid'|'low') pins the line
    regardless of hardware - see the module docstring for semantics and safety.

    Returns dict with status/filename/file_path/image_base64/width/height/message.
    """
    try:
        from ..utils import get_working_root, is_image_file, validate_filename, locate_scratch_image
        from ..path_guard import validate_file_access
        # Generic self-unpacking bootstrap (shared module tools.tool_bootstrap):
        # rewritten by the loader to 'ensure_tool_runtime = tool_bootstrap.ensure_tool_runtime'.
        from ..tool_bootstrap import ensure_tool_runtime

        # (2026-10-03) Default resolution from Settings > Runtime tab: an explicit caller
        # value wins; otherwise the per-machine pick in settings.json applies LIVE.
        if width is None or height is None:
            client_res = client_image_gen_resolution()
            if client_res:
                cw, ch = client_res
                width = cw if width is None else width
                height = ch if height is None else height
        width = int(width) if width is not None else 600
        height = int(height) if height is not None else 400
        # Tool calls routinely send null for optional numbers (`"num_inference_steps": null`).
        # Normalize ONCE here: the worker would otherwise pass None straight into a pipeline
        # and fail with an opaque TypeError deep inside diffusers (2026-10-23).
        try:
            num_inference_steps = int(num_inference_steps)
        except (TypeError, ValueError):
            num_inference_steps = 9
        try:
            guidance_scale = float(guidance_scale)
        except (TypeError, ValueError):
            guidance_scale = 0.0

        logger.info("generate_image called - starting subprocess execution")
        logger.info(f"  prompt: {prompt}")
        logger.info(f"  height: {height}, width: {width}")
        logger.info(f"  num_inference_steps: {num_inference_steps}, guidance_scale: {guidance_scale}")
        logger.info(f"  output_filename: {output_filename}")

        # GPU probe -> tier (2026-09-12): pick the model files + pipeline mode that fit
        # this machine. No NVIDIA GPU / unreadable nvidia-smi -> 'high' = legacy path,
        # so behavior on unknown hardware is exactly what it was before tiering.
        gpu_info = probe_gpu()
        auto_tier = classify_tier(gpu_info)
        # (2026-09-20 user-defined override): config IMAGE_GEN_TIER_OVERRIDE pins the model
        # line so a big card can deliberately run the smaller/faster one. Applied only when a
        # GPU was actually probed - unknown hardware keeps the legacy 'high' path exactly as
        # before tiering, and an unaffordable pin falls back to the auto tier (no OOM).
        tier = auto_tier
        pinned = tier_override() if gpu_info else ""
        if pinned and pinned != "auto":
            min_vram = TIER_MIN_VRAM_MIB.get(pinned, 0)
            if int(gpu_info.get("vram_mib") or 0) < min_vram:
                logger.warning(
                    f"  IMAGE_GEN_TIER_OVERRIDE={pinned!r} needs >= {min_vram // 1024} GB VRAM but this "
                    f"GPU has {gpu_info.get('vram_mib', 0)} MiB - falling back to auto tier '{auto_tier}'")
            else:
                tier = pinned
                if tier != auto_tier:
                    logger.info(f"  IMAGE_GEN_TIER_OVERRIDE={tier!r} overrides auto classification "
                                f"(auto would have picked '{auto_tier}')")
        cfg = tier_config_for(tier)

        # v21: Qwen/Qwen-Image is tuned for ~50 FlowMatchEuler steps; the tool schema ships
        # 9 (a Z-Image-turbo number), so when the caller left the default in place we swap
        # in the qwen trajectory. An explicit user step count always wins - detectable by
        # any value other than the schema default of 9.
        if str(cfg.get("pipeline") or "") == "qwen_image" and int(num_inference_steps) == 9:
            num_inference_steps = 50
        if gpu_info:
            logger.info(f"  GPU probe: {gpu_info['name']} | "
                        f"{gpu_info.get('vram_mib', 0)} MiB VRAM | sm_{gpu_info.get('compute_cap', '?')}")
        else:
            logger.warning("  GPU probe found no NVIDIA GPU - using the legacy bf16 path")
        logger.info(f"  Tier '{tier}': pipeline={cfg.get('pipeline', 'qwen_image')} "
                    f"model={cfg['model_id']} dtype={cfg['dtype']} "
                    f"offload={bool(cfg.get('offload'))} max_pixels={cfg.get('max_pixels')}")
        # v24: flag oversized requests now - the worker generates at the tier budget and
        # LANCZOS-upscales to these exact dimensions before saving.
        if int(width) * int(height) > int(cfg.get("max_pixels") or 0):
            logger.info(f"  Request {width}x{height} exceeds the '{tier}' tier budget "
                        f"({cfg.get('max_pixels')} px) - will upscale to exact size after generation")

        # Ensure filename doesn't have extension.
        if output_filename.endswith('.png'):
            output_filename = output_filename[:-4]

        # SECURITY (2026-07-15): user-supplied output filenames may contain
        # separators or '..' -- validate before passing to the worker subprocess.
        try:
            validate_filename(output_filename, label="Output filename")
        except ValueError as e:
            return {
                "status": "error",
                "filename": None,
                "file_path": None,
                "image_base64": None,
                "width": width,
                "height": height,
                "message": f"Invalid output filename: {e}"
            }

        # Unfold this tool's own runtime on the user machine (idempotent - reuses
        # the venv/worker from previous iterations; first run pays setup cost).
        try:
            rt = ensure_tool_runtime(
                _active_manifest(),
                worker_source=WORKER_SOURCE,
                worker_filename=WORKER_FILENAME,
                bootstrap_timeout=bootstrap_timeout(),
            )
        except Exception as e:
            logger.error(f"[generate_image] Runtime bootstrap failed: {e}")
            return {
                "status": "error",
                "filename": None,
                "file_path": None,
                "image_base64": None,
                "width": width,
                "height": height,
                "message": f"Tool runtime setup failed: {e}"
            }

        # Prepare the tier's model cache with its OWN budget BEFORE generation.
        # First run on a fresh machine downloads the tier's repos into <runtime_dir>/hf_cache
        # - high tier: Qwen/Qwen-Image + Qwen-Image-Edit-2511 (bf16 weights, fp8 at load);
        # mid/low tiers: the base repo (config) + the tier's GGUF transformer file + the
        # Edit-2511 GGUF file for multi-image. Later runs are a couple of seconds.
        # Non-fatal: the worker has its own per-tier download budget as a net.
        try:
            # Every tier needs the base config repo + the tier's model repo + the Edit repo
            # for multi-image. Pass them as a list so ONE prep-script run downloads them all
            # sequentially with one shared progress state. For GGUF tiers the base repo
            # (config_repo) supplies the text encoder / VAE / scheduler; the GGUF repo holds
            # the quantized transformer file (downloaded by filename in the worker).
            model_ids = []
            config_repo = cfg.get("config_repo")
            if isinstance(config_repo, str) and config_repo.strip():
                model_ids.append(config_repo)
            if cfg["model_id"] not in model_ids:
                model_ids.append(cfg["model_id"])
            edit_id = cfg.get("edit_model_id")
            if isinstance(edit_id, str) and edit_id.strip() and edit_id not in model_ids:
                model_ids.append(edit_id)
            ensure_model_cached(rt, model_ids)
        except Exception as e:
            logger.warning(f"  Model preparation failed ({e}) - the worker will attempt "
                           f"a download inside its own subprocess budget")

        # Build task JSON - include working_root + tier config for the subprocess.
        effective_working = get_working_root()
        task = {
            "prompt": prompt,
            "width": width,
            "height": height,
            "num_inference_steps": num_inference_steps,
            "guidance_scale": guidance_scale,
            "output_filename": output_filename,
            "working_root": effective_working,
            # GPU tier choice: which pipeline + files to load and how.
            "pipeline": cfg.get("pipeline", "qwen_image"),
            "model_id": cfg["model_id"],
            # GGUF tiers: the quantized transformer file + the base repo that supplies the
            # text encoder / VAE / scheduler config.
            "gguf_file": cfg.get("gguf_file"),
            "config_repo": cfg.get("config_repo"),
            # Multi-image edit repo (Qwen-Image-Edit-2511) + its GGUF sibling for gguf tiers.
            "edit_model_id": cfg.get("edit_model_id"),
            "edit_gguf_file": cfg.get("edit_gguf_file"),
            "dtype": cfg.get("dtype", "bf16"),
            "offload": bool(cfg.get("offload")),
            "max_pixels": cfg.get("max_pixels"),
        }

        # Determine mode - SECURE: validate every reference image inside working_root.
        # reference_images (list) is the multi-image path; reference_image (single) is
        # back-compat. Both are accepted; order is preserved.
        ref_paths = []
        if isinstance(reference_images, (list, tuple)):
            ref_paths.extend(str(p) for p in reference_images if p)
        if reference_image:
            ref_paths.append(str(reference_image))

        validated_refs = []
        for rp in ref_paths:
            try:
                validated = validate_file_access(rp, effective_working, label="Reference image")
            except (ValueError, FileNotFoundError) as e:
                validated = locate_scratch_image(rp, effective_working)
                if validated:
                    logger.info(f"  Reference image found in the scratch folder: {validated}")
                else:
                    logger.warning(f"  Reference image rejected by path guard: {e}")
            if validated and is_image_file(validated):
                validated_refs.append(validated)
            else:
                logger.warning(f"  Reference path is not a valid image: {rp}")

        if validated_refs:
            mode = "img2img"
            task["reference_images"] = validated_refs
            task["strength"] = strength
            logger.info(f"  Mode: image-to-image with {len(validated_refs)} reference(s): {validated_refs}")
        else:
            mode = "text2img"

        if mode == "text2img":
            logger.info("  Mode: text-to-image")

        # Build command against the SELF-UNPACKED runtime (never __file__ paths).
        cmd = [rt["python_exe"], rt["worker_script"], f"--mode={mode}"]
        timeout_s = effective_timeout(cfg)
        if cfg.get("offload"):
            logger.info(f"  Offloaded tier: subprocess budget {timeout_s}s (vs "
                        f"{IMAGE_SUBPROCESS_TIMEOUT}s resident)")
        logger.info(f"  Running: {' '.join(cmd)}")

        try:
            result = subprocess.run(
                cmd,
                input=json.dumps(task),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout_s,
                env=tool_env(rt),
                # Explicit UTF-8: text=True alone uses the Windows locale default (cp1252),
                # and the worker's JSON can carry non-Latin text (prompts, tracebacks that
                # quote model file paths). A cp1252 decode failure inside subprocess's reader
                # thread yielded an empty stdout, so the real error was lost and reported as
                # 'Unknown subprocess error'. utf-8 + replace never fails the call.
                text=True, encoding="utf-8", errors="replace"
            )
        except subprocess.TimeoutExpired:
            # The model cache was already prepared before this step (2026-09-12), so a
            # timeout here means the GENERATION itself was too slow - typically CPU-only.
            error_msg = (
                f"Image generation timed out ({timeout_s} seconds). The model "
                f"cache was ready, so this usually means a CPU-only machine or an unusually "
                f"slow GPU/disk. Tier '{tier}' used pipeline {cfg.get('pipeline', 'qwen_image')} "
                f"model {cfg['model_id']} (dtype={cfg.get('dtype')}, offload={bool(cfg.get('offload'))}). "
                f"Check that the tool venv can use CUDA (torch.cuda.is_available())."
            )
            logger.error(f"  Timeout: {error_msg}")
            return {
                "status": "error",
                "filename": None,
                "file_path": None,
                "image_base64": None,
                "width": width,
                "height": height,
                "message": error_msg
            }

        if result.returncode != 0:
            # The worker reports its real error as a JSON line on STDOUT (stderr is usually
            # empty) - parse it first so the actual cause reaches the user instead of an
            # opaque 'Unknown subprocess error' (2026-09-12 client fix).
            error_msg = None
            try:
                candidate = json.loads(result.stdout.strip().splitlines()[-1])
                if isinstance(candidate, dict) and candidate.get("status") == "error":
                    error_msg = str(candidate.get("message") or "")[:2000]
            except (json.JSONDecodeError, IndexError):
                pass
            if not error_msg:
                error_msg = result.stderr.strip()[-2000:] if result.stderr else "Unknown subprocess error"
            logger.error(f"  Subprocess error: {error_msg}")
            return {
                "status": "error",
                "filename": None,
                "file_path": None,
                "image_base64": None,
                "width": width,
                "height": height,
                "message": error_msg
            }

        try:
            response = json.loads(result.stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError) as e:
            error_msg = f"Failed to parse worker output: {str(e)}\n{result.stdout[-500:]}"
            logger.error(f"  {error_msg}")
            return {
                "status": "error",
                "filename": None,
                "file_path": None,
                "image_base64": None,
                "width": width,
                "height": height,
                "message": error_msg
            }

        if response.get("status") == "ok":
            logger.info(f"  \u2713 Image generated successfully: {response.get('filename')}")
            logger.info(f"  \u2713 File path: {response.get('file_path')}")
            logger.info(f"  \u2713 Image size: {len(response.get('image_base64', ''))} bytes (base64)")
        else:
            logger.error(f"  Worker reported error: {response.get('message')}")

        return response

    except Exception as e:
        error_msg = f"Unexpected error: {str(e)}"
        logger.error(f"  {error_msg}")
        import traceback
        logger.debug(traceback.format_exc())
        return {
            "status": "error",
            "filename": None,
            "file_path": None,
            "image_base64": None,
            "width": width,
            "height": height,
            "message": error_msg
        }

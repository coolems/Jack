"""generate_image - embedded WORKER_SOURCE: the script that runs in the tool's own venv."""




# ---------------------------------------------------------------------------
# Embedded worker source (runs in the tool's OWN venv, never in this process).
# Single-quoted triple string: the worker uses only double-quoted docstrings.
# ---------------------------------------------------------------------------
WORKER_SOURCE = '''"""Image Generation Worker - runs in the self-unpacked tool venv subprocess.
Reads a JSON task from stdin, generates an image and writes the PNG into working_root,
printing a single JSON result line to stdout.
QWEN-IMAGE WORKER: the task carries 'pipeline' ('qwen_image'), 'model_id',
'dtype' ('bf16'|'fp8'|'gguf'), 'offload', plus 'config_repo'/'gguf_file' for GGUF tiers.
Multi-image: 'reference_images' (list) is passed to QwenImageEditPlusPipeline, which
receives and reasons over every input image together.
"""

import sys
import os
import json
import math
import base64
import io
import argparse


def _get_working_dir(task):
    """Get the working directory from task.

    there is NO fallback to a hardcoded project root.
    The caller MUST provide a valid, existing working_root; otherwise we raise
    so main() can emit an error JSON instead of writing outside it.
    """
    working_root = task.get("working_root")
    if not working_root or not os.path.isdir(working_root):
        raise ValueError(
            "Task is missing a valid 'working_root' directory; refusing to "
            f"write outside it (got: {working_root!r})."
        )
    return working_root


def _validate_filename(filename):
    """reject output filenames with separators, traversal or absolute paths.

    Returns the sanitized basename to be used for the output file.
    """
    if filename is None:
        raise ValueError("Output filename must not be empty.")
    name = str(filename).strip()
    # Strip any directory part -- only the final basename is allowed
    name = os.path.basename(name.replace("\\\\", "/"))
    if not name or name in (".", ".."):
        raise ValueError(f"Invalid output filename: {filename!r}")
    for bad in ("/", "\\\\", ".."):
        if bad in name:
            raise ValueError(f"Invalid output filename (contains {bad!r}): {name!r}")
    return name


def _clamp_resolution(task, snap=32):
    """Clamp width/height to a tier-safe multiple (snap), then to the max_pixels budget."""
    width = int(task.get("width", 600)) // snap * snap
    height = int(task.get("height", 400)) // snap * snap
    max_pixels = task.get("max_pixels")
    if not max_pixels or max_pixels <= 0:
        return max(width, snap), max(height, snap)
    target = float(max_pixels)
    if width * height <= target:
        return max(width, snap), max(height, snap)
    # v24 (ASPECT FIX): the old loop shrank one dimension at a time, which skewed the
    # aspect badly for oversized requests (3840x2160 -> 1312x1344: nearly square). Now
    # scale BOTH dimensions by ONE factor so the aspect ratio is preserved - what matters
    # when _maybe_upscale later resizes the result back to the exact requested size.
    f = math.sqrt(target / float(width * height))
    width = max(snap, int(width * f) // snap * snap)
    height = max(snap, int(height * f) // snap * snap)
    while width * height > target:  # safety net: floor() can still land just over
        if width >= height and width > snap:
            width -= snap
        elif height > snap:
            height -= snap
    return max(width, snap), max(height, snap)


def _load_pipeline(pipeline_cls, task):
    """Load the tier-appropriate Qwen-Image pipeline (model/dtype/offload from the task).

    dtype 'gguf' (low/mid tiers): the transformer is loaded from a GGUF quantized
    checkpoint via QwenImageTransformer2DModel.from_single_file + GGUFQuantizationConfig,
    then injected into the pipeline built from the base repo (config_repo) so the text
    encoder / VAE / scheduler come from there. dtype 'fp8' (high tier): the transformer
    stays in FP8 e4m3fn storage with bf16 compute via layerwise casting. dtype 'bf16':
    plain load. Local-first: a cached snapshot loads without network.
    Returns (pipe, loaded_model_id, loaded_dtype).
    """
    import torch

    dtype_name = str(task.get("dtype", "bf16")).lower()
    offload = bool(task.get("offload"))
    config_repo = str(task.get("config_repo") or task.get("model_id") or "").strip()
    loaded_model_id = task.get("model_id") or config_repo
    loaded_dtype = dtype_name

    if dtype_name == "gguf":
        from huggingface_hub import hf_hub_download
        from diffusers import GGUFQuantizationConfig, QwenImageTransformer2DModel

        gguf_file = str(task.get("gguf_file") or "").strip()
        if not gguf_file:
            raise ValueError("gguf tier requires a 'gguf_file' in the task")
        try:
            gguf_path = hf_hub_download(repo_id=task["model_id"], filename=gguf_file,
                                        local_files_only=True)
        except Exception:
            gguf_path = hf_hub_download(repo_id=task["model_id"], filename=gguf_file)
        transformer = QwenImageTransformer2DModel.from_single_file(
            gguf_path,
            quantization_config=GGUFQuantizationConfig(compute_dtype=torch.bfloat16),
            config=config_repo,
            subfolder="transformer",
            torch_dtype=torch.bfloat16,
        )
        try:
            pipe = pipeline_cls.from_pretrained(config_repo, transformer=transformer,
                                                torch_dtype=torch.bfloat16,
                                                local_files_only=True)
        except Exception:
            pipe = pipeline_cls.from_pretrained(config_repo, transformer=transformer,
                                                torch_dtype=torch.bfloat16)
    else:
        model_id = task.get("model_id") or config_repo
        try:
            pipe = pipeline_cls.from_pretrained(model_id, torch_dtype=torch.bfloat16,
                                                local_files_only=True)
        except Exception:
            pipe = pipeline_cls.from_pretrained(model_id, torch_dtype=torch.bfloat16)

        # fp8 tier (high): keep the transformer in FP8 e4m3fn STORAGE with bf16 compute
        # via diffusers' layerwise casting (>= 0.40). The upcast happens per-layer on the
        # fly - half the VRAM of a resident bf16, no Transformer Engine needed. Loading
        # starts from bf16 so F8_E4M3 checkpoint tensors are cast to a usable module dtype
        # first; layerwise casting then shrinks storage back to fp8.
        if dtype_name == "fp8":
            try:
                pipe.transformer.enable_layerwise_casting(
                    storage_dtype=torch.float8_e4m3fn, compute_dtype=torch.bfloat16)
            except Exception as e:
                import logging as _lg
                _lg.getLogger("worker").warning(f"layerwise fp8 unavailable ({e}); using bf16")

    if offload and torch.cuda.is_available():
        # Stream the big components (transformer / text encoder) from CPU RAM to the GPU
        # one at a time - keeps peak VRAM low on smaller cards.
        pipe.enable_model_cpu_offload()
    else:
        pipe.to("cuda" if torch.cuda.is_available() else "cpu")
    return pipe, loaded_model_id, loaded_dtype


def _maybe_upscale(task, image):
    """the tier's max_pixels budget (4K support).

    The diffusion models are trained up to ~1328x1328 (Qwen-Image) / 1024px (SANA), so a
    3840x2160 request is generated at the clamped size and then LANCZOS-upscaled here
    no new model downloads, works on every tier. The result JSON reports both: width/height
    are the SAVED dimensions; _gen_width/_gen_height what the pipeline actually rendered.
    """
    try:
        req_w = int(task.get("width"))
        req_h = int(task.get("height"))
    except (TypeError, ValueError):
        return image
    gen_w, gen_h = task.get("_used_width"), task.get("_used_height")
    if not req_w or not req_h or not gen_w or not gen_h:
        return image
    if req_w == int(gen_w) and req_h == int(gen_h):
        return image
    # Only upscale (requested > generated); a smaller request is already handled by the clamp.
    if req_w <= int(gen_w) and req_h <= int(gen_h):
        return image
    from PIL import Image as _PILImage  # Resampling lives on the module, not the instance

    resized = image.resize((req_w, req_h), _PILImage.Resampling.LANCZOS)
    task["_upscaled_from"] = f"{int(gen_w)}x{int(gen_h)}"
    return resized


def _save_and_encode(task, image):
    """Save *image* in the scratch image folder and return the ok-result dict.

    SCRATCH POLICY: generated images are scratch artifacts,
    so they land in <working_root>/.temp/images/ - never in the working_root top level.
    The path stays inside working_root (containment check below still applies).
    """
    working_dir = _get_working_dir(task)
    safe_name = _validate_filename(task.get("output_filename", "generated_image"))
    output_dir = os.path.join(working_dir, ".temp", "images")
    os.makedirs(output_dir, exist_ok=True)
    filepath = os.path.normpath(os.path.join(output_dir, f"{safe_name}.png"))

    # SECURITY (2026-07-15): final containment check -- the output file must
    # stay inside working_root (realpath resolves symlinks/..).
    real_file = os.path.realpath(filepath)
    real_wr = os.path.realpath(working_dir)
    if not (real_file == real_wr or real_file.startswith(real_wr + os.sep)):
        raise ValueError(f"Output path escapes working_root: {filepath}")

    # v24: honor a request that exceeded the tier budget - save at EXACTLY the asked size.
    image = _maybe_upscale(task, image)

    image.save(filepath)

    buffered = io.BytesIO()
    image.save(buffered, format="PNG")
    img_base64 = base64.b64encode(buffered.getvalue()).decode("utf-8")

    return {
        "status": "ok",
        "filename": f"{safe_name}.png",
        "file_path": filepath,
        "image_base64": img_base64,
        "width": image.width,
        "height": image.height,
        "_gen_width": task.get("_used_width"),
        "_gen_height": task.get("_used_height"),
        "_upscaled_from": task.get("_upscaled_from"),
    }


def _qwen_cfg_scale(task):
    """True-CFG scale for Qwen/Qwen-Image (high tier).

    The repo default is true_cfg_scale=4.0 with a negative prompt. A caller value of
    0 / missing / <= 1 means 'use the model default'; a larger explicit value is
    honored as-is - same convention SANA-Sprint's guidance helper uses.
    """
    try:
        gs = float(task.get("guidance_scale") or 0.0)
    except (TypeError, ValueError):
        gs = 0.0
    return gs if gs > 1.0 else 4.0


def _load_reference_images(task):
    """Load the reference image(s) from the task into a list of PIL images.

    Accepts BOTH shapes the host may send:
      * 'reference_images': a LIST of paths (multi-image - the model receives and
        understands every one of them), and/or
      * 'reference_image':  a single path (back-compat).
    Order is preserved. Returns a list (possibly empty for pure text2img).
    """
    from diffusers.utils import load_image

    paths = []
    refs = task.get("reference_images")
    if isinstance(refs, (list, tuple)):
        paths.extend(str(p) for p in refs if p)
    single = task.get("reference_image")
    if single:
        paths.append(str(single))

    images = []
    for p in paths:
        images.append(load_image(p))
    return images


def generate_text_to_image(task):
    """Generate image from a text prompt (Qwen-Image, tier-chosen quant)."""
    pipeline_name = str(task.get("pipeline") or "qwen_image").lower()
    if pipeline_name not in ("qwen_image", "qwen"):
        raise ValueError(f"Unknown pipeline {pipeline_name!r} for text2img "
                         f"(this worker supports qwen_image only)")

    from diffusers import QwenImagePipeline

    prompt = task["prompt"]
    # Qwen-Image requires multiples of 32.
    width, height = _clamp_resolution(task, snap=32)
    task["_used_width"], task["_used_height"] = width, height

    # ~50 FlowMatchEuler steps is the model's tuned trajectory; an explicit caller
    # step count always wins.
    num_inference_steps = task.get("num_inference_steps") or 50
    pipe, lm_id, ld_ty = _load_pipeline(QwenImagePipeline, task)
    task["_loaded_model_id"], task["_loaded_dtype"] = lm_id, ld_ty
    image = pipe(
        prompt=prompt,
        negative_prompt="",
        true_cfg_scale=_qwen_cfg_scale(task),
        height=height,
        width=width,
        num_inference_steps=num_inference_steps,
    ).images[0]

    result = _save_and_encode(task, image)
    result["message"] = "Image generated successfully"
    return result


def _qwen_edit_task(task):
    """A copy of the task re-pointed at the Edit repo (img2img / multi-image).

    Qwen-Image-Edit-2511 is a SEPARATE repo/architecture from Qwen-Image, so the
    pipeline must be loaded from `edit_model_id` (or its GGUF sibling) while every
    other task field (dtype/offload/max_pixels) stays as the tier configured it.
    """
    t = dict(task)
    edit_id = str(t.get("edit_model_id") or "").strip()
    if edit_id:
        t["model_id"] = edit_id
        # GGUF tiers: point at the Edit repo's own GGUF file so the multi-image
        # pipeline loads quantized weights too.
        edit_gguf = str(t.get("edit_gguf_file") or "").strip()
        if edit_gguf:
            t["gguf_file"] = edit_gguf
    return t


def generate_image_to_image(task):
    """Generate/transform from ONE OR MORE reference images + prompt.

    Uses QwenImageEditPlusPipeline (Qwen-Image-Edit-2511), which accepts a LIST of
    input images and reasons over all of them together - the multi-image capability.
    There is NO strength parameter on this path (instruction-based editing), so
    task['strength'] is intentionally ignored.
    """
    pipeline_name = str(task.get("pipeline") or "qwen_image").lower()
    if pipeline_name not in ("qwen_image", "qwen"):
        raise ValueError(f"Unknown pipeline {pipeline_name!r} for img2img "
                         f"(this worker supports qwen_image only)")

    from diffusers import QwenImageEditPlusPipeline

    prompt = task["prompt"]
    width, height = _clamp_resolution(task, snap=32)
    task["_used_width"], task["_used_height"] = width, height

    ref_images = _load_reference_images(task)
    if not ref_images:
        raise ValueError("img2img mode requires at least one reference image")

    num_inference_steps = task.get("num_inference_steps") or 50
    pipe, lm_id, ld_ty = _load_pipeline(QwenImageEditPlusPipeline, _qwen_edit_task(task))
    task["_loaded_model_id"], task["_loaded_dtype"] = lm_id, ld_ty
    image = pipe(
        image=ref_images,
        prompt=prompt,
        negative_prompt="",
        true_cfg_scale=_qwen_cfg_scale(task),
        height=height,
        width=width,
        num_inference_steps=num_inference_steps,
    ).images[0]

    result = _save_and_encode(task, image)
    result["message"] = "Image transformed successfully"
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["text2img", "img2img"], required=True)
    args, remaining = parser.parse_known_args()

    # Read task from stdin.
    try:
        task = json.load(sys.stdin)
    except json.JSONDecodeError as e:
        print(json.dumps({"status": "error", "message": f"Invalid JSON on stdin: {e}"}))
        sys.exit(1)

    try:
        if args.mode == "text2img":
            result = generate_text_to_image(task)
        elif args.mode == "img2img":
            result = generate_image_to_image(task)
        else:
            result = {"status": "error", "message": f"Unknown mode: {args.mode}"}

        # Report the tier choice so logs show which pipeline ran.
        if isinstance(result, dict):
            result["pipeline"] = task.get("pipeline") or "qwen_image"
            # Report what ACTUALLY loaded (the quant the tier selected).
            result["model_id"] = task.get("_loaded_model_id") or task.get("model_id")
            result["dtype"] = task.get("_loaded_dtype") or task.get("dtype")
            result["offload"] = bool(task.get("offload"))

        # Output result as JSON to stdout.
        print(json.dumps(result))
    except Exception as e:
        import traceback
        error_msg = f"{str(e)}\\n{traceback.format_exc()}"
        print(json.dumps({"status": "error", "message": error_msg}))
        sys.exit(1)


if __name__ == "__main__":
    main()

'''

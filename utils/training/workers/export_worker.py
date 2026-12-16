"""Export worker (runs in a subprocess on the SERVER).

Packages a trained job into one of several output forms. Heavy dependencies are imported
lazily so the module imports on a bare interpreter. Config keys:

    base_model    the base model repo the adapter was trained against (merged/gguf)
    adapter_dir   directory holding the LoRA adapter (adapter_model.safetensors + tokenizer)
    full_model_dir  directory holding a full fine-tuned (FFT) model - set for FFT jobs;
                    when present, adapter export is rejected and merged/gguf use it directly
    method        "adapter" | "merged" | "gguf"  (default "gguf")
    quant         for method=gguf: q8_0 | q6_k | q5_k_m | q4_k_m | q3_k_m (default q6_k)
    output_dir    where the result is written (relative -> training root, absolute
                  allowed; default <job>/export)

Output forms:
    adapter   copy the LoRA adapter folder as-is (small, re-usable, needs the base model)
    merged    merge adapter + base into bf16 HF safetensors (lossless master copy)
    gguf      merge + quantize for llama.cpp / Ollama / Jack (Q6_K is an EXPORT setting,
              not the precision used during training - training runs in bf16 compute)
"""

import os
import shutil
import sys

from . import common


def _missing_deps() -> list:
    missing = []
    for mod in ("torch", "unsloth"):
        try:
            __import__(mod)
        except Exception:
            missing.append(mod)
    return missing


def _resolve_adapter(adapter_dir: str) -> str:
    from ..storage import resolve_path
    return resolve_path(adapter_dir or "") or ""


def _export_adapter(adapter_dir: str, output_dir: str) -> str:
    dest = os.path.join(output_dir, "adapter")
    if os.path.isdir(dest):
        shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(adapter_dir, dest)
    return dest


def run(job_id: str, cfg: dict) -> int:
    method = (cfg.get("method") or "gguf").strip().lower()
    adapter_dir = _resolve_adapter(cfg.get("adapter_dir") or "")
    # FFT jobs produce a full merged model, not an adapter; the train worker saves it
    # under <job>/model and the client passes that path as full_model_dir.
    full_model_dir = _resolve_adapter(cfg.get("full_model_dir") or "")
    base_model = cfg.get("base_model") or ""
    output_dir = cfg.get("output_dir") or os.path.join(common.job_dir(job_id), "export")
    os.makedirs(output_dir, exist_ok=True)

    is_full = bool(full_model_dir)

    if method not in ("adapter", "merged", "gguf"):
        return common.fail(
            job_id,
            f"Export method '{method}' is not supported yet. Supported: adapter, merged, gguf. "
            "FP8/AWQ/GPTQ require a serving toolchain (vLLM/SGLang) that is not part of this worker.",
        )

    if method == "adapter":
        if is_full:
            return common.fail(
                job_id, "This job was full fine-tuned (FFT), so there is no LoRA adapter "
                        "to export. Choose 'Merged bf16' or 'Merged → GGUF' instead.")
        if not adapter_dir or not os.path.isdir(adapter_dir):
            return common.fail(job_id, "adapter export requires a valid adapter_dir")
        common.emit(job_id, "log", message="Packaging LoRA adapter")
        dest = _export_adapter(adapter_dir, output_dir)
        common.emit(job_id, "log", message=f"Adapter saved to {dest}")
        return 0

    # Merged (FFT): the train worker already saved a full bf16 model - just copy it.
    if method == "merged" and is_full:
        if not os.path.isdir(full_model_dir):
            return common.fail(job_id, "merged export requires a valid full_model_dir")
        dest = os.path.join(output_dir, "merged-bf16")
        if os.path.isdir(dest):
            shutil.rmtree(dest, ignore_errors=True)
        common.emit(job_id, "log", message="Copying full bf16 model (FFT)")
        shutil.copytree(full_model_dir, dest)
        common.emit(job_id, "log", message=f"Merged model saved to {dest}")
        return 0

    source_dir = full_model_dir if is_full else adapter_dir
    if not source_dir or not os.path.isdir(source_dir):
        return common.fail(job_id, f"{method} export requires a valid {'full_model_dir' if is_full else 'adapter_dir'}")
    if not is_full and not base_model:
        return common.fail(job_id, f"{method} export requires base_model for a LoRA adapter")

    try:
        from .. import runtime as training_runtime
        training_runtime.ensure_job_requirements(
            common.job_dir(job_id),
            on_event=lambda msg: common.emit(job_id, "log", message=msg))
    except Exception as exc:
        return common.fail(job_id, f"Export requirements install failed: {exc}")

    missing = _missing_deps()
    if missing:
        return common.fail(
            job_id,
            "Export runtime is missing: " + ", ".join(missing) + ". "
            "The training panel installs the runtime automatically; this worker was "
            "spawned on an interpreter without them (check COOLEMS_TRAINING_PYTHON).",
        )

    try:
        from unsloth import FastLanguageModel

        common.emit(job_id, "log", message=f"Loading {source_dir}")
        model, tokenizer = FastLanguageModel.from_pretrained(
            model_name=source_dir,
            max_seq_length=cfg.get("max_seq_length", 2048),
            load_in_4bit=False if is_full else bool(cfg.get("load_in_4bit", True)),
            dtype=None,
        )
        if method == "merged":
            common.emit(job_id, "log", message="Merging adapter (bf16)")
            merged_dir = os.path.join(output_dir, "merged-bf16")
            model.save_pretrained_merged(merged_dir, tokenizer, save_method="merged_16bit")
            common.emit(job_id, "log", message=f"Merged model saved to {merged_dir}")
            return 0

        quant = cfg.get("quant", "q6_k")
        common.emit(job_id, "log", message=f"Quantizing to GGUF ({quant})")
        model.save_pretrained_gguf(output_dir, tokenizer, quantization_method=quant)
        common.emit(job_id, "log", message=f"GGUF saved to {output_dir}")
        return 0
    except Exception as e:
        return common.fail(job_id, f"Export failed: {e}")


def main() -> int:
    job_dir_path = common.parse_job_dir_arg()
    job_id = common.job_id_from_dir(job_dir_path)
    cfg = common.read_config(job_id)

    common.mark_running(job_id, os.getpid())
    common.emit(job_id, "log", message="Export worker started")

    try:
        code = run(job_id, cfg)
    except Exception as exc:
        return common.fail(job_id, f"Export failed: {exc}")
    if code == 0:
        common.mark_done(job_id, cfg.get("output_dir") or os.path.join(job_dir_path, "export"))
    return code


if __name__ == "__main__":
    sys.exit(main())

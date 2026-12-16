"""SFT training worker (runs in a subprocess on the SERVER).

Heavy dependencies are imported lazily so this module can be imported (and its ``--help``
read) on a bare interpreter. When torch/unsloth/trl are absent the worker records a clear
actionable error in status.json and exits non-zero.

Config keys consumed (see utils/training/presets.py for defaults):
    base_model, method ("qlora"|"lora"|"fft"), load_in_4bit, r, lora_alpha, lora_dropout,
    target_modules, learning_rate, epochs, per_device_train_batch_size,
    gradient_accumulation_steps, max_seq_length, optim, lr_scheduler_type,
    warmup_steps, packing, seed, use_gradient_checkpointing, weight_decay, dataset_path,
    dataset_format, max_samples, output_dir (dataset_path: relative -> training root,
    absolute allowed; job_name is stored in config.json for the folder name).

method=fft loads the base in bf16 with ``full_finetuning=True`` (no LoRA adapter) and
saves a full merged model instead of an adapter; LoRA-specific keys (r, lora_alpha,
target_modules, ...) are ignored in that path.
"""

import os
import sys
import inspect

from . import common


def _missing_deps() -> list:
    missing = []
    for mod in ("torch", "datasets", "trl", "peft", "unsloth"):
        try:
            __import__(mod)
        except Exception:
            missing.append(mod)
    return missing


def _resolve_dataset(dataset_path: str) -> str:
    from ..storage import resolve_path
    return resolve_path(dataset_path or "") or ""


def _load_dataset(dataset_path: str, fmt: str, max_samples: int):
    from datasets import load_dataset
    ds = load_dataset("json", data_files=dataset_path, split="train")
    if max_samples:
        ds = ds.select(range(min(max_samples, len(ds))))
    # SFTTrainer expects a "messages" column for the chat format; alpaca/sharegpt need a
    # formatting function. We keep it simple and require the messages format here - the
    # prep step upstream is responsible for normalising.
    if fmt in ("alpaca", "sharegpt"):
        return _convert_to_messages(ds, fmt)
    return ds


def _convert_to_messages(ds, fmt: str):
    """Map alpaca (instruction/input/output) and sharegpt (conversations) to messages."""
    if fmt == "alpaca":
        def _map(ex):
            msgs = [{"role": "user", "content": ex.get("instruction", "")}]
            if ex.get("input"):
                msgs[-1]["content"] = (msgs[-1]["content"] + "\n" + ex["input"]).strip()
            msgs.append({"role": "assistant", "content": ex.get("output", "")})
            return {"messages": msgs}
        return ds.map(_map)
    # sharegpt: {"conversations": [{"from": "human"/"gpt", "value": ...}]}
    def _map(ex):
        msgs = []
        for turn in ex.get("conversations", []):
            role = "assistant" if turn.get("from") in ("gpt", "assistant") else "user"
            msgs.append({"role": role, "content": turn.get("value", "")})
        return {"messages": msgs}
    return ds.map(_map)


def _build_trainer(model, tokenizer, ds, cfg):
    from trl import SFTTrainer, SFTConfig
    save_steps = int(cfg.get("save_steps") or 0)
    train_args = SFTConfig(
        output_dir=cfg.get("output_dir"),
        **{("max_length" if "max_length" in inspect.signature(SFTConfig).parameters else "max_seq_length"): cfg.get("max_seq_length", 2048)},
        per_device_train_batch_size=cfg.get("per_device_train_batch_size", 1),
        gradient_accumulation_steps=cfg.get("gradient_accumulation_steps", 4),
        warmup_steps=cfg.get("warmup_steps", 5),
        num_train_epochs=cfg.get("epochs", 1),
        learning_rate=cfg.get("learning_rate", 2e-4),
        lr_scheduler_type=cfg.get("lr_scheduler_type", "linear"),
        weight_decay=cfg.get("weight_decay", 0.01),
        optim=cfg.get("optim", "adamw_8bit"),
        logging_steps=1,
        seed=cfg.get("seed", 3407),
        report_to="none",
        packing=cfg.get("packing", True),
        bf16=True,
        fp16=False,
        save_strategy="steps" if save_steps else "no",
        save_steps=save_steps or None,
        save_total_limit=int(cfg.get("keep_last") or 2),
    )
    return SFTTrainer(
        model=model,
        **{("processing_class" if "processing_class" in inspect.signature(SFTTrainer).parameters else "tokenizer"): tokenizer},
        train_dataset=ds,
        args=train_args,
    )


def run(job_id: str, cfg: dict) -> int:
    missing = _missing_deps()
    if missing:
        return common.fail(
            job_id,
            "Training runtime is missing: " + ", ".join(missing) + ". "
            "The training panel installs the runtime automatically; this worker was "
            "spawned on an interpreter without them (check COOLEMS_TRAINING_PYTHON).",
        )

    dataset_path = _resolve_dataset(cfg.get("dataset_path", ""))
    if not dataset_path or not os.path.exists(dataset_path):
        return common.fail(job_id, f"Dataset not found: {dataset_path or '<none specified>'}")

    common.emit(job_id, "log", message=f"Loading base model {cfg.get('base_model')}")
    method = (cfg.get("method") or "qlora").lower()
    is_fft = method == "fft"
    try:
        from unsloth import FastLanguageModel

        if is_fft:
            # Full fine-tuning: no LoRA adapter, no 4-bit base. The whole model is
            # trained, so the base must be a bf16 checkpoint and the LR must be ~1e-5.
            model, tokenizer = FastLanguageModel.from_pretrained(
                model_name=cfg.get("base_model"),
                max_seq_length=cfg.get("max_seq_length", 2048),
                load_in_4bit=False,
                dtype=None,
                full_finetuning=True,
            )
        else:
            model, tokenizer = FastLanguageModel.from_pretrained(
                model_name=cfg.get("base_model"),
                max_seq_length=cfg.get("max_seq_length", 2048),
                load_in_4bit=bool(cfg.get("load_in_4bit", True)),
                dtype=None,
            )
            model = FastLanguageModel.get_peft_model(
                model,
                r=cfg.get("r", 16),
                lora_alpha=cfg.get("lora_alpha", 16),
                lora_dropout=cfg.get("lora_dropout", 0.0),
                target_modules=list(cfg.get("target_modules") or [
                    "q_proj", "k_proj", "v_proj", "o_proj",
                    "gate_proj", "up_proj", "down_proj"]),
                use_gradient_checkpointing=cfg.get("use_gradient_checkpointing", "unsloth"),
                random_state=cfg.get("seed", 3407),
            )
    except Exception as e:
        return common.fail(job_id, f"Model load failed: {e}")

    common.emit(job_id, "log", message="Loading dataset")
    ds = _load_dataset(dataset_path, cfg.get("dataset_format", "messages"),
                       cfg.get("max_samples"))
    common.emit(job_id, "log", message=f"Dataset rows: {len(ds)}")

    trainer = _build_trainer(model, tokenizer, ds, {**cfg, "output_dir": os.path.join(common.job_dir(job_id), "checkpoints")})

    from transformers import TrainerCallback

    class Progress(TrainerCallback):
        def _emit(self, state, logs, started=False):
            step = int(getattr(state, "global_step", 0) or 0)
            total = int(getattr(state, "max_steps", 0) or 0)
            percent = round(100.0 * step / total, 1) if total > 0 else None
            logs = logs or {}
            parts = [f"Step {step}/{total}" if total else f"Step {step}"]
            if percent is not None:
                parts[0] += f" ({percent}%)"
            fields = {"step": step, "total_steps": total or None, "percent": percent}
            if logs.get("loss") is not None:
                fields["loss"] = logs["loss"]
                parts.append(f"loss {float(logs['loss']):.4g}")
            if logs.get("learning_rate") is not None:
                fields["learning_rate"] = logs["learning_rate"]
                parts.append(f"lr {float(logs['learning_rate']):.2g}")
            for key in ("grad_norm", "epoch"):
                if logs.get(key) is not None:
                    fields[key] = logs[key]
            message = " · ".join(parts) + (" - training started" if started else "")
            common.emit(job_id, "progress", message=message, **fields)

        def on_train_begin(self, args, state, control, **kwargs):
            self._emit(state, None, started=True)

        def on_log(self, args, state, control, logs=None, **kwargs):
            self._emit(state, logs)

    trainer.add_callback(Progress())

    resume_from = cfg.get("resume_from")
    if resume_from in (True, "true", "auto", "latest"):
        resume_from = True  # HF Trainer auto-detects the latest checkpoint in output_dir
    elif resume_from:
        from ..storage import resolve_path
        resume_from = resolve_path(str(resume_from))
    trainer.train(resume_from_checkpoint=resume_from or None)

    default_output = os.path.join(common.job_dir(job_id), "model" if is_fft else "adapter")
    output_dir = cfg.get("output_dir") or default_output
    os.makedirs(output_dir, exist_ok=True)
    if is_fft:
        # No LoRA to merge - save the trained weights directly as a full bf16 model.
        model.save_pretrained_merged(output_dir, tokenizer, save_method="merged_16bit")
        common.emit(job_id, "log", message=f"Full model saved to {output_dir}")
    else:
        model.save_pretrained(output_dir)
        tokenizer.save_pretrained(output_dir)
        common.emit(job_id, "log", message=f"Adapter saved to {output_dir}")
    return 0


def main() -> int:
    job_dir_path = common.parse_job_dir_arg()
    job_id = common.job_id_from_dir(job_dir_path)
    cfg = common.read_config(job_id)

    common.mark_running(job_id, os.getpid())
    common.emit(job_id, "log", message="Training worker started")

    try:
        from .. import runtime as training_runtime
        training_runtime.ensure_job_requirements(
            job_dir_path, on_event=lambda msg: common.emit(job_id, "log", message=msg))
    except Exception as exc:
        return common.fail(job_id, f"Training requirements install failed: {exc}")

    try:
        code = run(job_id, cfg)
    except Exception as exc:
        return common.fail(job_id, f"Training failed: {exc}")
    if code == 0:
        method = (cfg.get("method") or "qlora").lower()
        default_output = os.path.join(job_dir_path, "model" if method == "fft" else "adapter")
        common.mark_done(job_id, cfg.get("output_dir") or default_output)
    return code


if __name__ == "__main__":
    sys.exit(main())

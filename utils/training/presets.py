"""Named training presets.

A preset is a plain dict of hyper-parameters the UI/agent can select by key and then
override field-by-field. Values follow Unsloth's own guidance (LR 2e-4 for QLoRA,
r/alpha 16, adamw_8bit, bf16 on Blackwell, packing on for short samples).

Keys used by workers/train_worker.py:
    base_model, method ("qlora"|"lora"|"fft"), load_in_4bit, r, lora_alpha, lora_dropout,
    target_modules, learning_rate, epochs, per_device_train_batch_size,
    gradient_accumulation_steps, max_seq_length, optim, lr_scheduler_type,
    warmup_steps, packing, seed, use_gradient_checkpointing, weight_decay.

method=fft presets point at a 16-bit base (not a -bnb-4bit repo), force load_in_4bit=False
and use LR ~1e-5 with a cosine schedule (full fine-tuning needs a much gentler step).
"""

import copy

_TARGET_MODULES = ["q_proj", "k_proj", "v_proj", "o_proj",
                   "gate_proj", "up_proj", "down_proj"]

_COMMON = {
    "r": 16,
    "lora_alpha": 16,
    "lora_dropout": 0.0,
    "target_modules": _TARGET_MODULES,
    "learning_rate": 2e-4,
    "epochs": 2,
    "optim": "adamw_8bit",
    "lr_scheduler_type": "linear",
    "warmup_steps": 10,
    "packing": True,
    "seed": 3407,
    "use_gradient_checkpointing": "unsloth",
    "weight_decay": 0.01,
}

PRESETS = {
    "quick-9b": {
        **_COMMON,
        "name": "Quick 9B",
        "base_model": "unsloth/Qwen3.5-9B-unsloth-bnb-4bit",
        "method": "qlora",
        "load_in_4bit": True,
        "per_device_train_batch_size": 2,
        "gradient_accumulation_steps": 4,
        "max_seq_length": 2048,
        "epochs": 1,
        "vram_gb": 13,
    },
    "quality-9b": {
        **_COMMON,
        "name": "Quality 9B",
        "base_model": "unsloth/Qwen3.5-9B-unsloth-bnb-4bit",
        "method": "qlora",
        "load_in_4bit": True,
        "per_device_train_batch_size": 1,
        "gradient_accumulation_steps": 8,
        "max_seq_length": 2048,
        "epochs": 2,
        "vram_gb": 13,
    },
    "fast-4b": {
        **_COMMON,
        "name": "Fast 4B",
        "base_model": "unsloth/Qwen3.5-4B-unsloth-bnb-4bit",
        "method": "qlora",
        "load_in_4bit": True,
        "per_device_train_batch_size": 2,
        "gradient_accumulation_steps": 4,
        "max_seq_length": 1536,
        "epochs": 1,
        "vram_gb": 9,
    },
    "big-27b": {
        **_COMMON,
        "name": "Big 27B",
        "base_model": "unsloth/Qwen3.5-27B-unsloth-bnb-4bit",
        "method": "qlora",
        "load_in_4bit": True,
        "per_device_train_batch_size": 1,
        "gradient_accumulation_steps": 4,
        "max_seq_length": 1536,
        "epochs": 1,
        "r": 16,
        "lora_alpha": 16,
        "vram_gb": 24,
    },
    "fft-2b": {
        **_COMMON,
        "name": "FFT 2B",
        "base_model": "unsloth/Qwen3.5-2B",
        "method": "fft",
        "load_in_4bit": False,
        "learning_rate": 1e-5,
        "lr_scheduler_type": "cosine",
        "per_device_train_batch_size": 1,
        "gradient_accumulation_steps": 8,
        "max_seq_length": 1024,
        "epochs": 1,
        "vram_gb": 24,
    },
    "fft-9b-h200": {
        **_COMMON,
        "name": "FFT 9B (H200)",
        "base_model": "unsloth/Qwen3.5-9B",
        "method": "fft",
        "load_in_4bit": False,
        "learning_rate": 1e-5,
        "lr_scheduler_type": "cosine",
        "per_device_train_batch_size": 1,
        "gradient_accumulation_steps": 8,
        "max_seq_length": 1024,
        "epochs": 1,
        "vram_gb": 98,
    },
}


def get_preset(key: str) -> dict:
    preset = PRESETS.get(key)
    if preset is None:
        raise KeyError(f"Unknown preset '{key}'. Available: {', '.join(PRESETS)}")
    # Deep copy: `target_modules` is shared by reference across presets, so a shallow
    # `dict(preset)` would let a caller mutate every preset's list at once.
    return copy.deepcopy(preset)


def list_presets() -> list:
    return [{"key": key, **copy.deepcopy(preset)} for key, preset in PRESETS.items()]

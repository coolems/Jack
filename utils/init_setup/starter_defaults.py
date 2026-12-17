"""Provider starter defaults copied from the current provider .bat launchers.

Source files (repo root, read when this file was written):
    providers/llama/ZZZ_LLAMA_QWEN4_Q8_K_XL.bat       -> LLAMA_ARGS
    providers/strata/ZZZ_STRATA_GGUF.bat              -> STRATA_ARGS
    providers/basalt/ZZZ_BASALT_CLI_QWEN4_MXFP8.bat   -> BASALT_RUN

provider_configs.default_config() and steps._provider_placeholder() copy these into a new
provider.json, so a freshly created provider config starts with the flags that are tested
today. The model path, host and port are left out here: the command builder adds them from
the provider's own server / model block.

Pure data, stdlib only.
"""

# llama-server serving flags (model, --host, --port, --alias are added by the command builder)
LLAMA_ARGS = [
    "--jinja",
    "-c", "262144",
    "-ctk", "q8_0", "-ctv", "q8_0",
    "-fa", "on",
    "-ngl", "99", "-ncmoe", "22",
    "-t", "22", "-tb", "44",
    "-lm", "mmap", "-lzm", "on",
    "-ot", "per_layer_token_embd=CPU",
    "--spec-type", "draft-mtp", "--spec-draft-n-max", "3",
    "--temp", "1.0", "--top-k", "20", "--top-p", "0.95", "--min-p", "0.0",
    "--presence-penalty", "0.3", "--repeat-penalty", "1.2",
    "--dry-multiplier", "0.9", "--dry-base", "1.9", "--dry-allowed-length", "4",
    "-np", "1",
]

# strata launch flags (--model-path, --listen, --port, --yes are added by the command builder)
STRATA_ARGS = ["--parallel", "4"]

# Basalt run config values (written into <provider>/cli/coolems-<name>.json by the launcher)
BASALT_RUN = {
    "gpu": "0",
    "kv": "int8",
    "max-context": 524288,
    "vision": "dynamic",
    "fit-max-tokens": True,
    "max-running": 1,
    "temperature": 1,
    "reasoning-effort": "low",
    "presence-penalty": 1.5,
    "penalty-last-n": 600,
    "answer-room": 0,
    "vram-reserve-mib": 4096,
    "ram-reserve-mib": 4096,
    "spec": 8,
    "stall-seconds": 180,
    "ple-io": "ram",
}

LAUNCH_ARGS = {"llama": LLAMA_ARGS, "strata": STRATA_ARGS, "basalt": []}
MODEL_CTX = {"basalt": 524288}


def launch_args(ptype: str) -> list:
    """Default launch.args for a provider type ('' / unknown -> [])."""
    return list(LAUNCH_ARGS.get(str(ptype or "").strip().lower(), []))


def model_ctx(ptype: str):
    """Default model.ctx for a provider type (None when the type has no ctx field)."""
    return MODEL_CTX.get(str(ptype or "").strip().lower())


def basalt_run() -> dict:
    """Default Basalt run-config knobs (a copy - callers may modify it)."""
    return dict(BASALT_RUN)

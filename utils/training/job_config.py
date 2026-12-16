"""Job config path normalization + default job name (shared by the training manager).

``normalize_config`` resolves every path-like field of a job config BEFORE the job folder
exists:

  * dataset_path / testset_path / video_path - files that must exist on disk;
  * adapter_dir / full_model_dir / reference_dir / negative_dir - folders that must exist;
  * resume_from - a path (or the "auto"/"latest" markers, left untouched);
  * output_file / output_dir - resolved, need not exist yet.

A relative path resolves inside TRAINING_ROOT (component-safe); an absolute path is
accepted as-is (external drive / shared data or output folder).

``default_job_name`` builds the folder name prefix <kind>-<source short> used when the
user did not type a job name.
"""

from typing import Any, Dict

from . import storage

_INPUT_FILE_KEYS = ("dataset_path", "testset_path")
_INPUT_DIR_KEYS = ("adapter_dir", "full_model_dir", "reference_dir", "negative_dir")
_NAME_SOURCE_KEYS = ("reference_dir", "video_path", "vision_job", "adapter_dir",
                     "full_model_dir", "output_dir")


def normalize_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve + validate job paths; raises ValueError on a missing/invalid path."""
    cfg = dict(config or {})
    for key in _INPUT_FILE_KEYS:
        if cfg.get(key):
            resolved = storage.resolve_input_path(cfg[key], "file")
            if not resolved:
                raise ValueError(f"Dataset not found: {cfg[key]}")
            cfg[key] = resolved
    if cfg.get("video_path"):
        resolved = storage.resolve_input_path(cfg["video_path"], "file")
        if not resolved:
            raise ValueError(f"Video not found: {cfg['video_path']}")
        cfg["video_path"] = resolved
    for key in _INPUT_DIR_KEYS:
        if cfg.get(key):
            resolved = storage.resolve_input_path(cfg[key], "dir")
            if not resolved:
                raise ValueError(f"Folder not found: {cfg[key]}")
            cfg[key] = resolved
    resume = cfg.get("resume_from")
    if resume and resume not in (True, "true", "auto", "latest"):
        cfg["resume_from"] = storage.resolve_path(str(resume))
    for key in ("output_file", "output_dir"):
        if cfg.get(key):
            resolved = storage.resolve_output_path(cfg[key])
            if not resolved:
                raise ValueError(f"Invalid output path: {cfg[key]}")
            cfg[key] = resolved
    return cfg


def default_job_name(kind: str, config: Dict[str, Any]) -> str:
    """<kind>-<model short>: train-qwen3.5-9b, export-adapter, generate-teacher ..."""
    source = config.get("base_model") or config.get("teacher_model") or ""
    if not source:
        for key in _NAME_SOURCE_KEYS:
            if config.get(key):
                source = config[key]
                break
    short = str(source or "").replace("\\", "/").rstrip("/").split("/")[-1]
    return f"{kind}-{short or 'job'}"

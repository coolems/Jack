"""Training artefact paths, runtime interpreter and resource limits.

Root layout (<repo>/.temp/ai_training unless COOLEMS_TRAINING_ROOT overrides it):

    jobs/<YYYYMMDD>_<job_name>_<8hex>/   one folder per job (config, status, results, outputs)
    datasets/                            shared .jsonl datasets
    uploads/                             uploaded files (basename only, atomic)
    venv/                                ONE shared training venv for every job
    cache/                               HF/torch/xdg/triton/pip caches
    .setup_progress.json                 live venv/pip stage state

Everything lives under the gitignored .temp folder, so training data never mixes with code.
Path rules for job configs: a relative path resolves against TRAINING_ROOT, an absolute
path is used as-is (external drive / shared data or output folder) - see storage.resolve_path.
"""

import os

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_TRAINING_ROOT = os.path.abspath(
    os.environ.get("COOLEMS_TRAINING_ROOT") or os.path.join(_REPO_ROOT, ".temp", "ai_training")
)

TRAINING_ROOT: str = _TRAINING_ROOT
TRAINING_JOBS_DIR: str = os.path.join(_TRAINING_ROOT, "jobs")
TRAINING_UPLOADS_DIR: str = os.path.join(_TRAINING_ROOT, "uploads")
TRAINING_DATASETS_DIR: str = os.path.join(_TRAINING_ROOT, "datasets")
TRAINING_VENV_DIR: str = os.path.join(_TRAINING_ROOT, "venv")
TRAINING_CACHE_DIR: str = os.path.join(_TRAINING_ROOT, "cache")

#: Cache subfolder name -> environment variable exported to every worker subprocess.
TRAINING_CACHE_ENV = {
    "huggingface": "HF_HOME",
    "torch": "TORCH_HOME",
    "xdg": "XDG_CACHE_HOME",
    "triton": "TRITON_CACHE_DIR",
    "pip": "PIP_CACHE_DIR",
}

# --- Training runtime --------------------------------------------------------
# Python interpreter that HAS torch/unsloth/trl installed. Resolution order
# (see runtime.py): COOLEMS_TRAINING_PYTHON override > the shared venv at
# <TRAINING_ROOT>/venv > the SERVER interpreter (workers then report honestly what is
# missing, and the panel offers/starts the one-time runtime build).
# get_training_python() is re-read at every spawn, so a venv built while the server runs
# is picked up without a restart.
from .runtime import resolve_training_python  # local import - runtime.py imports config lazily


def get_training_python() -> str:
    """Live interpreter for training workers (see the resolution order above)."""
    return resolve_training_python()


# Value at import time (tests/legacy consumers); spawns use get_training_python().
TRAINING_PYTHON: str = get_training_python()

# --- Limits -------------------------------------------------------------------
TRAINING_MAX_UPLOAD_BYTES: int = 1024**4           # 1 TiB cap; practically unlimited, model files are huge
TRAINING_EVENTS_TAIL_DEFAULT: int = 200            # default number of event lines returned
TRAINING_WORKER_LOG_TAIL_BYTES: int = 65536        # tail of logs/worker.log returned to the log view
TRAINING_MAX_CONCURRENT_JOBS: int = 1              # one GPU, one job at a time (others queue)

# --- Defaults for jobs that omit a field -------------------------------------
TRAINING_DEFAULT_MAX_SEQ_LENGTH: int = 2048


def ensure_dirs() -> None:
    """Create the training root and its purpose folders (idempotent)."""
    dirs = [TRAINING_ROOT, TRAINING_JOBS_DIR, TRAINING_UPLOADS_DIR, TRAINING_DATASETS_DIR,
            TRAINING_CACHE_DIR]
    dirs += [os.path.join(TRAINING_CACHE_DIR, sub) for sub in TRAINING_CACHE_ENV]
    for _d in dirs:
        os.makedirs(_d, exist_ok=True)

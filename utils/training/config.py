"""Training artefact paths, runtime interpreter and resource limits."""

import os

# --- Root layout --------------------------------------------------------------
# The training package lives at <repo>/utils/training. Every artefact (uploads, jobs,
# adapters, exports) stays under THIS folder so the whole subsystem is one movable unit.
_TRAINING_ROOT = os.path.abspath(os.environ.get("COOLEMS_TRAINING_ROOT") or os.path.dirname(__file__))

TRAINING_ROOT: str = _TRAINING_ROOT
TRAINING_JOBS_DIR: str = os.path.join(_TRAINING_ROOT, "jobs")
TRAINING_UPLOADS_DIR: str = os.path.join(_TRAINING_ROOT, "uploads")

# --- Training runtime --------------------------------------------------------
# Python interpreter that HAS torch/unsloth/trl installed. Resolution order
# (see runtime.py): COOLEMS_TRAINING_PYTHON override > the auto-built venv at
# tools/train_tool/venv > the SERVER interpreter (workers then report honestly
# what is missing, and the panel offers/starts the one-time runtime build).
# get_training_python() is re-read at every spawn, so a runtime built while the
# server runs is picked up without a restart.
from .runtime import resolve_training_python  # local import - runtime.py imports no config


def get_training_python() -> str:
    """Live interpreter for training workers (see the resolution order above)."""
    return resolve_training_python()


# Value at import time (tests/legacy consumers); spawns use get_training_python().
TRAINING_PYTHON: str = get_training_python()

# --- Limits -------------------------------------------------------------------
TRAINING_MAX_UPLOAD_BYTES: int = 1024**4           # 1 TiB cap; practically unlimited, model files are huge
TRAINING_EVENTS_TAIL_DEFAULT: int = 200            # default number of event lines returned
TRAINING_MAX_CONCURRENT_JOBS: int = 1              # one GPU, one job at a time (others queue)

# --- Defaults for jobs that omit a field -------------------------------------
TRAINING_DEFAULT_MAX_SEQ_LENGTH: int = 2048


def ensure_dirs() -> None:
    """Create the training root, jobs and uploads directories (idempotent)."""
    for _d in (TRAINING_ROOT, TRAINING_JOBS_DIR, TRAINING_UPLOADS_DIR):
        os.makedirs(_d, exist_ok=True)

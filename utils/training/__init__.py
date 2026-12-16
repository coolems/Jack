"""Server-side training workers and storage, reached over authenticated WebSocket."""

from .config import (
    TRAINING_CACHE_DIR,
    TRAINING_DATASETS_DIR,
    TRAINING_JOBS_DIR,
    TRAINING_PYTHON,
    TRAINING_ROOT,
    TRAINING_UPLOADS_DIR,
    TRAINING_VENV_DIR,
)

__all__ = [
    "TRAINING_ROOT",
    "TRAINING_JOBS_DIR",
    "TRAINING_UPLOADS_DIR",
    "TRAINING_DATASETS_DIR",
    "TRAINING_VENV_DIR",
    "TRAINING_CACHE_DIR",
    "TRAINING_PYTHON",
]

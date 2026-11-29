"""Server-side training workers and storage, reached over authenticated WebSocket."""

from .config import TRAINING_ROOT, TRAINING_JOBS_DIR, TRAINING_UPLOADS_DIR, TRAINING_PYTHON

__all__ = [
    "TRAINING_ROOT",
    "TRAINING_JOBS_DIR",
    "TRAINING_UPLOADS_DIR",
    "TRAINING_PYTHON",
]

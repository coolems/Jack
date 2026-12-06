"""Clear all Python bytecode cache (.pyc files and __pycache__ directories).
This ensures we rebuild everything from source on server startup.
"""
import shutil
from pathlib import Path

import logging
logger = logging.getLogger(__name__)

# Directories to skip when scanning (virtual envs, VCS, third-party packages)
SKIP_DIRS = {"venv", ".venv", "env", "node_modules", ".git", "site-packages"}

def _should_skip(path: Path) -> bool:
    """Return True if any part of the path is a skipped directory."""
    return any(part in SKIP_DIRS for part in path.parts)

def clear_pycache():
    """Remove all .pyc files and __pycache__ directories.

    Files inside __pycache__ directories are removed together with the
    directory itself (shutil.rmtree), so they are excluded from the
    standalone .pyc/.pyo deletion lists to avoid 'file not found' errors.
    """
    base_dir = Path(__file__).parent.parent

    # Find all __pycache__ directories (skipping venv/third-party folders)
    pycache_dirs = [p for p in base_dir.rglob("__pycache__")
                    if p.is_dir() and not _should_skip(p)]

    # Find standalone .pyc/.pyo files NOT inside __pycache__ (those are
    # already deleted with their __pycache__ directory)
    pyc_files = [f for f in base_dir.rglob("*.pyc")
                 if f.is_file() and "__pycache__" not in f.parts
                 and not _should_skip(f)]
    pyo_files = [f for f in base_dir.rglob("*.pyo")
                 if f.is_file() and "__pycache__" not in f.parts
                 and not _should_skip(f)]

    # Remove __pycache__ directories (also removes .pyc/.pyo inside them)
    for pycache_dir in pycache_dirs:
        try:
            shutil.rmtree(pycache_dir)
        except FileNotFoundError:
            pass  # already gone - not an error
        except Exception:
            logger.debug("Cleanup/delete non-critical error at CLIENT/utils/clear_pycache.py")

    # Remove remaining standalone .pyc files
    for pyc_file in pyc_files:
        try:
            pyc_file.unlink()
        except FileNotFoundError:
            pass  # already gone - not an error
        except Exception:
            logger.debug("Cleanup/delete non-critical error at CLIENT/utils/clear_pycache.py")

    # Remove remaining standalone .pyo files
    for pyo_file in pyo_files:
        try:
            pyo_file.unlink()
        except FileNotFoundError:
            pass  # already gone - not an error
        except Exception:
            logger.debug("Cleanup/delete non-critical error at CLIENT/utils/clear_pycache.py")

if __name__ == "__main__":
    clear_pycache()
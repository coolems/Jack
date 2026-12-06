"""Path resolution utilities for llama.cpp server model discovery.

Handles finding the server root directory, resolving model paths through
allowed folders (from profiles.json), and falling back to default locations.

Uses STRICT real-name matching — no fuzzy token guessing or substring hacks.
"""

import os
import glob
import re as _re
import logging
from typing import Optional

logger = logging.getLogger("COOLEMS.Provider.Llama.Server")


# Runtime bundles live in <root>/providers/<name>/ (2026-11 providers/ layout):
#   providers/llama/  llama.cpp binaries (flat) + models/  - the local llama backend
PROVIDERS_DIRNAME = "providers"
LLAMA_PROVIDER_DIRNAME = "llama"


def _resolve_server_root() -> str:
    """Resolve the SERVER repo root - the folder holding providers/llama AND code.py.

    Walks up from this file until it finds both markers. code.py is the second marker on
    purpose: this module lives in app/providers/llama/, so an app/ directory also contains
    a providers/llama path and matching on the bundle alone would stop one level too early.
    Works whether running from ROOT or CLIENT subfolder.
    Falls back to 4x dirname as last resort.
    """
    my_dir = os.path.dirname(os.path.abspath(__file__))
    current = my_dir
    while True:
        candidate = os.path.join(current, PROVIDERS_DIRNAME, LLAMA_PROVIDER_DIRNAME)
        if os.path.isdir(candidate) and os.path.isfile(os.path.join(current, "code.py")):
            return current  # Found it - this is the server root
        parent = os.path.dirname(current)
        if parent == current:  # Hit filesystem root
            break
        current = parent
    # Fallback to original behavior (4x dirname from server.py)
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(my_dir))))


def _get_llama_home() -> str:
    """Absolute path of providers/llama - llama.cpp runtime home (code/ + models/)."""
    return os.path.join(_resolve_server_root(), PROVIDERS_DIRNAME, LLAMA_PROVIDER_DIRNAME)


def _get_code_dir() -> str:
    """providers/llama/code - where every downloaded llama.cpp binary/DLL lives (flat).

    Legacy installs extracted the zip directly into providers/llama/; when code/ does not
    exist but llama-server.exe sits in the provider root, that flat layout is still used.
    """
    home = _get_llama_home()
    code = os.path.join(home, "code")
    if os.path.isdir(code):
        return code
    if os.path.isfile(os.path.join(home, "llama-server.exe")):
        return home                      # legacy flat layout
    return code                          # default for fresh installs


def _get_server_exe() -> str:
    """Full path of llama-server.exe inside the code folder."""
    return os.path.join(_get_code_dir(), "llama-server.exe")


def _get_default_models_dir() -> str:
    """Get the default models directory (providers/llama/models)."""
    return os.path.join(_get_llama_home(), "models")


# ---------------------------------------------------------------------------
# Normalisation helpers — canonical form used for ALL comparisons
# ---------------------------------------------------------------------------

def _strip_gguf(name: str) -> str:
    """Remove trailing .gguf (case-insensitive)."""
    if name.lower().endswith(".gguf"):
        return name[: -len(".gguf")]
    return name


def _canonical(name: str) -> str:
    """Return a canonical model identifier.

    Lowercased, no extension, underscores normalised to dashes,
    multiple consecutive dashes collapsed to one.
    """
    n = _strip_gguf(name).lower()
    n = n.replace("_", "-")
    # Collapse runs of dashes (e.g. "model--name" → "model-name")
    while "--" in n:
        n = n.replace("--", "-")
    return n.strip("-")


# ---------------------------------------------------------------------------

def _collect_all_gguf(allowed_folders, default_dir):
    """Return list of full paths to .gguf files across all scan dirs + default dir.

     Scans each root BOTH flat and one subfolder deep, because the init
    script downloads a model into ``providers/llama/models/<model-name>/``. mmproj
    (vision projector) files are excluded. Order is deterministic: roots in insertion
    order, filenames sorted.
    """
    from .model_utils import _is_mmproj_file

    roots = list(allowed_folders or [])
    if default_dir and default_dir not in roots:
        roots.append(default_dir)

    seen = set()
    result = []
    for folder in roots:
        if not os.path.isdir(folder):
            continue
        for pattern in ("*.gguf", os.path.join("*", "*.gguf")):
            for fpath in sorted(glob.glob(os.path.join(folder, pattern))):
                if _is_mmproj_file(os.path.basename(fpath)):
                    continue
                real = os.path.realpath(fpath)
                if real not in seen:
                    seen.add(real)
                    result.append(fpath)
    return result


def _get_model_scan_dirs():
    """Directories scanned for local .gguf models, in priority order.

    Profiles authorize by filename, so the scanner owns the search path:
      1. providers/llama/models (one subfolder level is scanned)
      2. config.LLAMA_MODEL_DIRS (optional absolute paths, per machine)
      3. the folder of the model in config/.last_model_loaded.json, so a model kept
         outside the repo still boots and is listed
    """
    dirs: list[str] = []

    def add(path) -> None:
        try:
            if path and os.path.isdir(path):
                ap = os.path.abspath(path)
                if ap not in dirs:
                    dirs.append(ap)
        except OSError:
            pass

    add(_get_default_models_dir())

    try:
        from config import LLAMA_MODEL_DIRS
        for d in (LLAMA_MODEL_DIRS or []):
            if isinstance(d, str):
                add(d)
    except Exception as e:  # pragma: no cover - config import issues are logged elsewhere
        logger.debug("Could not read LLAMA_MODEL_DIRS: %s", e)

    try:
        from .model_persistence import read_last_model
        _name, path = read_last_model()
        if path:
            add(os.path.dirname(path))
    except Exception as e:  # pragma: no cover - persistence is best-effort
        logger.debug("Could not read persisted model path: %s", e)

    return dirs


# Backward-compatible alias (older call sites / tooling).
_get_allowed_folders = _get_model_scan_dirs


# ---------------------------------------------------------------------------
# Main resolution function — STRICT real-name matching, NO guessing
# ---------------------------------------------------------------------------

def _resolve_model_path(model_filename: str) -> Optional[str]:
    """Resolve a model filename to its full path.

    Matching strategy (strict, no fuzzy guessing):

    1. Already an existing absolute path → return it immediately
    2. Exact case-insensitive basename match across ALL scanned folders
    3. Canonical-name match (case + extension + underscore/dash normalised)
    4. Fallback: first available model **only** when no quant suffix was requested

    When a specific quantisation is part of the request (Q2, Q3, Q4, Q5, Q6 …)
    we NEVER fall back to a different quant — we return None instead.

    Args:
        model_filename: Model name / filename to resolve.

    Returns:
        Full path to the .gguf file, or None if not found.
    """
    # ---- 1. Absolute path that exists? ----
    if os.path.isabs(model_filename) and os.path.exists(model_filename):
        logger.info("Model resolved (absolute path): %s", model_filename)
        return model_filename

    # Normalise the request
    raw_basename = os.path.basename(model_filename)  # keeps .gguf or not
    canon_requested = _canonical(raw_basename)

    # Detect whether a quantisation suffix is present in the request
    has_quant = bool(_re.search(r"q\d+", canon_requested, _re.IGNORECASE))

    # ---- Gather all candidate files ----
    allowed_folders = _get_model_scan_dirs()
    default_dir = _get_default_models_dir()
    candidates = _collect_all_gguf(allowed_folders, default_dir)

    if not candidates:
        logger.error("No .gguf model files found in any folder")
        return None

    # ---- 2. Exact case-insensitive basename match ----
    for fpath in candidates:
        if os.path.basename(fpath).lower() == raw_basename.lower():
            logger.info("Model resolved (exact filename): %s", fpath)
            return fpath

    # Also try with .gguf appended / stripped variants of the request
    req_with_ext = raw_basename + ".gguf" if not raw_basename.lower().endswith(".gguf") else raw_basename
    for fpath in candidates:
        if os.path.basename(fpath).lower() == req_with_ext.lower():
            logger.info("Model resolved (exact filename with extension): %s", fpath)
            return fpath

    # ---- 3. Canonical name match (case + _/dash normalised) ----
    for fpath in candidates:
        canon_file = _canonical(os.path.basename(fpath))
        if canon_file == canon_requested:
            logger.info("Model resolved (canonical name): %s", fpath)
            return fpath

    # ---- 4. Fallback — only when user did NOT request a specific quant ----
    if has_quant:
        # User asked for a specific quantisation level and we couldn't find it.
        # Return None so the caller knows the model is genuinely unavailable.
        logger.error(
            "Model '%s' (quant requested) not found in any scanned folder",
            model_filename,
        )
        return None

    # No specific quant — pick first available file as fallback
    result = candidates[0]
    logger.info(
        "No exact match for '%s'; using first available model: %s",
        model_filename,
        os.path.basename(result),
    )
    return result


# ---------------------------------------------------------------------------
# Legacy alias kept for backward compat
# ---------------------------------------------------------------------------

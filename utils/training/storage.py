"""Safe path resolution for uploads and downloads under the training root.

The training HTTP API is reachable over the network (LAN), so every path taken from a
query string or multipart filename is treated as untrusted. Two invariants hold:

  * an upload lands under TRAINING_UPLOADS_DIR with the basename only (no folders, no
    drive letters, no reserved device names);
  * a download/list resolves to a real file/dir that is a strict child of TRAINING_ROOT
    (no ``..`` escapes, no absolute paths, no symlink escapes).
"""

import os
import ntpath
from typing import Optional

from .config import TRAINING_ROOT, TRAINING_UPLOADS_DIR

_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _is_reserved_name(name: str) -> bool:
    stem = name.split(".", 1)[0].strip().upper()
    return stem in _WINDOWS_RESERVED


def resolve_upload_path(filename: str) -> Optional[str]:
    """Map an attacker-controlled upload name to a safe destination path (or None)."""
    if not isinstance(filename, str) or not filename or ntpath.splitdrive(filename)[0]:
        return None
    base = os.path.basename((filename or "").replace("\\", "/"))
    base = base.strip()
    if not base or base in (".", ".."):
        return None
    if not _safe_component(base):
        return None
    dest = os.path.join(TRAINING_UPLOADS_DIR, base)
    return dest if _is_within(TRAINING_UPLOADS_DIR, dest) and _is_within(TRAINING_ROOT, dest) else None


def _safe_component(name: str) -> bool:
    return bool(name and name not in (".", "..") and not name.endswith((".", " "))
                and not _is_reserved_name(name)
                and all(ord(c) >= 32 and c not in '<>:"/\\|?*' for c in name))


def resolve_download_path(folder: str, filename: str) -> Optional[str]:
    parent = resolve_folder(folder)
    if parent is None or not _safe_component(filename):
        return None
    path = os.path.join(parent, filename)
    return path if _is_within(TRAINING_ROOT, path) else None


def resolve_folder(folder: str) -> Optional[str]:
    if ntpath.isabs(folder) or ntpath.splitdrive(folder)[0]:
        return None
    parts = [p for p in folder.replace("\\", "/").split("/") if p not in ("", ".")]
    if not all(_safe_component(p) for p in parts):
        return None
    path = os.path.join(TRAINING_ROOT, *parts)
    return path if _is_within(TRAINING_ROOT, path) else None


def _is_within(base: str, candidate: str) -> bool:
    base = os.path.normcase(os.path.realpath(base))
    try:
        return os.path.commonpath([base, os.path.normcase(os.path.realpath(candidate))]) == base
    except ValueError:
        return False


def list_folder_files(folder: str) -> list:
    """Return a list of file entries for a folder (name, size, mtime)."""
    target = resolve_folder(folder)
    if target is None or not os.path.isdir(target):
        return []
    entries = []
    for name in sorted(os.listdir(target)):
        p = os.path.join(target, name)
        if _is_within(TRAINING_ROOT, p) and os.path.isfile(p):
            st = os.stat(p)
            entries.append({
                "name": name,
                "size": st.st_size,
                "modified": st.st_mtime,
            })
    return entries


def resolve_dataset_path(dataset_path: str) -> Optional[str]:
    """Map a user-supplied dataset path to a real .jsonl under TRAINING_ROOT (or None).

    Accepts a relative path (resolved against TRAINING_ROOT) or an absolute path that is
    still inside TRAINING_ROOT. Rejects escapes the same way the other resolvers do.
    """
    if not isinstance(dataset_path, str) or not dataset_path.strip():
        return None
    if os.path.isabs(dataset_path) or ntpath.splitdrive(dataset_path)[0]:
        target = os.path.abspath(dataset_path)
        return target if _is_within(TRAINING_ROOT, target) else None
    parts = [p for p in dataset_path.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or not all(_safe_component(p) for p in parts):
        return None
    target = os.path.join(TRAINING_ROOT, *parts)
    return target if _is_within(TRAINING_ROOT, target) else None


def dataset_rows(dataset_path: str) -> int:
    """Count valid JSON lines in a dataset file (0 on missing/invalid)."""
    path = resolve_dataset_path(dataset_path)
    if path is None or not os.path.isfile(path):
        return 0
    rows = 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    import json as _json
                    _json.loads(line)
                    rows += 1
                except ValueError:
                    continue
    except OSError:
        return 0
    return rows


def dataset_stats(dataset_path: str) -> dict:
    """Lightweight stats for a dataset .jsonl: rows, size, first message, language guess."""
    path = resolve_dataset_path(dataset_path)
    if path is None or not os.path.isfile(path):
        return {"path": dataset_path, "found": False, "rows": 0, "size": 0,
                "sample": None, "language": None}
    rows = dataset_rows(dataset_path)
    size = os.path.getsize(path)
    sample = None
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                import json as _json
                try:
                    sample = _json.loads(line)
                    break
                except ValueError:
                    continue
    except OSError:
        pass
    lang = _guess_language(sample) if sample else None
    return {"path": dataset_path, "found": True, "rows": rows, "size": size,
            "sample": sample, "language": lang}


def list_datasets() -> list:
    """List .jsonl/.json files under the training-root 'datasets' folder with row counts."""
    datasets_dir = resolve_folder("datasets")
    if datasets_dir is None or not os.path.isdir(datasets_dir):
        return []
    out = []
    for name in sorted(os.listdir(datasets_dir)):
        if not name.lower().endswith((".jsonl", ".json")):
            continue
        p = os.path.join(datasets_dir, name)
        if not os.path.isfile(p):
            continue
        st = os.stat(p)
        out.append({
            "name": name,
            "path": "datasets/" + name,
            "size": st.st_size,
            "rows": dataset_rows("datasets/" + name),
        })
    return out


def _guess_language(sample) -> Optional[str]:
    """Very rough language guess from the text fields of one sample (heuristic only)."""
    text = ""
    if isinstance(sample, dict):
        for msg in sample.get("messages", []) or []:
            if isinstance(msg, dict):
                text += " " + str(msg.get("content", ""))
        text += " " + str(sample.get("text", ""))
        text += " " + str(sample.get("output", ""))
    elif isinstance(sample, str):
        text = sample
    lowered = text.lower()
    ro_markers = ("ă", "â", "î", "ș", "ț", " și ", " din ", "este ", "român", "răspuns")
    en_markers = (" the ", " and ", " is ", " answer", "therefore", " because ", "let ")
    if any(m in lowered for m in ro_markers):
        return "ro"
    if any(m in lowered for m in en_markers):
        return "en"
    return None


def rel_to_root(abspath: str) -> str:
    """Absolute path -> relative-to-training-root, posix-separated (for display)."""
    try:
        rel = os.path.relpath(abspath, TRAINING_ROOT)
    except ValueError:
        rel = abspath
    return rel.replace(os.sep, "/")

"""Safe path resolution for uploads and downloads under the training root.

The training HTTP API is reachable over the network (LAN), so every path taken from a
query string or multipart filename is treated as untrusted. Two invariants hold:

  * an upload lands inside a training-root folder (uploads/ by default) with the basename
    only (no path traversal, no drive letters, no reserved device names);
  * a download/list resolves to a real file/dir that is a strict child of TRAINING_ROOT
    (no ``..`` escapes, no absolute paths, no symlink escapes).

Job configs (admin-only, validated in manager._normalize_config) use resolve_path instead:
a relative path resolves inside TRAINING_ROOT and an absolute path is accepted as-is, so
datasets or outputs may live on another drive.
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


def resolve_upload_path(filename: str, folder: Optional[str] = None) -> Optional[str]:
    """Map an attacker-controlled upload name to a safe destination path (or None).

    ``folder`` is an optional training-root-relative folder (validated, must be a safe
    relative path); empty / "uploads" keeps the historical default uploads/ folder.
    """
    if not isinstance(filename, str) or not filename or ntpath.splitdrive(filename)[0]:
        return None
    base = os.path.basename((filename or "").replace("\\", "/"))
    base = base.strip()
    if not base or base in (".", ".."):
        return None
    if not _safe_component(base):
        return None
    if folder in (None, "", "uploads"):
        parent = TRAINING_UPLOADS_DIR
    else:
        parent = resolve_folder(str(folder))
        if parent is None:
            return None
    dest = os.path.join(parent, base)
    return dest if _is_within(TRAINING_ROOT, dest) else None


def _safe_component(name: str) -> bool:
    return bool(name and len(name) <= 255 and name not in (".", "..")
                and not name.endswith((".", " "))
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


def _require_within(target: str, message: str) -> None:
    """Final containment gate used by the tree mutations (rename/move/delete/mkdir).

    Every tree mutation resolves its source and destination through _rel_parts (plain
    names only: no '..', no drive/UNC, no reserved device names, no ':' streams) and then
    calls this before touching the disk, so no request - however malformed - can rename or
    move anything outside TRAINING_ROOT (symlinks/junctions are resolved by realpath).
    """
    if not _is_within(TRAINING_ROOT, target):
        raise ValueError(message)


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


def resolve_path(path: str, must_exist: bool = False) -> Optional[str]:
    """Resolve a job-config path: relative -> under TRAINING_ROOT, absolute -> used as-is.

    Job configs are admin-only, so an absolute path may point anywhere (external drive,
    shared dataset folder, external output folder). A relative path must stay component-
    safe inside TRAINING_ROOT (no '..', no drive letters). Returns None for an empty path,
    an unsafe relative path, or (with must_exist) a target that is missing on disk.
    """
    if not isinstance(path, str) or not path.strip():
        return None
    raw = path.strip()
    if os.path.isabs(raw) or ntpath.splitdrive(raw)[0]:
        target = os.path.abspath(raw)
    else:
        parts = [p for p in raw.replace("\\", "/").split("/") if p not in ("", ".")]
        if not parts or not all(_safe_component(p) for p in parts):
            return None
        target = os.path.join(TRAINING_ROOT, *parts)
    if must_exist and not os.path.exists(target):
        return None
    return target


def resolve_input_path(path: str, kind: str = "file") -> Optional[str]:
    """Resolve a job input that must exist: kind='file' (default) or kind='dir'."""
    target = resolve_path(path, must_exist=True)
    if target is None:
        return None
    if kind == "dir":
        return target if os.path.isdir(target) else None
    return target if os.path.isfile(target) else None


def resolve_output_path(path: str) -> Optional[str]:
    """Resolve a job output path (relative -> TRAINING_ROOT, absolute external allowed)."""
    return resolve_path(path)


def resolve_dataset_path(dataset_path: str) -> Optional[str]:
    """Map a dataset path to a file path: relative under TRAINING_ROOT, absolute as-is.

    Absolute paths may point outside TRAINING_ROOT (external drive / shared data).
    """
    return resolve_path(dataset_path)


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


# --- folder tree (panel "Training folder" section) -----------------------------

_TREE_MAX_ENTRIES = 300
#: Top-level folders managed by the training runtime: never renamed or deleted from the tree
#: (jobs have their own delete, venv/cache must never be wiped).
_TREE_PROTECTED_ROOTS = ("jobs", "venv", "cache")
#: Fixed home folders: the folder itself stays, its contents are renameable/deletable.
_TREE_FIXED_ROOTS = ("datasets", "uploads")
#: Top-level folders the media walk skips (not training data).
_WALK_SKIP_ROOTS = ("jobs", "venv", "cache")
#: Image/video extensions used by media_overview AND the vision workers (vision_common
#: re-exports them), so the folder counters and the worker accept the same files.
MEDIA_IMAGE_EXT = (".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".bmp", ".webp", ".gif")
MEDIA_VIDEO_EXT = (".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v")


def _tree_editable(parts) -> bool:
    """True when a tree path may be renamed/deleted (not protected, not a fixed empty root)."""
    if not parts or parts[0] in _TREE_PROTECTED_ROOTS:
        return False
    return not (len(parts) == 1 and parts[0] in _TREE_FIXED_ROOTS)


def _rel_parts(path: str):
    """Split a training-root-relative path into safe components ([] for the root, None invalid)."""
    if not isinstance(path, str):
        return None
    if ntpath.isabs(path) or ntpath.splitdrive(path)[0]:
        return None
    parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".")]
    if not all(_safe_component(p) for p in parts):
        return None
    return parts


def list_tree(path: str = "") -> Optional[dict]:
    """One level of the training root: dirs first, then files (None for an invalid path)."""
    parts = _rel_parts(path or "")
    if parts is None:
        return None
    target = resolve_folder("/".join(parts))
    if target is None or not os.path.isdir(target):
        return None
    dirs, files = [], []
    for name in sorted(os.listdir(target), key=str.lower):
        p = os.path.join(target, name)
        if not _is_within(TRAINING_ROOT, p):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        rel = "/".join(parts + [name])
        if os.path.isdir(p):
            dirs.append({"name": name, "path": rel, "kind": "dir", "size": None,
                         "modified": st.st_mtime})
        elif os.path.isfile(p):
            files.append({"name": name, "path": rel, "kind": "file", "size": st.st_size,
                          "modified": st.st_mtime})
    entries = dirs + files
    return {"path": "/".join(parts), "entries": entries[:_TREE_MAX_ENTRIES],
            "truncated": len(entries) > _TREE_MAX_ENTRIES}


def make_folder(path: str) -> str:
    """Create a folder inside the training root; returns its posix relative path."""
    parts = _rel_parts(path)
    if not parts:
        raise ValueError("Invalid folder path")
    target = os.path.join(TRAINING_ROOT, *parts)
    _require_within(target, "Invalid folder path")
    if os.path.exists(target) and not os.path.isdir(target):
        raise ValueError("A file with that name already exists")
    try:
        os.makedirs(target, exist_ok=True)
    except OSError as e:
        raise ValueError(f"Could not create folder: {e.strerror or e}") from e
    return "/".join(parts)


def delete_entry(path: str) -> dict:
    """Delete one tree file/folder (refuses jobs/, venv/, cache/ and the datasets/uploads roots)."""
    import shutil
    parts = _rel_parts(path)
    if not parts:
        raise ValueError("Invalid path")
    if not _tree_editable(parts):
        raise ValueError("This folder cannot be deleted (managed by the training runtime)")
    target = os.path.join(TRAINING_ROOT, *parts)
    _require_within(target, "File not found")
    if not os.path.exists(target):
        raise ValueError("File not found")
    try:
        if os.path.isdir(target):
            shutil.rmtree(target)
        else:
            os.remove(target)
    except OSError as e:
        raise ValueError(f"Could not delete: {e.strerror or e}") from e
    return {"path": "/".join(parts), "deleted": True}


def rename_entry(path: str, new_name: str) -> dict:
    """Rename a tree file/folder in place (plain name only, same rules as delete_entry)."""
    parts = _rel_parts(path)
    if not parts:
        raise ValueError("Invalid path")
    if not _tree_editable(parts):
        raise ValueError("This folder cannot be renamed (managed by the training runtime)")
    name = new_name.strip() if isinstance(new_name, str) else ""
    if not name or not _safe_component(name):
        raise ValueError('Invalid name (plain name only, none of / \\ : * ? " < > |)')
    parent = os.path.join(TRAINING_ROOT, *parts[:-1])
    target = os.path.join(TRAINING_ROOT, *parts)
    dest = os.path.join(parent, name)
    _require_within(target, "File not found")
    _require_within(dest, "Invalid name")
    if not os.path.exists(target):
        raise ValueError("File not found")
    same = os.path.normcase(os.path.abspath(dest)) == os.path.normcase(os.path.abspath(target))
    if not same and os.path.exists(dest):
        raise ValueError("A file or folder with that name already exists")
    if name != parts[-1]:
        try:
            os.rename(target, dest)
        except OSError as e:
            raise ValueError(f"Rename failed: {e.strerror or e}") from e
    return {"path": "/".join(parts), "new_path": "/".join(parts[:-1] + [name])}


def move_entry(path: str, dest_folder: str = "") -> dict:
    """Move a tree file/folder into another folder inside the training root.

    Same rules as rename_entry (protected/fixed roots refused); the destination folder
    must already exist, may not be inside jobs/venv/cache, and a folder cannot move into
    itself or one of its own subfolders. An existing name in the destination is refused.
    """
    parts = _rel_parts(path)
    if not parts:
        raise ValueError("Invalid path")
    if not _tree_editable(parts):
        raise ValueError("This folder cannot be moved (managed by the training runtime)")
    dest_parts = _rel_parts(dest_folder or "")
    if dest_parts is None:
        raise ValueError("Invalid destination folder")
    if dest_parts and dest_parts[0] in _TREE_PROTECTED_ROOTS:
        raise ValueError("Cannot move into a folder managed by the training runtime")
    dest_dir = os.path.join(TRAINING_ROOT, *dest_parts) if dest_parts else TRAINING_ROOT
    _require_within(dest_dir, "Destination folder not found")
    if not os.path.isdir(dest_dir):
        raise ValueError("Destination folder not found")
    if parts[:-1] == dest_parts:
        return {"path": "/".join(parts), "new_path": "/".join(parts)}
    target = os.path.join(TRAINING_ROOT, *parts)
    _require_within(target, "File not found")
    if not os.path.exists(target):
        raise ValueError("File not found")
    if os.path.isdir(target):
        src = os.path.normcase(os.path.realpath(target))
        dst = os.path.normcase(os.path.realpath(dest_dir))
        if dst == src or dst.startswith(src + os.sep):
            raise ValueError("Cannot move a folder into itself")
    dest = os.path.join(dest_dir, parts[-1])
    _require_within(dest, "Destination is outside the training folder")
    if os.path.exists(dest):
        raise ValueError("A file or folder with that name already exists there")
    try:
        os.rename(target, dest)
    except OSError as e:
        raise ValueError(f"Move failed: {e.strerror or e}") from e
    return {"path": "/".join(parts), "new_path": "/".join(dest_parts + [parts[-1]])}


_TREE_MOVE_MAX_ITEMS = 200


def move_entries(paths, dest_folder: str = "") -> dict:
    """Move several tree entries into one folder (drag-and-drop multi-select).

    The destination and every source follow move_entry's rules (protected/fixed
    roots refused, existing names conflict). Parents are handled before their children,
    and a path inside another selected folder is skipped because moving that folder
    already carries it. Per-item refusals land in 'failed' so the rest still moves.
    """
    if not isinstance(paths, (list, tuple)) or not paths:
        raise ValueError("No paths to move")
    if len(paths) > _TREE_MOVE_MAX_ITEMS:
        raise ValueError("Too many items selected")
    dest_parts = _rel_parts(dest_folder or "")
    if dest_parts is None:
        raise ValueError("Invalid destination folder")
    if dest_parts and dest_parts[0] in _TREE_PROTECTED_ROOTS:
        raise ValueError("Cannot move into a folder managed by the training runtime")
    dest_dir = os.path.join(TRAINING_ROOT, *dest_parts) if dest_parts else TRAINING_ROOT
    _require_within(dest_dir, "Destination folder not found")
    if not os.path.isdir(dest_dir):
        raise ValueError("Destination folder not found")
    dest = "/".join(dest_parts)

    ordered = []
    for p in paths:
        pp = _rel_parts(p) if isinstance(p, str) else None
        if pp is None:
            raise ValueError("Invalid path")
        rel = "/".join(pp)
        if rel not in ordered:
            ordered.append(rel)
    ordered.sort(key=lambda p: (p.count("/"), p))

    moved, skipped, failed, covered = [], [], [], []
    for rel in ordered:
        if any(rel == c or rel.startswith(c + "/") for c in covered):
            skipped.append(rel)
            continue
        try:
            res = move_entry(rel, dest)
        except ValueError as e:
            failed.append({"path": rel, "error": str(e)})
            continue
        covered.append(rel)
        if res["new_path"] == res["path"]:
            skipped.append(rel)          # already in the destination folder
        else:
            moved.append(res)
    return {"dest_folder": dest, "moved": moved, "skipped": skipped, "failed": failed}


def media_overview() -> dict:
    """Folders holding images + video files under the training root (vision job pickers)."""
    folders, videos = [], []
    if not os.path.isdir(TRAINING_ROOT):
        return {"folders": folders, "videos": videos}
    for root, dirnames, filenames in os.walk(TRAINING_ROOT):
        rel = rel_to_root(root)
        top = "" if rel == "." else rel.split("/")[0]
        if top in _WALK_SKIP_ROOTS:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in sorted(dirnames, key=str.lower) if _safe_component(d)]
        images = 0
        for f in sorted(filenames, key=str.lower):
            low = f.lower()
            p = os.path.join(root, f)
            if low.endswith(MEDIA_IMAGE_EXT):
                images += 1
            elif low.endswith(MEDIA_VIDEO_EXT):
                try:
                    videos.append({"path": rel_to_root(p), "size": os.path.getsize(p)})
                except OSError:
                    continue
        if images:
            folders.append({"path": "" if rel == "." else rel, "images": images})
    return {"folders": folders, "videos": videos}

"""Where a download lands: resolve the target directory and check root containment.

`download_file` saves exactly where it is told. A relative `download_dir` is resolved
against working_root; an ABSOLUTE path (another drive, any folder on this machine) is used
as given, so one call - link in, finished file at the named location out - needs nothing
else. `is_inside_working_root()` is still needed by the tool for the ONE case that keeps its
extra containment guard: a target inside the workspace (symlink/'..' escape protection).

Kept in its own module because two processes share it: the tool (this repo / a CLIENT copy
installed as tools.download_paths) and tests. Stdlib only.
"""

import os

#: Default landing folder for a download without an explicit directory (inside working_root).
#: Same pair as download_db.DOWNLOADS_DIRNAME / DOWNLOADS_SUBDIR - duplicated on purpose so
#: path resolution never depends on the download store module being importable.
DOWNLOADS_DIRNAME = ".temp"
DOWNLOADS_SUBDIR = "downloads"


def _norm(path: str) -> str:
    """Canonical comparison form: absolute, realpath, case-folded.

    realpath() also handles a folder that does not exist yet (it resolves the existing
    prefix), which is the normal case here - the download creates the folder itself.
    """
    text = str(path or "").strip()
    if not text:
        return ""
    return os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(text))))


def resolve_target_dir(working_root: str, download_dir: str = "") -> str:
    """Absolute directory a download is written to.

    '' / '.' / 'root' -> <working_root>/.temp/downloads (the default landing spot).
    Relative        -> resolved against working_root.
    Absolute        -> used as given (this is what frees the tool from working_root).
    """
    root = os.path.normpath(os.path.abspath(str(working_root or ".")))
    text = str(download_dir or "").strip()
    if not text or text in (".", "root"):
        return os.path.realpath(os.path.join(root, DOWNLOADS_DIRNAME, DOWNLOADS_SUBDIR))
    if os.path.isabs(text) or os.path.splitdrive(text)[0]:
        return os.path.realpath(os.path.expanduser(text))
    return os.path.realpath(os.path.normpath(os.path.join(root, text)))


def is_inside_working_root(path: str, working_root: str) -> bool:
    """True when *path* resolves to working_root itself or anything below it."""
    target = _norm(path)
    root = _norm(working_root)
    if not target or not root:
        return False
    return target == root or target.startswith(root + os.sep)


__all__ = ["DOWNLOADS_DIRNAME", "DOWNLOADS_SUBDIR", "resolve_target_dir",
           "is_inside_working_root"]

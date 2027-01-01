"""Shared logic for scan_files: walk, worker protocol, merging, formatting, spill.

NOT a tool by itself (no __tool_description__, no tool function). The subprocess spawn
lives in scan_files.py (the auditable policy row); this module only builds payloads,
merges worker JSON and renders the result text.

Design (measured in .temp/bench/python_fast on a 5,000-file corpus):
  * walk    os.scandir stack - never follows symlinks, prunes EXCLUDED_FOLDERS + .temp
  * stats   binary read; len(data) + data.count(b"\\n") - C loops, no decode
  * check   compile() on raw bytes (CPython's C parser; PEP 263 coding cookies work)
  * pool    N worker processes, each gets a round-robin slice of the paths as JSON on
            stdin and returns its chunk result as JSON on stdout
"""

import fnmatch
import json
import logging
import os
import time

from ..utils import EXCLUDED_FOLDERS, get_working_root

logger = logging.getLogger("COOLEMS.Tools.Scan")

MAX_RESULTS = 250               # rows kept in the tool result (the rest goes to spill)
MAX_WORKERS = 64                # hard cap for an explicit workers=N argument
MAX_AUTO_WORKERS = 32           # auto (workers=0) never starts more than this many
MIN_FILES_PER_WORKER = 32       # auto workers never outnumber files // this
DEADLINE_S = 300                # per worker process (one whole chunk)
DEFAULT_CHECK_MAX_BYTES = 10 * 1024 * 1024   # oversized files are skipped in check

MODES = ("list", "stats", "check")

# Heavy / scratch folders are never descended into (EXCLUDED_FOLDERS is the repo-wide
# shared definition; .temp is the scratch home of every tool).
SKIP_DIRS = frozenset(EXCLUDED_FOLDERS) | {".temp"}


# ---------------------------------------------------------------------------
# Walk
# ---------------------------------------------------------------------------

def relative_to(root: str, path: str) -> str:
    """Path as seen from working_root, so results are copyable into other tools."""
    try:
        return os.path.relpath(path, root)
    except ValueError:
        return path


def validate_pattern(pattern: str):
    """Return an error string for an unusable file-name glob, else None.

    One bare file-name glob only ('*.py'): path separators and '..' are refused - the
    directory argument is the only way to pick a subtree.
    """
    if not pattern:
        return None
    if "/" in pattern or "\\" in pattern or ".." in pattern:
        return ("Error: pattern must be a bare file-name glob (e.g. '*.py'), "
                "not a path - use the path argument for folders.")
    return None


def collect(root: str, pattern: str = ""):
    """Walk *root* with os.scandir; return (sorted absolute file paths, errors).

    Symlinks are never followed (is_dir/is_file with follow_symlinks=False, so a link
    is neither descended into nor listed). SKIP_DIRS folders are pruned before
    descending. *pattern* is a file-name glob; empty means every file.
    """
    files = []
    errors = []
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as it:
                entries = list(it)
        except OSError as exc:
            errors.append(f"{relative_to(root, directory)}: {exc.strerror or exc}")
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in SKIP_DIRS:
                        stack.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    if not pattern or fnmatch.fnmatch(entry.name, pattern):
                        files.append(entry.path)
            except OSError:
                continue
    files.sort()
    return files, errors


# ---------------------------------------------------------------------------
# Worker pool planning
# ---------------------------------------------------------------------------

def choose_workers(requested: int, file_count: int) -> int:
    """Effective number of processes: 0 = auto (CPUs, capped, scaled down for small jobs).

    workers=1 forces the in-process path. Explicit workers=N is honored up to N and the
    file count. Auto = min(cpu_count, MAX_AUTO_WORKERS), never more than
    file_count // MIN_FILES_PER_WORKER: on this box 44 processes were slower than
    16-32 (process spawn cost), measured in the benchmark.
    """
    if file_count <= 1 or requested == 1:
        return 1
    if requested and requested > 1:
        return max(1, min(int(requested), MAX_WORKERS, file_count))
    want = min(os.cpu_count() or 4, MAX_AUTO_WORKERS)
    by_files = max(1, file_count // MIN_FILES_PER_WORKER)
    return max(1, min(want, by_files))


def split_round_robin(paths, count: int) -> list:
    """Split *paths* into at most *count* balanced chunks (paths[i::count])."""
    count = max(1, min(int(count), len(paths) or 1))
    chunks = [paths[i::count] for i in range(count)]
    return [chunk for chunk in chunks if chunk]


def build_payload(mode: str, paths, max_file_bytes: int) -> str:
    """JSON job for one worker process (paths travel on stdin, never in argv)."""
    return json.dumps({"mode": mode, "paths": list(paths),
                       "max_file_bytes": int(max_file_bytes)})


# ---------------------------------------------------------------------------
# Chunk work - the SAME logic as WORKER_SOURCE, used by the in-process path (workers=1)
# ---------------------------------------------------------------------------

def stats_chunk(paths, max_file_bytes: int = 0) -> dict:
    """Read each file once in binary; return {rows, skipped, errors}.

    Files bigger than max_file_bytes are skipped by stat() BEFORE any read (a 4 GB
    model file must never be loaded to be counted).
    """
    rows = []
    skipped = []
    errors = []
    for p in paths:
        try:
            size = os.stat(p).st_size
        except OSError as exc:
            errors.append([p, str(exc)])
            continue
        if max_file_bytes and size > max_file_bytes:
            skipped.append([p, size])
            continue
        try:
            with open(p, "rb") as fh:
                data = fh.read()
        except OSError as exc:
            errors.append([p, str(exc)])
            continue
        rows.append([p, len(data), data.count(b"\n")])
    return {"rows": rows, "skipped": skipped, "errors": errors}


def check_chunk(paths, max_file_bytes: int = 0) -> dict:
    """compile() each file's raw bytes; return {ok, bad, skipped, errors}.

    SyntaxError -> [path, line, col, message]; any other compile failure (null bytes,
    undecodable source) -> [path, 0, 0, message]. Files over max_file_bytes are skipped
    by stat() BEFORE reading (oversized binaries are never loaded).
    """
    ok = 0
    bad = []
    skipped = []
    errors = []
    for p in paths:
        try:
            size = os.stat(p).st_size
        except OSError as exc:
            errors.append([p, str(exc)])
            continue
        if max_file_bytes and size > max_file_bytes:
            skipped.append([p, size])
            continue
        try:
            with open(p, "rb") as fh:
                data = fh.read()
        except OSError as exc:
            errors.append([p, str(exc)])
            continue
        try:
            compile(data, p, "exec")
            ok += 1
        except (SyntaxError, ValueError, UnicodeError) as exc:
            if isinstance(exc, SyntaxError):
                bad.append([p, int(exc.lineno or 0), int(exc.offset or 0), str(exc.msg)])
            else:
                bad.append([p, 0, 0, str(exc)])
    return {"ok": ok, "bad": bad, "skipped": skipped, "errors": errors}


# ---------------------------------------------------------------------------
# Worker source: runs as `python -c WORKER_SOURCE`, job JSON on stdin -> JSON stdout.
# Kept small and dependency-free (json + sys only). Mirrors stats_chunk/check_chunk.
# ---------------------------------------------------------------------------

WORKER_SOURCE = r'''
import json
import os
import sys


def run_stats(paths, max_file_bytes):
    rows = []
    skipped = []
    errors = []
    for p in paths:
        try:
            size = os.stat(p).st_size
        except OSError as exc:
            errors.append([p, str(exc)])
            continue
        if max_file_bytes and size > max_file_bytes:
            skipped.append([p, size])
            continue
        try:
            with open(p, "rb") as fh:
                data = fh.read()
        except OSError as exc:
            errors.append([p, str(exc)])
            continue
        rows.append([p, len(data), data.count(b"\n")])
    return {"rows": rows, "skipped": skipped, "errors": errors}


def run_check(paths, max_file_bytes):
    ok = 0
    bad = []
    skipped = []
    errors = []
    for p in paths:
        try:
            size = os.stat(p).st_size
        except OSError as exc:
            errors.append([p, str(exc)])
            continue
        if max_file_bytes and size > max_file_bytes:
            skipped.append([p, size])
            continue
        try:
            with open(p, "rb") as fh:
                data = fh.read()
        except OSError as exc:
            errors.append([p, str(exc)])
            continue
        try:
            compile(data, p, "exec")
            ok += 1
        except (SyntaxError, ValueError, UnicodeError) as exc:
            if isinstance(exc, SyntaxError):
                bad.append([p, int(exc.lineno or 0), int(exc.offset or 0), str(exc.msg)])
            else:
                bad.append([p, 0, 0, str(exc)])
    return {"ok": ok, "bad": bad, "skipped": skipped, "errors": errors}


def main():
    job = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    mode = job.get("mode")
    paths = job.get("paths") or []
    max_file_bytes = int(job.get("max_file_bytes") or 0)
    if mode == "stats":
        out = run_stats(paths, max_file_bytes)
    elif mode == "check":
        out = run_check(paths, max_file_bytes)
    else:
        out = {"error": "unknown mode: %r" % (mode,)}
    out["mode"] = mode
    sys.stdout.buffer.write(json.dumps(out).encode("utf-8"))


main()
'''


# ---------------------------------------------------------------------------
# Merge chunk results
# ---------------------------------------------------------------------------

def merge_results(mode: str, results) -> dict:
    """Combine the per-worker dicts into one result (paths sorted at the end)."""
    if mode == "stats":
        rows = []
        skipped = []
        errors = []
        for res in results:
            rows.extend(res.get("rows") or [])
            skipped.extend(res.get("skipped") or [])
            errors.extend(res.get("errors") or [])
        rows.sort(key=lambda row: row[0])
        skipped.sort(key=lambda row: row[0])
        errors.sort(key=lambda err: err[0])
        return {"rows": rows, "skipped": skipped, "errors": errors}

    ok = 0
    bad = []
    skipped = []
    errors = []
    for res in results:
        ok += int(res.get("ok") or 0)
        bad.extend(res.get("bad") or [])
        skipped.extend(res.get("skipped") or [])
        errors.extend(res.get("errors") or [])
    bad.sort(key=lambda row: row[0])
    skipped.sort(key=lambda row: row[0])
    errors.sort(key=lambda row: row[0])
    return {"ok": ok, "bad": bad, "skipped": skipped, "errors": errors}


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

def _notes(lines: list, errors, spill_note: str) -> None:
    """Append the common tail notes: walk/read errors and the spill locator."""
    if errors:
        shown = errors[:10]
        lines.append("Skipped: " + "; ".join(str(e) for e in shown))
        if len(errors) > len(shown):
            lines.append(f"({len(errors) - len(shown)} more skipped entries not shown)")
    if spill_note:
        lines.append(spill_note)


def format_list(shown, root: str, total: int, pattern: str, elapsed: float,
                spill_note: str = "", errors=None) -> str:
    """Body for mode=list: 'Found N file(s)' header + one relative path per line."""
    if total == 0:
        head = "No files found"
        if pattern:
            head += " matching " + repr(pattern)
        lines = [head + "."]
        _notes(lines, errors, spill_note)
        return "\n".join(lines)

    what = (" matching " + repr(pattern)) if pattern else ""
    lines = [f"Found {total} file(s){what} - sorted by path ({elapsed:.2f}s)"]
    lines.extend(relative_to(root, p) for p in shown)
    if len(shown) < total:
        lines.append(f"\nCapped at {len(shown)} of {total} files - narrow the pattern or path.")
    _notes(lines, errors, spill_note)
    return "\n".join(lines)


def _skipped_note(lines: list, skipped, root: str) -> None:
    """One line naming the first few files skipped for being over max_file_bytes."""
    if not skipped:
        return
    sizes = ", ".join(f"{relative_to(root, p)} ({size} bytes)" for p, size in skipped[:5])
    more = f" (+{len(skipped) - 5} more)" if len(skipped) > 5 else ""
    lines.append(f"Skipped over max_file_bytes: {sizes}{more}")


def format_stats(shown_rows, root: str, res: dict, pattern: str, elapsed: float,
                 workers: int, spill_note: str = "") -> str:
    """Body for mode=stats: totals header + 'lines bytes path' rows."""
    rows = res.get("rows") or []
    skipped = res.get("skipped") or []
    errors = res.get("errors") or []
    total_bytes = sum(row[1] for row in rows)
    total_lines = sum(row[2] for row in rows)
    what = (" matching " + repr(pattern)) if pattern else ""
    lines = [f"Scanned {len(rows)} file(s){what}: {total_bytes} bytes, {total_lines} lines "
             f"({elapsed:.2f}s, {workers} worker(s))"]
    for path, nbytes, nlines in shown_rows:
        lines.append(f"{nlines:>8} lines {nbytes:>10} bytes  {relative_to(root, path)}")
    if len(shown_rows) < len(rows):
        lines.append(f"\nCapped at {len(shown_rows)} of {len(rows)} files - "
                     "narrow the pattern or path.")
    _skipped_note(lines, skipped, root)
    _notes(lines, errors, spill_note)
    return "\n".join(lines)


def format_check(shown_bad, root: str, res: dict, pattern: str, elapsed: float,
                 workers: int, spill_note: str = "") -> str:
    """Body for mode=check: counts header + 'path:line:col: message' rows."""
    ok = int(res.get("ok") or 0)
    bad = res.get("bad") or []
    skipped = res.get("skipped") or []
    errors = res.get("errors") or []
    total = ok + len(bad) + len(skipped)
    what = (" matching " + repr(pattern)) if pattern else ""
    lines = [f"Checked {total} file(s){what}: {ok} ok, {len(bad)} with errors, "
             f"{len(skipped)} skipped ({elapsed:.2f}s, {workers} worker(s))"]
    for path, line, col, msg in shown_bad:
        lines.append(f"{relative_to(root, path)}:{line}:{col}: {msg}")
    if len(shown_bad) < len(bad):
        lines.append(f"\nCapped at {len(shown_bad)} of {len(bad)} errors - "
                     "narrow the pattern or path.")
    _skipped_note(lines, skipped, root)
    _notes(lines, errors, spill_note)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Spill
# ---------------------------------------------------------------------------

def write_spill(name: str, body: str) -> str:
    """Save a capped result under .temp/spill/ and return a locator line ('' on failure).

    Repo rule keeps scratch work in .temp, so the full list stays retrievable without
    polluting the tree. A spill failure must never break the tool result.
    """
    try:
        root = get_working_root()
        spill_dir = os.path.join(root, ".temp", "spill")
        os.makedirs(spill_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        ms = int((time.time() % 1) * 1000)
        path = os.path.join(spill_dir, f"{name}_{stamp}_{ms:03d}.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        return f"Full result saved to {relative_to(root, path)} (read_file it for the rest)."
    except Exception as exc:
        logger.warning("[scan_files] spill write failed: %s", exc)
        return ""

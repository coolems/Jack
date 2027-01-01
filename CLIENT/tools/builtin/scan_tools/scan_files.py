"""scan_files - fast bulk scan of a directory tree inside working_root (pure Python).

Three read-only modes over ONE os.scandir walk:
  list   sorted relative paths (optionally filtered by one file-name glob)
  stats  bytes + line count per file, plus totals
  check  Python syntax check per file with CPython's own compile() on raw bytes
         (PEP 263 coding cookies work); reports path:line:col: message

PARALLEL BY DEFAULT: stats/check split the file list round-robin across worker processes
(sys.executable -c WORKER_SOURCE - fixed argv; paths arrive as JSON on stdin).
workers=0 (default) = min(cpu_count, 32), scaled down for small jobs; 1 = in-process.
compile() is CPU-bound under the GIL, so the pool is processes, never threads.

The spawn lives ONLY in this file (subprocess.run - policy.py allows it for 'scan_files');
_scan_core.py has no subprocess import.
"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "scan_files",
        "description": "Bulk scan a directory tree: list paths, count bytes/lines, or syntax-check Python files with CPython's compile. Parallel worker processes by default; capped rows spill to .temp/spill/.",
        "parameters": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "description": "One of: 'list' (sorted paths), 'stats' (bytes/lines per file), 'check' (Python syntax check via compile)."
                },
                "path": {
                    "type": "string",
                    "description": "Dir relative and only in working_root (empty = working_root).",
                    "default": ""
                },
                "pattern": {
                    "type": "string",
                    "description": "One file-name glob ('*.py', '*.rs'); empty = all files. check defaults to '*.py'.",
                    "default": ""
                },
                "workers": {
                    "type": "integer",
                    "description": "Worker processes: 0 = auto (CPUs, max 32), 1 = in-process, up to 64 explicit.",
                    "default": 0
                },
                "max_results": {
                    "type": "integer",
                    "description": "Max rows returned (1-250); the rest spills to .temp/spill/.",
                    "default": 250
                },
                "max_file_bytes": {
                    "type": "integer",
                    "description": "stats/check: skip files bigger than this after stat() (default 10 MB; 0 or negative uses the default).",
                    "default": 10485760
                }
            },
            "required": ["mode"]
        }
    }
}

import json
import logging
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from ..utils import get_working_root, resolve_path_to_dir
from ._scan_core import (
    DEFAULT_CHECK_MAX_BYTES, DEADLINE_S, MAX_RESULTS, MODES, WORKER_SOURCE,
    build_payload, check_chunk, choose_workers, collect, format_check, format_list,
    format_stats, merge_results, relative_to, split_round_robin, stats_chunk,
    validate_pattern, write_spill,
)

logger = logging.getLogger("COOLEMS.Tools.Scan")

# CREATE_NO_WINDOW on Windows: one call can start dozens of workers, none may flash a
# console window. POSIX wants creationflags=0.
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _run_worker(payload: str) -> dict:
    """Run ONE worker: `python -c WORKER_SOURCE`, job JSON on stdin -> JSON on stdout."""
    r = subprocess.run(
        [sys.executable, "-c", WORKER_SOURCE],
        input=payload, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
        timeout=DEADLINE_S, creationflags=_NO_WINDOW)
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip()[:400]
        raise RuntimeError(f"worker exit {r.returncode}: {detail or 'no detail'}")
    try:
        return json.loads(r.stdout or "")
    except ValueError as exc:
        raise RuntimeError(f"worker returned bad JSON: {exc}")


def _run_pool(mode: str, chunks, max_file_bytes: int) -> list:
    """Run one worker process per chunk, all at once, collect the parsed JSON results."""
    payloads = [build_payload(mode, chunk, max_file_bytes) for chunk in chunks]
    with ThreadPoolExecutor(max_workers=len(payloads)) as pool:
        return list(pool.map(_run_worker, payloads))


def _collect_chunks(mode: str, chunks, max_file_bytes: int, workers: int) -> list:
    """Run the chunks: in-process when workers == 1, else the worker-process pool."""
    if workers <= 1:
        if mode == "stats":
            return [stats_chunk(chunk, max_file_bytes) for chunk in chunks]
        return [check_chunk(chunk, max_file_bytes) for chunk in chunks]
    return _run_pool(mode, chunks, max_file_bytes)


def scan_files(mode: str, path: str = "", pattern: str = "", workers: int = 0,
               max_results: int = MAX_RESULTS,
               max_file_bytes: int = DEFAULT_CHECK_MAX_BYTES) -> str:
    """Scan a directory tree inside working_root: list paths, stats, or Python check.

        SECURITY RULE - CRITICAL:
            * path = DIRECTORY only (e.g. 'CLIENT'), resolved against working_root.
              '..' traversal and absolute paths outside working_root are refused.

        Args:
            mode: 'list' | 'stats' | 'check'.
            path: Directory to scan (empty = working_root).
            pattern: One file-name glob ('*.py'); empty = all files (check: '*.py').
            workers: Worker processes: 0 = auto (min(cpu_count, 32)), 1 = in-process,
                up to 64 explicit.
            max_results: Cap for the rows returned (1-250); the rest spills to .temp/spill/.
            max_file_bytes: stats/check - files bigger than this are skipped after stat()
                (default 10 MB; 0 or negative uses the default); a huge model/binary
                file is never read.

        Returns:
            Header + up to max_results rows (paths / 'lines bytes path' / 'path:line:col:
            message'), or 'Error: ...' carrying the reason.
    """
    logger.info(f"[scan_files] mode={mode!r} path={path!r} pattern={pattern!r} "
                f"workers={workers!r}")

    try:
        if not isinstance(mode, str) or mode.strip().lower() not in MODES:
            return "Error: mode must be one of: list, stats, check."
        mode = mode.strip().lower()
        if not isinstance(path, str) or not isinstance(pattern, str):
            return "Error: path and pattern must be strings."
        try:
            workers_i = int(workers)
        except (TypeError, ValueError):
            return "Error: workers must be an integer (0 = auto, 1-64)."
        if workers_i < 0:
            return "Error: workers must be 0 (auto) or a positive integer."
        try:
            cap = int(max_results)
        except (TypeError, ValueError):
            return f"Error: max_results must be an integer (1-{MAX_RESULTS})."
        cap = max(1, min(cap, MAX_RESULTS))
        try:
            max_bytes = int(max_file_bytes)
        except (TypeError, ValueError):
            return "Error: max_file_bytes must be an integer."
        if max_bytes <= 0:
            max_bytes = DEFAULT_CHECK_MAX_BYTES   # 0/negative -> default; never disable the size guard

        pat = (pattern or "").strip()
        pattern_err = validate_pattern(pat)
        if pattern_err:
            return pattern_err

        working = get_working_root()
        dirpath = resolve_path_to_dir(working, path)
        if not os.path.isdir(dirpath):
            return f"Error: '{path}' is not a directory inside working_root - use " \
                   "list_files to confirm the path (scan_files takes a DIRECTORY)."

        if mode == "check" and not pat:
            pat = "*.py"

        t0 = time.perf_counter()
        files, walk_errors = collect(dirpath, pat)
        total = len(files)

        if mode == "list":
            shown = files[:cap]
            elapsed = time.perf_counter() - t0
            spill_note = ""
            if total > cap:
                body = "\n".join(relative_to(working, p) for p in files)
                spill_note = write_spill("scan_list", body)
            return format_list(shown, working, total, pat, elapsed, spill_note, walk_errors)

        if total == 0:
            elapsed = time.perf_counter() - t0
            if mode == "stats":
                empty = {"rows": [], "skipped": [], "errors": list(walk_errors)}
                return format_stats([], working, empty, pat, elapsed, 1)
            empty = {"ok": 0, "bad": [], "skipped": [], "errors": list(walk_errors)}
            return format_check([], working, empty, pat, elapsed, 1)

        workers_n = choose_workers(workers_i, total)
        chunks = split_round_robin(files, workers_n)
        try:
            results = _collect_chunks(mode, chunks, max_bytes, workers_n)
        except subprocess.TimeoutExpired:
            return f"Error: scan timed out after {DEADLINE_S}s - narrow the pattern or path."
        except (RuntimeError, OSError) as exc:
            return f"Error: scan worker failed: {exc}"
        merged = merge_results(mode, results)
        elapsed = time.perf_counter() - t0

        if mode == "stats":
            res = merged
            res["errors"] = list(walk_errors) + [
                f"{relative_to(working, p)}: {e}" for p, e in res["errors"]]
            rows = res["rows"]
            spill_note = ""
            if len(rows) > cap:
                body = "\n".join(
                    f"{nlines:>8} lines {nbytes:>10} bytes  {relative_to(working, p)}"
                    for p, nbytes, nlines in rows)
                spill_note = write_spill("scan_stats", body)
            return format_stats(rows[:cap], working, res, pat, elapsed, workers_n,
                                spill_note)

        res = merged
        res["errors"] = list(walk_errors) + [
            f"{relative_to(working, p)}: {e}" for p, e in res["errors"]]
        bad = res["bad"]
        spill_note = ""
        if len(bad) > cap:
            body = "\n".join(
                f"{relative_to(working, p)}:{line}:{col}: {msg}"
                for p, line, col, msg in bad)
            spill_note = write_spill("scan_check", body)
        return format_check(bad[:cap], working, res, pat, elapsed, workers_n, spill_note)

    except ValueError as e:
        logger.warning(f"[scan_files] Security violation for path={path!r}: {e}")
        return f"Error: {e}"
    except Exception as e:
        logger.error(f"[scan_files] Failed for path={path!r}: {e}")
        return f"Error: scan_files failed: {e}"

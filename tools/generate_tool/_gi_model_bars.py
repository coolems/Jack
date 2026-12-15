"""generate_image - .setup_progress.json bar/row bookkeeping (pure data helpers)."""

import json
import logging
import time as _time

logger = logging.getLogger("COOLEMS.Tools.Generate")




def norm_bar_name(name: str):
    """Normalize a per-file bar name for matching.

        The prep script strips the xet suffixes (': reconstructing file' / ': downloading
        bytes') and the truncation markers, but variants survive: a name that is EXACTLY
        the file path plus a bare colon (suffix cut at the 300-char cap) or the full suffix.
        Such names match no manifest row and would spawn a phantom twin row. Cut everything
        from the first ': ' onward, then strip trailing colons - the file path part always
        precedes any xet suffix (HF repo paths never contain ':').

    """
    n = str(name or "").strip()
    cut = n.find(": ")
    if cut > 0:
        n = n[:cut]
    while n.endswith(":"):
        n = n[:-1].rstrip()
    return n


def match_known_file(model_state: dict, name: str, size=None):
    """Match a per-file bar's (possibly truncated) name to its manifest row.
        hf truncates long names for display - http_get keeps the LAST 40 chars with a leading '(...)', xet_get keeps the FIRST 40 + trailing '(...)'. The prep script already strips those
        markers, so here we match by exact path first, then by suffix (handles both truncation
        styles), then by prefix. Matching is scoped to the CURRENT repo's rows (sequential) - a
        file name that exists in an earlier repo must not be re-used for this repo's bar.

    """
    files = model_state.get("files") or {}
    if not files:
        return name, True
    n = norm_bar_name(name)
    if not n:
        return name, True
    cur_repo = model_state.get("current_repo")
    try:
        want_size = int(size) if size is not None else 0
    except (TypeError, ValueError):
        want_size = 0

    def _scoped():
        for key in files:
            v = files[key]
            if cur_repo is not None and v.get("_repo") not in (None, cur_repo):
                continue  # row belongs to an earlier repo - out of scope
            yield key, v

    def _path(key):
        # Row keys are "<repo>:<path>" (per-repo scoping); match on the bare path part.
        return key.split(":", 1)[1] if ":" in key else key

    def _narrow(hits):
        """One candidate, or the single candidate whose manifest size matches the event."""
        if len(hits) == 1:
            return hits[0]
        if want_size > 0:
            by_size = [k for k in hits if int(files[k].get("size") or 0) == want_size]
            if len(by_size) == 1:
                return by_size[0]
        return None

    # 1) exact (manifest rows' bare paths)
    for key, v in _scoped():
        if _path(key) == n and "size" in v:
            return key, True
    # 2) suffix match - a truncated tail is always a suffix of the full path
    hits = [k for k, v in _scoped() if len(n) >= 4 and _path(k).endswith(n)]
    pick = _narrow(hits)
    if pick:
        return pick, False
    # 3) prefix match (xet keeps the FIRST 40 chars + marker)
    hits = [k for k, v in _scoped() if len(n) >= 12 and _path(k).startswith(n[:40])]
    pick = _narrow(hits)
    if pick:
        return pick, False
    # 4) same basename as an existing current-repo row - a display variant of a file we already track
    base = n.rsplit("/", 1)[-1]
    if len(base) >= 4:
        pick = _narrow([k for k, v in _scoped() if _path(k).rsplit("/", 1)[-1] == base])
        if pick:
            return pick, False
    return n, False


def pick_current_file(model_state: dict):
    """The file to show on the UI Current line (/ + repo-scoped)."""
    files = model_state.get("files") or {}
    cur_repo = model_state.get("current_repo")

    def _repo_rank(v):
        return 1 if (cur_repo is None or v.get("_repo") in (None, cur_repo)) else 0

    best, best_key = None, (-1, -1, -1)
    for k in files:
        v = files[k]
        if not v.get("_seen"):
            continue  # manifest-only row - never 'current' (v14 ghost-row fix)
        if v.get("done"):
            continue
        got = int(v.get("downloaded") or 0)
        sz = int(v.get("size") or 0)
        if sz and got >= sz:
            continue  # effectively finished even without the explicit flag
        key = (_repo_rank(v), int(v.get("_upd") or 0), 1 if got > 0 else 0, got)
        if key > best_key:
            best, best_key = k, key
    if best is not None:
        return best
    # Pass 2 - nothing in flight right now (between files / finalize tail): name the most
    # recently updated row that has REAL bytes. The UI Current line must always show a real
    # file with its real numbers, never an aggregate label. Manifest-only rows (0 bytes)
    # are still excluded - they have nothing to show.
    best, best_key = None, (-1, -1, -1)
    for k in files:
        v = files[k]
        if not v.get('_seen'):
            continue
        got = int(v.get("downloaded") or 0)
        sz = int(v.get("size") or 0)
        if not (sz and got > 0):
            continue
        key = (_repo_rank(v), int(v.get("_upd") or 0), got)
        if key > best_key:
            best, best_key = k, key
    return best


def sweep_ghost_rows(model_state: dict, final: bool = False) -> None:
    """Mark manifest-only rows done once NO bytes can be in flight anymore
    hf 1.x returns early without creating any progress bar for files that are already cached
    or land too fast to ever open a bar. Those rows would stay at 0 bytes / done=false
    forever and pin the UI Current line on a fake 'starting' file.
    Triggers are AUTHORITATIVE completion signals only - never byte arithmetic:
      * final=True - the prep script printed MODEL_READY for this repo's run:
        snapshot_download returned, so anything left over is definitively on disk;
      * the 'Fetching N files' counter reports all files finished (files_done ==
        files_total) - hf's own completion signal.
    """
    files = model_state.get("files") or {}
    if not files:
        return
    try:
        f_total = int(model_state.get("files_total") or 0)
        f_done = int(model_state.get("files_done") or 0)
    except (TypeError, ValueError):
        return
    counter_done = f_total > 0 and f_done >= f_total
    if not (final or counter_done):
        return
    cur_repo = model_state.get("current_repo")
    for v in files.values():
        if v.get("done"):
            continue
        if not final:
            # Mid-run counter completion: only rows that never opened a bar can be swept
            # (a seen row may still be finishing its own bar); earlier repos are settled.
            if v.get("_seen"):
                continue
            if cur_repo is not None and v.get("_repo") not in (None, cur_repo):
                continue  # earlier repo's row - already settled by its own sweep
        # final=True runs only after the prep script printed MODEL_READY for EVERY repo -
        # snapshot_download returned, so whatever row is left IS on disk. That includes
        # seen rows whose bar never reported its close (2026-10-23: trusting only the
        # explicit flag left such rows below 100% forever).
        sz = int(v.get("size") or 0)
        v["done"] = True
        if sz > 0 and int(v.get("downloaded") or 0) < sz:
            v["downloaded"] = sz  # it was on disk - show the row complete, not 0%


def parse_model_progress_line(line: str):
    """Parse one prep-script stdout line; returns (event_dict | None, is_contract_line).

        Contract lines ('MODEL_READY'/'MODEL_NOT_READY') are detected separately so the
        existing ready-check logic keeps working byte-for-byte. JSON progress events from
        the tqdm class arrive as {'type': 'count'|'total'|'phase'|'file', ...}; the prep
        script also emits one {'type': 'manifest', 'files': [...]} line per repo.

        Anything else is ignored. Informational only - a parse failure never affects the
        download.

    """
    s = (line or "").strip()
    if not s:
        return None, False
    if s.startswith("MODEL_READY:") or s.startswith("MODEL_NOT_READY:"):
        return None, True
    try:
        ev = json.loads(s)
    except Exception:
        return None, False
    if isinstance(ev, dict) and ev.get("type") in ("count", "total", "phase", "file", "manifest"):

        return ev, False

    return None, False


def _repo_rows(model_state: dict):
    """File rows belonging to the CURRENT repo (rows without a tag count as current)."""
    files = model_state.get("files") or {}
    cur = model_state.get("current_repo")
    if cur is None:
        return list(files.values())
    return [v for v in files.values() if v.get("_repo") in (None, cur)]


def recompute_totals(model_state: dict) -> None:
    """Rebuild the stage totals from file rows (in place).

    With max_workers=1 the per-file rows are complete and monotonic - they ARE the
    statistics. The LIVE numbers (total_size / downloaded / files_done) describe the repo
    being fetched right now, so a multi-repo run shows each repo's own 0->100% arc; the
    grand totals across ALL repos are kept separately as *_grand for context."""
    files = model_state.get("files") or {}
    if not files:
        return
    vals = _repo_rows(model_state)
    cur_total = sum(int(v.get("size") or 0) for v in vals)
    cur_bytes = sum(int(v.get("downloaded") or 0) for v in vals)
    cur_done = sum(1 for v in vals if v.get("done"))

    all_total = sum(int(v.get("size") or 0) for v in files.values())
    all_bytes = sum(int(v.get("downloaded") or 0) for v in files.values())
    all_done = sum(1 for v in files.values() if v.get("done"))

    # live (current repo) - monotonic within the run: re-emitted events must never push
    # numbers backwards. A NEW repo's manifest resets its own arc to 0 (see manifest branch).
    if cur_total > int(model_state.get("total_size") or 0):
        model_state["total_size"] = cur_total
    if cur_bytes > int(model_state.get("downloaded") or 0):
        model_state["downloaded"] = cur_bytes
    if cur_done > int(model_state.get("files_done") or 0):
        model_state["files_done"] = cur_done

    # grand totals across all repos (context for the UI's 'Repo X of Y' line)
    if all_total > int(model_state.get("total_size_grand") or 0):
        model_state["total_size_grand"] = all_total
    if all_bytes > int(model_state.get("downloaded_grand") or 0):
        model_state["downloaded_grand"] = all_bytes
    if all_done > int(model_state.get("files_done_grand") or 0):
        model_state["files_done_grand"] = all_done


def update_stage_speed(model_state: dict, ev_speed=None) -> None:
    """Live speed/ETA for the Total line, derived from this repo's byte arc.

    The timing anchor is set by the repo's manifest (or lazily by its first event), so the rate
    is 'bytes moved since this repo started / wall time since then'. That stays correct when
    huggingface_hub emits only per-file events, where an aggregate-bar average leaves the Total
    line without speed/ETA. Falls back to the event's own average for the first ~1.5 s, before
    the anchor has enough movement to be meaningful.
    """
    try:
        cur_repo = model_state.get("current_repo")
        if "_repo_t0" not in model_state or model_state.get("_t0_repo") != cur_repo:
            model_state["_repo_t0"] = _time.time()
            model_state["_t0_bytes"] = int(model_state.get("downloaded") or 0)
            model_state["_t0_repo"] = cur_repo
        t0 = float(model_state.get("_repo_t0") or 0)
        elapsed = _time.time() - t0 if t0 else 0.0
        moved = int(model_state.get("downloaded") or 0) - int(model_state.get("_t0_bytes") or 0)
        speed = (moved / elapsed) if (elapsed > 1.5 and moved > 0) else \
            (float(ev_speed) if isinstance(ev_speed, (int, float)) and ev_speed > 0 else 0.0)
        if speed <= 0:
            return
        model_state["speed_bps"] = round(speed, 1)
        total = int(model_state.get("total_size") or 0)
        done = int(model_state.get("downloaded") or 0)
        if total > done:
            model_state["eta_sec"] = round(min((total - done) / speed, 86400.0), 1)
        else:
            model_state.pop("eta_sec", None)
    except Exception as e:  # informational only - never break the download
        logger.debug(f"  stage speed update failed (ignored): {e}")

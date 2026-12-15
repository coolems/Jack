"""generate_image - merge one prep-script progress event into the 'model' stage state."""

import logging
import time as _time

from ._gi_model_bars import (match_known_file, norm_bar_name, pick_current_file,
                             recompute_totals, sweep_ghost_rows, update_stage_speed)

logger = logging.getLogger("COOLEMS.Tools.Generate")




def merge_model_progress(model_state: dict, ev: dict) -> None:
    """Merge one progress event into the 'model' stage dict (in place)."""
    kind = ev.get("type")

    if kind == "manifest":
        # Repo context first: a new manifest = this repo is about to be fetched.
        try:
            idx = int(ev.get("repo_index") or 1)
        except (TypeError, ValueError):
            idx = model_state.get("current_repo")
        if isinstance(ev.get("repo_count"), int) and ev["repo_count"] > 0:
            model_state["repo_count"] = int(ev["repo_count"])

        rows = []
        try:
            for r in (ev.get("files") or []):
                fn = str(r.get("filename") or "").strip()
                sz = int(r.get("size") or 0)
                if fn and sz > 0:
                    rows.append((fn, sz))
        except Exception:
            rows = []

        files = model_state.setdefault("files", {})
        for fn, sz in rows:
            # Row keys are PER-REPO (2026-10-05 audit fix): two repos can ship the SAME
            # relative path (e.g. Qwen base + Edit both carry 'transformer/diffusion_...').
            # A bare-path key would merge repo 2's row into repo 1's - the first repo's done
            # flag/bytes would belong to the wrong file and repo 2's arc would start at a
            # phantom 100%. '<repo>:<path>' keeps every row distinct while the UI-facing
            # 'filename' field stays the bare path.
            key = (f"{idx}:" + fn) if idx is not None else fn
            f = files.setdefault(key, {"filename": fn})
            # One-time migration: pre-per-repo-keys state used the BARE path as key.
            # Fold that legacy row's real progress into this repo-scoped row and drop
            # it - an untagged half-done ghost would pin the UI Current line forever.
            if fn != key and fn in files:
                leg = files[fn]
                for fk in ("downloaded", "size"):
                    fv = leg.get(fk)
                    if isinstance(fv, (int, float)) and fv > int(f.get(fk) or 0):
                        f[fk] = int(fv)
                for fk in ("done", "_seen"):
                    if leg.get(fk):
                        f[fk] = True
                del files[fn]
            # tag the row with its repo - existing rows keep their original tag so a
            # re-emitted manifest never re-homes old rows.
            if "_repo" not in f and idx is not None:
                f["_repo"] = idx
            if sz > int(f.get("size") or 0):
                f["size"] = sz          # manifest size is authoritative; never shrink

        if idx != model_state.get("_arc_repo"):
            # A NEW repo's arc starts here: the live numbers describe THIS repo from now on.
            # Earlier repos' rows keep their done flags and bytes - nothing resets to zero.
            model_state["_arc_repo"] = idx
            model_state["current_repo"] = idx
            # UI-facing alias: the Total line shows "Repo X of Y" from these two keys.
            model_state["repo_index"] = idx
            vals = [v for v in files.values() if v.get("_repo") in (None, idx)]
            model_state["total_size"] = sum(int(v.get("size") or 0) for v in vals)
            # resume: bytes already on disk from a previous attempt are re-claimed here
            model_state["downloaded"] = sum(int(v.get("downloaded") or 0) for v in vals)
            # PER-REPO done count (2026-10-23 audit re-check): files_total is reset to 0 above
            # and refilled by THIS repo's own 'Fetching N files' counter, so files_done must be
            # this repo's arc too - a cumulative count would (a) show 'Files: X of Y done' with
            # the wrong numerator on the UI and (b) trip sweep_ghost_rows' f_done >= f_total
            # trigger instantly, marking every not-yet-downloaded manifest row 100%.
            model_state["files_done"] = sum(1 for v in vals if v.get("done"))
            # per-repo counter arc: reset so the previous repo's N/M cannot leak into
            # this repo's 'Files done' line until its own count event arrives.
            model_state["files_total"] = 0
            model_state.pop("speed_bps", None)
            model_state.pop("eta_sec", None)
            # speed/ETA anchor for THIS repo: wall clock + bytes already on disk (resume
            # counts as the starting floor, so the rate is not inflated by old bytes).
            model_state["_repo_t0"] = _time.time()
            model_state["_t0_bytes"] = int(model_state["downloaded"] or 0)
            model_state["_t0_repo"] = idx
        else:
            # same repo (re-emitted manifest / retry of the same run) - monotonic only
            recompute_totals(model_state)
        return

    if kind == "count":
        # v15: a bool 'done' is NOT the file counter - older running scripts emitted done=True
        # on the count bar's close event and int(True) == 1 clobbered files_done to 1 at run end.
        _cd = ev.get("done")
        if isinstance(_cd, bool):
            _cd = None
        try:
            ft = int(ev.get("total") or 0)
            # per-repo counter - only adopt it for the current repo's rows. files_done is
            # monotonic within a run so an early/stale close event can never push it back.
            if model_state.get("files_total") != ft:
                model_state["files_total"] = ft
            if _cd is not None:
                cd = min(int(_cd), int(model_state.get("files_total") or int(_cd)))
                if cd > int(model_state.get("files_done") or 0):
                    model_state["files_done"] = cd
        except (TypeError, ValueError):
            pass

    downloaded = ev.get("downloaded")
    if not isinstance(downloaded, (int, float)) or downloaded < 0:
        downloaded = None
    size = ev.get("size")
    if not isinstance(size, (int, float)) or size <= 0:
        size = None

    if kind == "file":
        raw_name = str(ev.get("filename") or "file")[:300]
        fname, _exact = match_known_file(model_state, raw_name, size)
        files = model_state.setdefault("files", {})
        f = files.get(fname)
        if f is None:
            # Unknown name (no manifest row matched): create a NEW row only when nothing
            # with the same basename exists in this repo - otherwise we would double-list an
            # already-in-flight file at 0 bytes ("same file again from zero").
            base = norm_bar_name(raw_name).rsplit("/", 1)[-1]  # path part, suffix cut
            alt = None
            if len(base) >= 4:  # repo-scoped rows make short basenames safe to merge on
                hits = []
                for k, v in files.items():
                    if k == fname or v.get("_repo") not in (None, model_state.get("current_repo")):
                        continue
                    kb = (k.split(":", 1)[1] if ":" in k else k).rsplit("/", 1)[-1]
                    # exact basename, or a display variant that CARRIES it on a word
                    # boundary - e.g. the xet suffix cut mid-word at the 300-char cap
                    # ("...model.safetensors: reconstructing" -> base ends with kb).
                    if kb == base or (len(kb) >= 4 and base.endswith(kb)
                                      and not base[-len(kb)-1].isalnum()):
                        hits.append(k)
                if len(hits) == 1:
                    alt = hits[0]
            f = files.setdefault(alt or fname, {"filename": alt or fname})
        if "_repo" not in f and model_state.get("current_repo") is not None:
            f["_repo"] = model_state["current_repo"]

        if size:
            f["size"] = int(max(int(f.get("size") or 0), int(size)))
        if downloaded is not None:
            cap = f.get("size") or downloaded
            # monotonic per row - a re-opened bar (resume) must never push bytes backwards
            new_val = max(0, min(downloaded, cap))
            f["downloaded"] = int(max(int(f.get("downloaded") or 0), new_val))
        speed = ev.get("speed_bps")
        if isinstance(speed, (int, float)) and speed >= 0:
            f["speed_bps"] = round(float(speed), 1)
        eta = ev.get("eta_sec")
        if isinstance(eta, (int, float)):
            f["eta_sec"] = round(max(0.0, float(eta)), 1)

        # v14: this row received a REAL per-file bar event - it is a live download row.
        f["_seen"] = True

        # recency marker for the Current line (global sequence shared by all file rows).
        seq = int(model_state.get("_seq") or 0) + 1
        model_state["_seq"] = seq
        f["_upd"] = seq

        # done flag: ONLY the explicit completion signal counts (close, or the bar's own
        # byte count reaching the total). 2026-10-23: byte arithmetic on downloaded >= size
        # must not complete a row - xet transfer bytes are capped at the file size, so a
        # still-downloading file could otherwise be marked done at "100%" and the Current
        # line would jump to the next file while this one was still on the wire.
        if ev.get("done"):
            f["done"] = True
            # A finished file is exactly its manifest size, whatever the live counters said
            # (xet transfer bytes are compressed/deduplicated and can land below it).
            if f.get("size"):
                f["downloaded"] = max(int(f.get("downloaded") or 0), int(f["size"]))

    # total / phase aggregates - feed stage.downloaded as a floor (rows are the truth).
    if downloaded is not None:
        cur = int(model_state.get("downloaded") or 0)
        if downloaded > cur:
            model_state["downloaded"] = int(downloaded)

    if kind == "phase":
        label = str(ev.get("label") or "")[:200]
        low = label.lower()
        if "complete" in low:
            model_state["phase"] = "finalizing"
        elif "reconstruct" in low:
            model_state["phase"] = "finalizing"
        else:
            model_state["phase"] = model_state.get("phase") or "downloading"

    # Stage-level speed/ETA (Total line) is computed AFTER the totals are summed from the
    # rows - see update_stage_speed below. It is row-driven, not aggregate-bar-driven, so
    # a stream that carries only per-file events still shows live speed (2026-10-23).

    # Per-file rows are the source of truth for bytes + finished count (sequential rework).
    # Sweep FIRST, then sum: a swept (cached/fast) row that never opened a bar now carries
    # its real size, so the Total line lands on 100% instead of stalling mid-repo.
    sweep_ghost_rows(model_state)
    recompute_totals(model_state)
    update_stage_speed(model_state, ev.get("speed_bps"))
    model_state["current_file"] = pick_current_file(model_state)

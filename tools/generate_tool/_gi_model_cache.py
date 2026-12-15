"""generate_image - model cache: prep subprocess, legacy cache move, timeout budget."""

import logging
import os
import shutil
import subprocess
import sys
import time as _time

from ._gi_tiers import QWEN_MODEL_ID, known_model_ids
from ._gi_model_prep import model_prep_script, tool_env
from ._gi_model_bars import parse_model_progress_line, recompute_totals, sweep_ghost_rows
from ._gi_model_merge import merge_model_progress

logger = logging.getLogger("COOLEMS.Tools.Generate")




def migrate_legacy_model_cache(rt: dict) -> None:
    """Move a model cache from the default user HF location into this tool's runtime folder.

    Users who already downloaded here are not made to re-download: it moves once into
    <runtime_dir>/hf_cache. Never touches any OTHER model in the user cache - only this tool's
    own folders. Skipped entirely when the new home already holds ANY known repo (a mid/low
    tier machine may legitimately hold only SANA-Sprint or the FP8 variant). A failed move
    degrades to a fresh resumable download and never blocks generation.
    """
    runtime_dir = rt["runtime_dir"]
    hub_new = os.path.join(runtime_dir, "hf_cache", "hub")
    known = known_model_ids()
    if os.path.isdir(hub_new):
        for model_id in known:
            if os.path.exists(os.path.join(hub_new, f"models--{model_id.replace('/', '--')}")):
                return  # a known repo already lives at the new home

    legacy_hub = os.path.normpath(os.path.join(
        os.environ.get("HF_HOME") or os.path.expanduser("~"), ".cache", "huggingface", "hub"))
    for model_id in known:
        legacy_model_dir = os.path.join(legacy_hub, f"models--{model_id.replace('/', '--')}")
        if not os.path.isdir(legacy_model_dir):
            continue  # nothing to migrate for this repo

        new_model_dir = os.path.join(hub_new, f"models--{model_id.replace('/', '--')}")
        logger.info(f"  Migrating legacy model cache {legacy_model_dir} -> {new_model_dir}")
        try:
            os.makedirs(hub_new, exist_ok=True)
            shutil.move(legacy_model_dir, new_model_dir)
        except Exception as e:
            # Cross-drive or partial-move issues: clean up any half-moved folder so the
            # next call retries from a clean slate; generation falls back to downloading.
            if os.path.isdir(new_model_dir):
                shutil.rmtree(new_model_dir, ignore_errors=True)
            logger.warning(f"  Legacy model cache migration failed ({e}) - "
                           f"a fresh download will be used instead")


def _tb_symbol(name):
    """Resolve a public symbol of tools.tool_bootstrap from this tool's context.

    CLIENT: the loader injects every shared-module public symbol into the tool's exec
    globals, so the bare name is found via globals(). LOCAL DEV: no injection happens
    fall back to sys.modules (already imported by an earlier tool) or a real package
    import of tools.tool_bootstrap. The function-call form below keeps this invisible
    to the client source transform, which only rewrites import STATEMENTS. Progress is
    INFORMATIONAL ONLY - any failure degrades to 'no progress shown', never breaks setup.
    """
    try:
        val = globals().get(name)  # noqa: B009 - injected shared symbol on the CLIENT
        if val is not None and name != "globals":
            return val
        mod = sys.modules.get("tools.tool_bootstrap")
        if mod is not None:
            return getattr(mod, name, None)
        import importlib  # local dev only (client transform leaves this untouched)
        mod = importlib.import_module("tools.tool_bootstrap")
        return getattr(mod, name, None)
    except Exception as e:
        logger.debug(f"  tool_bootstrap symbol '{name}' unavailable ({e})")
        return None


def _setup_progress(rt: dict):
    """The shared SetupProgress writer for this runtime (None if unavailable).

    Resolves the class through _tb_symbol() so progress works both on the CLIENT
    (injected exec globals) and in local dev (real package import). Progress is
    INFORMATIONAL ONLY - any failure degrades to 'no progress shown', never breaks setup.
    """
    try:
        sp_cls = _tb_symbol("SetupProgress")
        if sp_cls is None:
            logger.debug("  setup progress unavailable - continuing without it")
            return None
        return sp_cls(rt["runtime_dir"])
    except Exception as e:
        logger.debug(f"  setup progress unavailable ({e}) - continuing without it")
        return None


def ensure_model_cached(rt: dict, model_ids=None) -> bool:
    """Prepare the HF model cache(s) BEFORE the generation subprocess starts
    *model_ids* may be a single id or a LIST - every repo is downloaded in ONE prep-script
    run with SEQUENTIAL per-file downloads (max_workers=1) and ONE shared progress state, so
    the UI shows continuous statistics from the first file of the first repo to the last
    file of the last repo - no restart at zero between repos.
    """
    ids = ([str(m) for m in model_ids if str(m)] if isinstance(model_ids, (list, tuple))
           else [str(model_ids)] if model_ids else None)
    if ids:
        ids = [m for m in ids if not os.path.isdir(m)]
        if not ids:
            logger.info("  Model pre-flight skipped: the configured model is a local folder")
            return True
    migrate_legacy_model_cache(rt)
    cmd = [rt["python_exe"], "-c", model_prep_script(ids or [QWEN_MODEL_ID])]

    progress = _setup_progress(rt)
    # current_file starts as an explicit None - the manifest branch returns early
    # without touching it, and a missing key would make the UI's pickKey undefined.
    model_state: dict = {"status": "running", "current_file": None}
    stage_started = [False]  # lazy write - see the LAZY STAGE note in this docstring

    def _reclaim_previous() -> None:
        """Re-adopt the previous attempt's file rows ONCE, before any merge.

        NO progress.reset() anywhere - a fresh generation is claimed by the
        SetupProgress constructor itself (it bumps the file's generation once per run), and
        this makes resume visible from second 0: rows with real bytes (_seen) are copied
        into the fresh state by stable row key, so when the first manifest event merges,
        its arc sums already include "X GB on disk" and done flags - finished files cannot
        look like they restarted at zero. A fresh machine has no previous rows: no-op.
        """
        if progress is None or prev_state[0] is not None:
            return
        try:
            prev = progress.stage("model") or {}
        except Exception:
            prev = {}
        if not isinstance(prev, dict):
            return
        # NOTE (2026-10-23 audit fix): only FILE ROWS are carried over - never the stage-level
        # counters (total_size/downloaded/repo_index/repo_count). Those describe the PREVIOUS
        # attempt's repo arc; copying them made a mid-repo-2 retry show "60 GB / 40 GB" (>100%)
        # when repo 2's manifest reset total_size to its own arc. Row bytes are re-summed by each
        # repo's manifest branch instead (rows carry their _repo tags), so resume is still visible
        # from second 0 and the live numbers always describe exactly ONE repo.
        pf = prev.get("files")
        if isinstance(pf, dict):
            files = model_state.setdefault("files", {})
            for key, pv in pf.items():
                if not isinstance(pv, dict):
                    continue
                # 2026-11-15 audit: carry a row when it has REAL bytes on disk OR was seen.
                # _seen alone is NOT sufficient - an interrupted run (timeout/kill) can leave
                # rows with downloaded > 0 whose last event never set the flag, and dropping
                # them made the next attempt's resume floor start at zero again ("the download
                # keeps looking into older files" while its own arc restarts from nothing).
                _has_bytes = int(pv.get("downloaded") or 0) > 0
                if not (pv.get("_seen") or _has_bytes):
                    continue  # manifest-only rows have no real progress to carry
                # filename must stay the BARE path - the row key is '<repo>:<path>', and a
                # prefixed name would leak into the UI Current line on retry (2026-10-23 audit).
                bare = str(key).split(":", 1)[1] if ":" in str(key) else str(key)
                target = files.setdefault(str(key), {"filename": bare})
                for fk in ("downloaded", "size"):
                    fv = pv.get(fk)
                    if isinstance(fv, (int, float)) and fv > int(target.get(fk) or 0):
                        target[fk] = int(fv)
                for fk in ("done", "_seen"):
                    if pv.get(fk) or (fk == "_seen" and _has_bytes):
                        target[fk] = True  # a row with real bytes DID download - it is live data, not a ghost
                # 2026-11-15 fix: never carry the dead attempt's live speed/ETA into a
                # reclaimed row - those numbers belonged to a finished/killed download and
                # would be shown as if the old file were still downloading.
                for fk in ("speed_bps", "eta_sec"):
                    target.pop(fk, None)
                # carry the repo tag (2026-10-23 audit fix): an untagged row is treated as
                # CURRENT-repo by _repo_rows(), so on a retry every reclaimed row would be
                # counted into this run's first arc - including rows of OTHER repos.
                if pv.get("_repo") is not None:
                    target["_repo"] = pv["_repo"]

    prev_state = [None]  # set on first read so the re-claim runs exactly once

    def _write_model_stage() -> None:
        """Persist the model stage on the first real event (lazy stage row)."""
        if progress is None or stage_started[0]:
            return
        stage_started[0] = True
        try:
            if prev_state[0] is None:  # defensive - _on_line already re-claims first
                _reclaim_previous()
                prev_state[0] = True
            progress.set_stage("model", **model_state)
        except Exception:
            pass

    last_write = [0.0]

    def _on_line(line: str):
        ev, _contract = parse_model_progress_line(line)
        if not ev or progress is None:
            return
        try:
            # Re-claim the previous attempt's rows ONCE, before ANY merge - the first
            # manifest event must already see "X GB on disk" in its arc sums.
            if prev_state[0] is None:
                _reclaim_previous()
                prev_state[0] = True
            merge_model_progress(model_state, ev)
            # First REAL event = the pre-flight genuinely has work to do (a manifest with
            # files to fetch / a download bar). Only NOW does the model stage appear in
            # .setup_progress.json - a fully-cached run emits no events and shows nothing.
            _write_model_stage()
            now = _time.time()
            if now - last_write[0] > 0.5:   # throttle: ~2 writes/second max
                last_write[0] = now
                progress.set_stage("model", **model_state)
        except Exception as e:  # informational only - never break the download
            logger.debug(f"  model progress update failed (ignored): {e}")

    try:
        # Resolve the shared streaming runner the same way every other tool_bootstrap
        # symbol is resolved: injected exec global on the CLIENT, real package import in
        # local dev. A bare call to run_streaming() is a NameError outside the CLIENT
        # (2026-10-23: the model pre-flight could never run in local dev because of it).
        stream_fn = globals().get("run_streaming") or _tb_symbol("run_streaming")  # noqa: B009
        if stream_fn is None:
            logger.warning("  Model pre-flight skipped: run_streaming is unavailable")
            return False
        rc, out_lines, err_text = stream_fn(cmd, timeout=bootstrap_timeout(),
                                            env=tool_env(rt), on_line=_on_line)
    except subprocess.TimeoutExpired:
        if progress is not None and stage_started[0]:
            model_state["status"] = "error"
            model_state["detail"] = f"timed out after {bootstrap_timeout()}s (partial download resumes)"
            # 2026-11-15 fix: clear the LIVE pointers - a dead attempt must not leave its
            # last in-flight file named as 'current' with stale speed/ETA. Otherwise the
            # next run's _reclaim_previous() re-adopts that row and the UI Current line
            # keeps showing the OLD file from the previous attempt ("looking into older
            # files") while the real download resumes elsewhere on disk.
            model_state["current_file"] = None
            model_state.pop("speed_bps", None)
            model_state.pop("eta_sec", None)
            try:
                progress.set_stage("model", **model_state)
            except Exception:
                pass
        logger.warning(
            f"  Model pre-flight timed out after {bootstrap_timeout()} s - the worker "
            f"will retry with its own (larger) budget; partial downloads resume."
        )
        return False

    out = "\n".join(out_lines).strip()
    if rc == 0 and "MODEL_READY" in out:
        logger.info(f"  Model cache ready ({out.splitlines()[-1]})")
        if progress is not None and stage_started[0]:
            # Final reconciliation: MODEL_READY means snapshot_download returned for every
            # requested repo - any row that never opened a bar (cached/fast file) is done.
            try:
                sweep_ghost_rows(model_state, final=True)
                recompute_totals(model_state)  # swept rows now hold their real sizes
                model_state["current_file"] = None
            except Exception:
                pass  # informational only - the state file keeps whatever it has
            model_state["status"] = "done"
            try:
                progress.set_stage("model", **model_state)
            except Exception:
                pass
        # stage_started[0] is False here when the cache was already complete: no events,
        # no row written - the UI never shows a 'Downloading model files' section for it.
        return True

    detail = ((out + "\n" + (err_text or "")).strip()).splitlines()
    tail = detail[-1][:400] if detail else f"exit code {rc}"
    logger.warning(f"  Model pre-flight incomplete ({tail}) - the worker will attempt "
                   f"a download inside its own subprocess budget")
    if progress is not None and stage_started[0]:
        model_state["status"] = "error"
        model_state["detail"] = tail[:300]
        # 2026-11-15 fix: same as the timeout path - a failed attempt must not leave its
        # last in-flight file named 'current' with stale speed/ETA for the next run to
        # re-adopt (UI kept showing an old file from a previous attempt).
        model_state["current_file"] = None
        model_state.pop("speed_bps", None)
        model_state.pop("eta_sec", None)
        try:
            progress.set_stage("model", **model_state)
        except Exception:
            pass
    return False


def bootstrap_timeout() -> int:
    """First-run setup budget from the SERVER-shipped constant (injected global).

    Falls back to the same 3 h value as config.TOOLS_BOOTSTRAP_TIMEOUT_SEC: a fresh
    high-tier machine must pull BOTH Qwen repos (~40 GB each), so a 40-minute budget
    would abort a download that is working perfectly.
    """
    v = globals().get("TOOLS_BOOTSTRAP_TIMEOUT_SEC")  # noqa: B009
    if isinstance(v, int) and v > 0:
        return v
    return 10800

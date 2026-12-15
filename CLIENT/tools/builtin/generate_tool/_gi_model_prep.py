"""generate_image - model-cache prep: per-file progress patch, script builder, subprocess env."""

import logging
import os

from ._gi_progress_source import PROGRESS_TQDM_SOURCE
from ._gi_tiers import QWEN_MODEL_ID

logger = logging.getLogger("COOLEMS.Tools.Generate")



# ---------------------------------------------------------------------------

# PER-FILE PROGRESS PATCH (v13, 2026-09-21) - why this exists:

# huggingface_hub 1.x snapshot_download does NOT pass the caller's tqdm_class to the
# per-file downloads: _inner_hf_hub_download() hardcodes its private _AggregatedTqdm
# fake (verified in v1.32.0 source; the docstring says 'the tqdm_class is not passed
# to each individual download'). Without this patch our ProgressTqdm only ever sees
# the three snapshot-level aggregate bars, so per-file rows in .setup_progress.json
# would stay at 0 bytes while the totals move - exactly the frozen 'Current' line the
# UI showed. The patch re-points hf_hub_download's tqdm_class kwarg to our factory for
# the duration of the pre-flight script, so BOTH download paths emit real per-file
# bars: http_get (desc = file name) and xet_get ('<name>: reconstructing file'). It is
# a thin wrapper that touches NOTHING else - args, return value and exceptions pass
# through untouched; it is idempotent (_pf_wrapped flag), version-tolerant (any failure
# leaves hf unpatched and the aggregate-only fallback keeps working) and runs only in
# this short-lived pre-flight process. Informational only: a patching failure can never
# break the download.

PER_FILE_PATCH_SOURCE = r"""import huggingface_hub as _hf
try:
    import huggingface_hub._snapshot_download as _sdmod
except Exception:
    _sdmod = None


def _pf_install():
    global _sdmod
    if _sdmod is None or getattr(_sdmod.hf_hub_download, '_pf_wrapped', False):
        return  # module missing (very old hf) or already patched - idempotent
    orig = _sdmod.hf_hub_download

    def wrapper(*args, **kwargs):
        try:
            # hf's xet bar is described with incomplete_path.name = the BASENAME only
            # ('config.json'), which is ambiguous across text_encoder/ transformer/ vae/
            # and can be matched to the wrong manifest row. The full repo path is right
            # here in the call - hand it to the bar so the UI shows (and the merge
            # matches) 'vae/config.json'.
            filename = kwargs.get('filename')
            if filename is None and len(args) > 1:
                filename = args[1]
            kwargs['tqdm_class'] = _progress_tqdm(filename)
        except Exception:
            pass  # progress is informational only - never break the download
        return orig(*args, **kwargs)

    wrapper._pf_wrapped = True
    _sdmod.hf_hub_download = wrapper


_pf_install()
"""


def model_prep_script(model_ids=None) -> str:

        """Online: snapshot_download verifies/completes each HF cache (resumable - a killed
        download continues where it left off). Offline or HF unreachable: falls back to a
        local-only check so an ALREADY-COMPLETE cache keeps working without network; only
        'incomplete cache + no network' fails that model. Prints one line per model and
        exits 2 when ANY requested model is unavailable (the caller treats this as a warning
        - the worker has its own download budget, see ensure_model_cached).
        """

        ids = [str(m) for m in (model_ids or [QWEN_MODEL_ID]) if str(m)]

        return (

            PROGRESS_TQDM_SOURCE +

            # v13: re-point hf's per-file download bars at our factory BEFORE any
            # snapshot_download runs (hf 1.x hardcodes its private fake class there).
            PER_FILE_PATCH_SOURCE +

            "models = " + repr(ids) + "\n"

            "ignore = {}\n"

            # Manifest pre-fetch (v12): the true file list + sizes BEFORE the download starts,

            # so the UI 'Total' line has a real denominator from second 0. One cheap API call

            # per repo; any failure is ignored (progress simply falls back to bar aggregates).

            "import fnmatch as _fnmatch\n"

            "_manifests = {}\n"

            "def _emit_manifest(mid, pats):\n"

            "    try:\n"

            "        from huggingface_hub import HfApi\n"

            "        files = []\n"

            "        for e in HfApi().list_repo_tree(mid, recursive=True):\n"

            "            if not hasattr(e, 'size'):\n"

            "                continue  # folders carry no size - only RepoFile entries count\n"

            "            p = str(getattr(e, 'path', '') or '')\n"

            "            if any(_fnmatch.fnmatch(p, pat) for pat in (pats or [])):\n"

            "                continue  # mirror snapshot_download's ignore_patterns exactly\n"

            "            files.append({'filename': p, 'size': int(e.size)})\n"

            "        _manifests[mid] = files\n"

            "    except Exception:\n"

            "        pass\n"

            "# v13: per-file progress - route hf's per-file download bars to our factory.\n"

            "try:\n"

            "    _pf_install()\n"

            "except Exception:\n"

            "    pass  # aggregate-only fallback keeps working; never break the download\n"

            "failed = []\n"

            "try:\n"

            "    from huggingface_hub import snapshot_download\n"

            "except Exception as exc:\n"

            "    print('MODEL_NOT_READY: ' + str(exc)[:400], flush=True)\n"

            "    _sys.exit(2)\n"

            "for i, model_id in enumerate(models):\n"

            "    try:\n"

            "        ig = ignore.get(model_id)\n"

            "        _emit_manifest(model_id, ig)\n"

            "        mfiles = _manifests.get(model_id) or []\n"

            "        if mfiles:\n"

            "            print(_json.dumps({'type': 'manifest', 'repo_index': i + 1, 'repo_count': len(models), 'files': mfiles}), flush=True)\n"

            "        try:\n"

            # SEQUENTIAL DOWNLOAD (2026-10-05): max_workers=1 - exactly ONE file in flight at a time.
            # The UI shows one stable per-file row with live bytes/speed/ETA from the first
            # download to the last; parallel bars interleaved and re-opened rows, which is
            # what produced the "file in progress -> same file again from zero" display.
            # Resume is unaffected (HF .incomplete + Range still apply).

            "            path = snapshot_download(model_id, ignore_patterns=ig, max_workers=1, tqdm_class=_progress_tqdm())\n"

            "        except TypeError:\n"

            # Older huggingface_hub may reject one of the kwargs - degrade gracefully.

            "            try:\n"

            "                path = snapshot_download(model_id, ignore_patterns=ig, max_workers=1)\n"

            "            except TypeError:\n"

            "                path = snapshot_download(model_id, ignore_patterns=ig)\n"

            "        except Exception:\n"

            "            # Offline or HF unreachable: trust a complete local cache.\n"

            "            path = snapshot_download(model_id, local_files_only=True, ignore_patterns=ig)\n"

            "        print('MODEL_READY: ' + model_id + ': ' + str(path), flush=True)\n"

            "    except Exception as exc:\n"

            "        failed.append(str(exc)[:300])\n"

            "if failed:\n"

            "    print('MODEL_NOT_READY: ' + '; '.join(failed), flush=True)\n"

            "    _sys.exit(2)\n"

        )


# ---------------------------------------------------------------------------
# Tool-local model cache (2026-09-12): EVERY file this tool needs lives inside its
# own runtime folder - <runtime_dir>/hf_cache holds the Hugging Face weights, next
# to venv/ and the worker script. One folder = see it / delete it. The same
# convention applies to every future self-unpacking tool (see tool_bootstrap.py).
# ---------------------------------------------------------------------------

def tool_env(rt: dict) -> dict:
    """Environment for this tool's subprocesses: HF_HOME inside the runtime dir.

    huggingface_hub honors HF_HOME, so snapshot_download / from_pretrained store and
    read all model files under <runtime_dir>/hf_cache instead of the user's default
    %USERPROFILE%\\.cache\\huggingface. The venv is unaffected (its interpreter path
    was created by the bootstrap independently of any cache location).
    """
    env = dict(os.environ)
    env["HF_HOME"] = os.path.join(rt["runtime_dir"], "hf_cache")
    return env

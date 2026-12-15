"""Health check and model listing for llama.cpp provider.

Uses the shared sync HTTP session from the http_client module instead of bare
requests.get(), which enables TCP connection pooling across all health checks.
"""


import os


import glob



import time


import asyncio


import logging



import httpx


from typing import List, Tuple, Dict, Optional









from .model_utils import _is_mmproj_file, normalize_model_name
from .http_client import get_async_client





logger = logging.getLogger("COOLEMS.Provider.Llama.Health")








    

# _resolve_server_root imported from .path_utils (single source of truth)

def _get_all_model_folders() -> list:
    """Local model scan dirs.

    Profiles authorize by filename, so the scan path lives in path_utils:
    providers/llama/models (flat + one subfolder deep), config.LLAMA_MODEL_DIRS and the
    folder of the persisted .last_model_loaded.json.
    """
    from .path_utils import _get_model_scan_dirs
    return _get_model_scan_dirs()


def health_loading_reason(data) -> str:
    """Reason text when a 200 /health body says the model is NOT loaded, else ''.

    Basalt answers /health with 200 while a model loads:
    {"status": "ok", "loaded": false, "loading": true, "percent": 42}.
    That is not ready: requests sent during a load get 503 and the node must stay out of
    routing until "loaded" is true. llama.cpp /health sends {"status": "ok"} with no
    "loaded" key, which is why only an explicit loaded=false counts here.
    """
    if not isinstance(data, dict) or data.get("loaded") is not False:
        return ""
    pct = data.get("percent")
    pct_txt = f" {pct:.0f}%" if isinstance(pct, (int, float)) and not isinstance(pct, bool) else ""
    return f"model loading{pct_txt} (loaded=false)"


class HealthChecker:


    """Caches health state and model list for a llama.cpp-shaped endpoint.

    label names the engine in probe results: the llama path keeps "llama.cpp", a
    Strata endpoint is described as "Strata". An endpoint that is not up is an
    ordinary "not available" answer (the fleet serves from whichever provider IS
    up - llama nodes, Strata, DeepSeek/OpenAI), so probes never log at error level.
    """





    def __init__(self, api_url: str, check_interval: float, headers: Optional[dict] = None,
                 label: str = "llama.cpp"):


        self._api_url = api_url


        self._check_interval = check_interval


        # (2026-11 strata) Optional per-request headers (Bearer auth for a Strata
        # endpoint). None keeps the llama.cpp probes exactly as before.
        self._headers = headers

        # (2026-11 strata) Engine name used in probe messages.
        self._label = label


        self._is_healthy = True


        self._last_check = 0


        self._available_models: List[str] = []





    async def health_check(self, force: bool = False) -> Tuple[bool, str, List[str]]:
            """Is this endpoint serving? Returns (healthy, reason, models).

            A down endpoint is a NORMAL state (providers start from their own launchers and
            the fleet routes to whatever is up), so every failure branch answers quietly at
            debug level - no error is raised and nothing is logged as an error.

            A sync requests.Session probe would freeze the event loop for up to
            HEALTH_CHECK_TIMEOUT per call, so this uses the shared httpx.AsyncClient pool
            and awaits on the caller's loop.
            """
            current_time = time.time()
            if not force and self._is_healthy and (current_time - self._last_check) < self._check_interval:
                return True, "", self._available_models

            client = await get_async_client()
            try:
                resp = await client.get(f"{self._api_url}/health", headers=self._headers)
                if resp.status_code == 200:
                    # 200 with loaded=false (Basalt while a model loads) is NOT ready.
                    try:
                        loading = health_loading_reason(resp.json())
                    except Exception:
                        loading = ""
                    if loading:
                        self._is_healthy = False
                        error_msg = f"{self._label} {loading}"
                        logger.debug("%s (%s)", error_msg, self._api_url)
                        return False, error_msg, []
                    try:
                        models_resp = await client.get(f"{self._api_url}/v1/models", headers=self._headers)
                        models_data = models_resp.json().get("data", [])
                        models = [m.get("id", "") for m in models_data]
                    except Exception:
                        models = []

                    self._is_healthy = True
                    self._last_check = current_time
                    self._available_models = models
                    logger.info(f"{self._label} is healthy. Available models: {models}")
                    return True, "", models
                else:
                    error_msg = f"{self._label} answered HTTP {resp.status_code}"
                    self._is_healthy = False
                    logger.debug("%s (%s)", error_msg, self._api_url)
                    return False, error_msg, []
            except httpx.ConnectError:
                error_msg = f"{self._label} is not available"
                self._is_healthy = False
                logger.debug("%s - nothing listening on %s", error_msg, self._api_url)
                return False, error_msg, []
            except httpx.TimeoutException:
                error_msg = f"{self._label} is not responding (timeout)"
                self._is_healthy = False
                logger.debug("%s - %s", error_msg, self._api_url)
                return False, error_msg, []
            except Exception as e:
                error_msg = f"{self._label} probe failed: {e}"
                self._is_healthy = False
                logger.debug("%s - %s", error_msg, self._api_url)
                return False, error_msg, []


    async def get_models_list(self, probe_loaded: bool = True) -> List[Dict]:
            """Fetch available models - returns ALL .gguf files from disk EXCEPT mmproj/OCR projector files.

            Each dict has:
              - name: the model filename (used as model id)
              - size: file size in bytes
              - on_disk: True (always, since we scan the disk)
              - loaded: True if this model is currently loaded in the server

            The .gguf glob/scan is blocking filesystem work, so it
            runs off-loop via asyncio.to_thread; the /v1/models probe uses the shared httpx pool.

            *probe_loaded=False* skips that /v1/models round trip: it exists only to fill the
            per-file "loaded" flag, which the fleet catalog derives from registry health
            instead. A down node answers nothing and costs its full connect timeout, and the
            catalog is rebuilt far too often to pay it (2026-12: the auth handshake waited
            2.4 s on exactly this probe).
            """
            disk_models = await asyncio.to_thread(self._get_disk_models)
            if not probe_loaded:
                for dm in disk_models:
                    dm["loaded"] = False
                return disk_models

            # Also check what's currently loaded (async pooled client - no loop freeze)
            loaded_ids_normalized = set()
            try:
                client = await get_async_client()
                resp = await client.get(f"{self._api_url}/v1/models", headers=self._headers)
                models_data = resp.json().get("data", [])
                for m in models_data:
                    raw_id = m.get("id", "")
                    loaded_ids_normalized.add(normalize_model_name(raw_id))
                logger.info(f"[HEALTH] Loaded model IDs (normalized): {loaded_ids_normalized}")
            except Exception as e:
                logger.debug(f"[HEALTH] Could not fetch loaded models: {e}")

            for dm in disk_models:
                dm_norm = normalize_model_name(dm["name"])
                dm["loaded"] = dm_norm in loaded_ids_normalized

            return disk_models


    def _get_disk_models(self) -> List[Dict]:
        """Scan local model directories for .gguf files (flat + one subfolder deep).

        path_utils owns the scan path. Entries are deduplicated by filename and
        mmproj/projector files are skipped. The "folder" field is kept for display.
        """
        all_folders = _get_all_model_folders()
        seen_names = set()
        models = []
        for folder in all_folders:
            if not os.path.isdir(folder):
                continue
            for pattern in ("*.gguf", os.path.join("*", "*.gguf")):
                for fpath in sorted(glob.glob(os.path.join(folder, pattern))):
                    fname = os.path.basename(fpath)
                    if _is_mmproj_file(fname):
                        logger.debug("Skipping mmproj file: %s", fname)
                        continue
                    if fname in seen_names:
                        logger.debug("Skipping duplicate model: %s (already found)", fname)
                        continue
                    try:
                        fsize = os.path.getsize(fpath)
                    except OSError:
                        fsize = 0
                    seen_names.add(fname)
                    models.append({
                        "name": fname,
                        "folder": os.path.basename(os.path.abspath(folder)),
                        "size": fsize,
                        "on_disk": True,
                    })
        # DEBUG: the model catalog calls this on every rebuild; the count is not news.
        logger.debug("Found %d .gguf model(s) on disk across %d folder(s)",
                     len(models), len(all_folders))
        return models

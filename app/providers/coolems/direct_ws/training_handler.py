"""Training request handler (SERVER side): route training over the EXISTING WebSocket.

The training subsystem (``utils.training``) used to expose its own HTTP port. Firewalls
block that port, so training traffic now rides the SAME authenticated WS link the client
already holds for chat/tools/OCR. Two shapes, mirroring the OCR file-provisioning split:

  * control - one request frame -> one response frame (GPU status, jobs, presets, ...);
  * file   - large payloads stream in base64 chunk frames on that same socket.

Wire format (text frames, JSON - same as every other COOLEMS message):

  control:
    CLIENT -> {"type":"training_request","action":<name>,"params":{...},"req_id"?}
    SERVER -> {"type":"training_response","req_id"?,"result":{...}}    or
              {"type":"training_response","req_id"?,"error":"..."}

  download (SERVER -> CLIENT):
    CLIENT -> {"type":"training_download","folder":"...","filename":"...",
               "offset"?,"limit"?,"req_id"?}       (offset/limit = byte slice for HTTP Range)
    SERVER -> {"type":"training_download_begin","req_id"?,"filename","total_size","file_size"}
    SERVER -> {"type":"training_chunk","req_id"?,"data"(b64)}   xN
    SERVER -> {"type":"training_download_end","req_id"?}
              (or {"type":"training_error","req_id"?,"message"} on failure)

  upload (CLIENT -> SERVER):
    CLIENT -> {"type":"training_upload_begin","filename","total_size","req_id"?}
    CLIENT -> {"type":"training_chunk","req_id"?,"data"(b64)}   xN
    CLIENT -> {"type":"training_upload_end","req_id"?}
    SERVER -> {"type":"training_upload_done","req_id"?,"path","size"}
              (or {"type":"training_error","req_id"?,"message"} on failure)

Every handler runs AFTER auth (direct: inside the authenticated loop; relay: after the
relayed client's profile is resolved), so training is no longer an unauthenticated port.
"""

import asyncio
import tempfile
import base64
import json
import logging
import os

logger = logging.getLogger("COOLEMS.Provider.CoolemsServer.Training")

# Raw bytes per frame; base64 grows it ~4/3, still far under the 10 MiB WS message cap.
CHUNK_BYTES = 2 * 1024 * 1024
# A multi-GB model can take minutes; each FRAME must not.
UPLOAD_ACK_TIMEOUT = 300


async def _safe_send(ws, payload: dict) -> bool:
    try:
        await ws.send(json.dumps(payload))
        return True
    except Exception as e:
        logger.warning("[Training] link lost sending %s: %s", payload.get("type"), e)
        return False


def _reply(msg: dict, result=None, error=None, status=None) -> dict:
    payload = {"type": "training_response"}
    if msg.get("req_id") is not None:
        payload["req_id"] = msg["req_id"]
    if error is not None:
        payload["error"] = str(error)
        if status is not None:
            payload["status"] = int(status)
    else:
        payload["result"] = result
    return payload


# --- control actions ---------------------------------------------------------

def _run_action(action: str, params: dict):
    """Execute one training control action against utils.training and return its result."""
    from utils.training import gpu as _gpu
    from utils.training import runtime as _runtime
    from utils.training.manager import get_manager
    from utils.training.presets import list_presets
    from utils.training.methods import list_methods
    from utils.training.storage import (
        list_folder_files, list_datasets, dataset_stats, list_tree, make_folder,
        delete_entry, rename_entry, move_entry, move_entries, media_overview,
    )

    params = params or {}
    action = (action or "").strip()

    if action == "health":
        status = _runtime.status()
        # Detection: the panel polls health, so this is where a missing training venv
        # gets noticed and its one-time background build kicks off (idempotent).
        _runtime.maybe_autostart(status.get("missing"))
        return {
            "status": "ok",
            "training": status,
            "gpu": _gpu.get_gpu_status(),
        }
    if action == "gpu":
        return _gpu.get_gpu_status()
    if action == "runtime_status":
        return _runtime.status()
    if action == "runtime_setup":
        # Manual "Install now" from the panel (also used to retry after a failure).
        return _runtime.ensure_setup(auto=False)
    if action == "gpu_check":
        return _gpu.gpu_gate(params.get("config") or {})
    if action == "presets":
        return {"presets": list_presets()}
    if action == "methods":
        return {"methods": list_methods()}
    if action == "datasets_list":
        return {"datasets": list_datasets()}
    if action == "dataset_stats":
        return dataset_stats(params.get("path", ""))
    if action == "jobs_list":
        return {"jobs": get_manager().list_jobs()}
    if action == "jobs_start":
        kind = params.get("kind", "train")
        config = params.get("config") or {}
        try:
            job_id = get_manager().start_job(kind, config)
        except ValueError as e:
            return {"_error": str(e), "status": 409}
        return {"job_id": job_id}
    if action == "jobs_get":
        job = get_manager().get_job(params.get("job_id", ""))
        if job.get("state") == "missing":
            return {"_error": "Job not found", "status": 404}
        return job
    if action == "jobs_stop":
        try:
            return get_manager().stop_job(params.get("job_id", ""))
        except Exception as e:
            return {"_error": str(e), "status": 404}
    if action == "jobs_delete":
        try:
            return get_manager().delete_job(params.get("job_id", ""))
        except ValueError as e:
            return {"_error": str(e), "status": 409}
    if action == "jobs_events":
        return get_manager().get_events(
            params.get("job_id", ""),
            after=int(params.get("after", 0) or 0),
            limit=params.get("limit"),
        )
    if action == "jobs_log":
        try:
            return get_manager().get_log(params.get("job_id", ""), tail=params.get("tail"))
        except (ValueError, TypeError) as e:
            return {"_error": str(e) or "Job not found", "status": 404}
    if action == "jobs_result":
        from utils.training.jobs import job_dir
        import json as _json
        job_id = params.get("job_id", "")
        try:
            path = os.path.join(job_dir(job_id), "results.json")
        except ValueError:
            return {"_error": "Invalid job ID", "status": 404}
        if not os.path.isfile(path):
            return {"_error": "No results yet", "status": 404}
        try:
            with open(path, "r", encoding="utf-8") as f:
                return {"results": _json.load(f)}
        except (OSError, _json.JSONDecodeError):
            return {"_error": "Could not read results", "status": 500}
    if action == "files_list":
        return {"folder": params.get("folder", ""), "files": list_folder_files(params.get("folder", ""))}
    if action == "tree_list":
        tree = list_tree(params.get("path", "") or "")
        if tree is None:
            return {"_error": "Folder not found", "status": 404}
        return tree
    if action == "tree_mkdir":
        try:
            return {"path": make_folder(params.get("path", "") or "")}
        except ValueError as e:
            return {"_error": str(e), "status": 400}
    if action == "tree_delete":
        try:
            return delete_entry(params.get("path", "") or "")
        except ValueError as e:
            return {"_error": str(e), "status": 400}
    if action == "tree_rename":
        try:
            return rename_entry(params.get("path", "") or "", params.get("new_name", "") or "")
        except ValueError as e:
            return {"_error": str(e), "status": 400}
    if action == "tree_move":
        try:
            return move_entry(params.get("path", "") or "", params.get("dest_folder", "") or "")
        except ValueError as e:
            return {"_error": str(e), "status": 400}
    if action == "tree_move_many":
        try:
            return move_entries(params.get("paths") or [], params.get("dest_folder", "") or "")
        except ValueError as e:
            return {"_error": str(e), "status": 400}
    if action == "tree_media":
        return media_overview()

    return {"_error": f"Unknown training action '{action}'", "status": 400}


async def _handle_training_request(ws, msg, user_info=None):
    """One control request -> one response frame (gpu, jobs, presets, files, ...)."""
    if not user_info or user_info.get("role") != "admin":
        await _safe_send(ws, _reply(msg, error="Training requires an administrator profile", status=403))
        return

    action, params = msg.get("action", ""), msg.get("params", {}) or {}
    try:
        if not isinstance(action, str) or not isinstance(params, dict):
            raise ValueError("Invalid training request")
        # Every control action does disk or subprocess I/O (probe_missing, dataset row
        # counts, events.jsonl reads, job spawns) and none of it is awaitable, so run it
        # in a worker thread to keep the SERVER event loop (streaming chat) responsive.
        result = await asyncio.to_thread(_run_action, action, params)
    except (ValueError, TypeError, AttributeError) as exc:
        result = {"_error": str(exc), "status": 400}
    except Exception:
        logger.exception("Training action %s failed", action)
        result = {"_error": "Training action failed; see server log", "status": 500}
    # Protocol errors use the reserved "_error" key. A job status dict legitimately has an
    # "error" field (a failed job's reason), so keying on "error" here would turn a
    # successful jobs_get of a failed job into a 400 and drop its config/events/output_dir.
    if isinstance(result, dict) and result.get("_error"):
        await _safe_send(ws, _reply(msg, error=result["_error"], status=result.get("status")))
        return
    await _safe_send(ws, _reply(msg, result=result))


# --- file download (SERVER -> CLIENT) ----------------------------------------

async def _handle_training_download(ws, msg, user_info=None):
    """Stream one training-roots file back in base64 chunk frames."""
    if not user_info or user_info.get("role") != "admin":
        await _safe_send(ws, {"type": "training_error", "req_id": msg.get("req_id"),
                              "message": "Training requires an administrator profile"})
        return

    from utils.training.storage import resolve_download_path

    path = resolve_download_path(msg.get("folder", ""), msg.get("filename", ""))
    if path is None or not os.path.isfile(path):
        await _safe_send(ws, {"type": "training_error", "req_id": msg.get("req_id"),
                              "message": "File not found"})
        return

    filename = os.path.basename(path)
    size = os.path.getsize(path)
    try:
        offset = int(msg.get("offset") or 0)
        limit = msg.get("limit")
        limit = int(limit) if limit is not None else None
    except (TypeError, ValueError):
        await _safe_send(ws, {"type": "training_error", "req_id": msg.get("req_id"),
                              "message": "Invalid byte range"})
        return
    if offset < 0 or offset > size or (limit is not None and limit < 0):
        await _safe_send(ws, {"type": "training_error", "req_id": msg.get("req_id"),
                              "message": "Range not satisfiable"})
        return
    remaining = (size - offset) if limit is None else min(limit, size - offset)
    if not await _safe_send(ws, {"type": "training_download_begin", "req_id": msg.get("req_id"),
                                 "filename": filename, "total_size": remaining, "file_size": size}):
        return
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            while remaining > 0:
                chunk = f.read(min(CHUNK_BYTES, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                if not await _safe_send(ws, {"type": "training_chunk", "req_id": msg.get("req_id"),
                                             "data": base64.b64encode(chunk).decode("ascii")}):
                    return
    except OSError as e:
        await _safe_send(ws, {"type": "training_error", "req_id": msg.get("req_id"), "message": str(e)})
        return
    await _safe_send(ws, {"type": "training_download_end", "req_id": msg.get("req_id")})
    logger.info("[SERVER->CLIENT] training file sent: %s (%d bytes, offset %d)", filename, size, offset)


# --- file upload (CLIENT -> SERVER) ------------------------------------------

class Upload:
    """One atomic upload. The caller owns cleanup on end, error or disconnect."""

    def __init__(self, msg):
        from utils.training.storage import resolve_upload_path
        self.dest = resolve_upload_path(msg.get("filename", ""), msg.get("folder"))
        if self.dest is None:
            raise ValueError("Invalid file name")
        self.expected = msg.get("total_size")
        self.received = 0
        os.makedirs(os.path.dirname(self.dest), exist_ok=True)
        self.file = tempfile.NamedTemporaryFile(dir=os.path.dirname(self.dest), delete=False)
        self.temporary = self.file.name

    def consume(self, frame):
        from utils.training.config import TRAINING_MAX_UPLOAD_BYTES
        from utils.training.storage import rel_to_root
        if frame.get("type") == "training_chunk":
            data = base64.b64decode(frame["data"], validate=True)
            self.received += len(data)
            if len(data) > CHUNK_BYTES or self.received > TRAINING_MAX_UPLOAD_BYTES:
                raise ValueError("Upload limit exceeded")
            self.file.write(data)
            return None
        if frame.get("type") != "training_upload_end" or self.expected not in (None, self.received):
            raise ValueError("Incomplete upload")
        self.file.close()
        os.replace(self.temporary, self.dest)
        self.temporary = None
        return {"type": "training_upload_done", "req_id": frame["req_id"],
                "path": rel_to_root(self.dest), "filename": os.path.basename(self.dest), "size": self.received}

    def close(self):
        self.file.close()
        if self.temporary is not None:
            os.unlink(self.temporary)
            self.temporary = None


async def _handle_training_upload(ws, msg, user_info=None):
    req_id = msg.get("req_id")
    upload = None
    try:
        if not user_info or user_info.get("role") != "admin" or not req_id:
            raise ValueError("Training requires an administrator profile and request ID")
        upload = Upload(msg)
        while True:
            frame = json.loads(await asyncio.wait_for(ws.recv(), UPLOAD_ACK_TIMEOUT))
            if frame.get("req_id") != req_id:
                raise ValueError("Unexpected upload request ID")
            response = upload.consume(frame)
            if response:
                await _safe_send(ws, response)
                break
    except Exception as exc:
        await _safe_send(ws, {"type": "training_error", "req_id": req_id, "message": str(exc) or "Upload interrupted"})
    finally:
        if upload is not None:
            upload.close()

"""Training router (CLIENT side): same-origin /api/training/* for the browser.

The SERVER runs the actual training engine (utils/training/) on the GPU machine. Instead
of a separate HTTP port (which firewalls block), the CLIENT reaches it over the SAME
authenticated WebSocket it already holds for chat/tools/OCR - see ws_transport.py.
This router is a thin adapter: the browser talks same-origin (port 8000), the CLIENT
forwards over WS, streams file bytes back/forth, and returns JSON results.

Every endpoint degrades to a clear error when the SERVER is unreachable, so the panel
can show "training API offline" instead of a stack trace.
"""

from urllib.parse import quote
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

from . import ws_transport


def _err(status: int, detail: str):
    return JSONResponse(status_code=status, content={"detail": detail})


def _parse_range_header(header: str):
    """'bytes=start-end' / 'bytes=start-' -> (start, length|None); None when not usable.

    Suffix ranges ('bytes=-N') and malformed headers return None so the whole file is
    served with 200 (the browser still plays it)."""
    if not header or not header.strip().lower().startswith("bytes="):
        return None
    spec = header.strip()[6:].split(",")[0].strip()
    if "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    start_s, end_s = start_s.strip(), end_s.strip()
    if not start_s.isdigit():
        return None
    start = int(start_s)
    if not end_s:
        return start, None
    if not end_s.isdigit():
        return None
    end = int(end_s)
    if end < start:
        return None
    return start, end - start + 1


def create_training_router(provider=None) -> APIRouter:
    router = APIRouter(tags=["training"], prefix="/api/training")

    def _provider():
        if provider is None:
            raise HTTPException(status_code=502, detail="Training backend not ready (no provider)")
        return provider

    @router.get("/health")
    async def health():
        result, error, status = await ws_transport.training_request(_provider(), "health")
        if error:
            return _err(status, error)
        return result

    @router.get("/gpu")
    async def gpu():
        result, error, status = await ws_transport.training_request(_provider(), "gpu")
        if error:
            return _err(status, error)
        return result

    @router.get("/runtime")
    async def runtime_status():
        result, error, status = await ws_transport.training_request(_provider(), "runtime_status")
        if error:
            return _err(status, error)
        return result

    @router.post("/runtime_setup")
    async def runtime_setup():
        result, error, status = await ws_transport.training_request(_provider(), "runtime_setup")
        if error:
            return _err(status, error)
        return result

    @router.get("/presets")
    async def presets():
        result, error, status = await ws_transport.training_request(_provider(), "presets")
        if error:
            return _err(status, error)
        return result

    @router.get("/methods")
    async def methods():
        result, error, status = await ws_transport.training_request(_provider(), "methods")
        if error:
            return _err(status, error)
        return result

    @router.post("/gpu_check")
    async def gpu_check(payload: dict):
        result, error, status = await ws_transport.training_request(
            _provider(), "gpu_check", {"config": payload.get("config") or {}})
        if error:
            return _err(status, error)
        return result

    @router.get("/datasets")
    async def datasets_list():
        result, error, status = await ws_transport.training_request(_provider(), "datasets_list")
        if error:
            return _err(status, error)
        return result

    @router.get("/dataset_stats")
    async def dataset_stats(path: str = Query("")):
        result, error, status = await ws_transport.training_request(
            _provider(), "dataset_stats", {"path": path})
        if error:
            return _err(status, error)
        return result

    @router.get("/jobs")
    async def jobs_list():
        result, error, status = await ws_transport.training_request(_provider(), "jobs_list")
        if error:
            return _err(status, error)
        return result

    @router.post("/jobs")
    async def jobs_start(payload: dict):
        result, error, status = await ws_transport.training_request(
            _provider(), "jobs_start",
            {"kind": payload.get("kind", "train"), "config": payload.get("config") or {}},
        )
        if error:
            return _err(status, error)
        return result

    @router.get("/jobs/{job_id}")
    async def jobs_get(job_id: str):
        result, error, status = await ws_transport.training_request(
            _provider(), "jobs_get", {"job_id": job_id})
        if error:
            return _err(status, error)
        return result

    @router.post("/jobs/{job_id}/stop")
    async def jobs_stop(job_id: str):
        result, error, status = await ws_transport.training_request(
            _provider(), "jobs_stop", {"job_id": job_id})
        if error:
            return _err(status, error)
        return result

    @router.delete("/jobs/{job_id}")
    async def jobs_delete(job_id: str):
        result, error, status = await ws_transport.training_request(
            _provider(), "jobs_delete", {"job_id": job_id})
        if error:
            return _err(status, error)
        return result

    @router.get("/jobs/{job_id}/events")
    async def jobs_events(job_id: str, after: int = Query(0), limit: Optional[int] = Query(None)):
        result, error, status = await ws_transport.training_request(
            _provider(), "jobs_events", {"job_id": job_id, "after": after, "limit": limit})
        if error:
            return _err(status, error)
        return result

    @router.get("/jobs/{job_id}/log")
    async def jobs_log(job_id: str, tail: int = Query(0)):
        params = {"job_id": job_id}
        if tail:
            params["tail"] = tail
        result, error, status = await ws_transport.training_request(_provider(), "jobs_log", params)
        if error:
            return _err(status, error)
        return result

    @router.get("/jobs/{job_id}/result")
    async def jobs_result(job_id: str):
        result, error, status = await ws_transport.training_request(
            _provider(), "jobs_result", {"job_id": job_id})
        if error:
            return _err(status, error)
        return result

    @router.get("/files")
    async def files_list(folder: str = Query("")):
        result, error, status = await ws_transport.training_request(
            _provider(), "files_list", {"folder": folder})
        if error:
            return _err(status, error)
        return result

    @router.get("/tree")
    async def tree_list(path: str = Query("")):
        result, error, status = await ws_transport.training_request(
            _provider(), "tree_list", {"path": path})
        if error:
            return _err(status, error)
        return result

    @router.post("/folders")
    async def folder_create(payload: dict):
        result, error, status = await ws_transport.training_request(
            _provider(), "tree_mkdir", {"path": payload.get("path") or ""})
        if error:
            return _err(status, error)
        return result

    @router.delete("/tree")
    async def tree_delete(path: str = Query(...)):
        result, error, status = await ws_transport.training_request(
            _provider(), "tree_delete", {"path": path})
        if error:
            return _err(status, error)
        return result

    @router.post("/tree/rename")
    async def tree_rename(payload: dict):
        result, error, status = await ws_transport.training_request(
            _provider(), "tree_rename",
            {"path": payload.get("path") or "", "new_name": payload.get("new_name") or ""})
        if error:
            return _err(status, error)
        return result

    @router.post("/tree/move")
    async def tree_move(payload: dict):
        result, error, status = await ws_transport.training_request(
            _provider(), "tree_move",
            {"path": payload.get("path") or "", "dest_folder": payload.get("dest_folder") or ""})
        if error:
            return _err(status, error)
        return result

    @router.post("/tree/move_many")
    async def tree_move_many(payload: dict):
        result, error, status = await ws_transport.training_request(
            _provider(), "tree_move_many",
            {"paths": payload.get("paths") or [], "dest_folder": payload.get("dest_folder") or ""})
        if error:
            return _err(status, error)
        return result

    @router.get("/tree_media")
    async def tree_media():
        result, error, status = await ws_transport.training_request(_provider(), "tree_media")
        if error:
            return _err(status, error)
        return result

    @router.get("/download")
    async def download(request: Request, folder: str = Query(""), filename: str = Query(...),
                       inline: bool = Query(False)):
        range_spec = _parse_range_header(request.headers.get("range"))
        offset, limit = range_spec if range_spec else (0, None)
        meta = {}
        stream = ws_transport.training_download(_provider(), folder, filename,
                                                offset=offset, limit=limit, meta=meta)
        try:
            first = await anext(stream, None)
        except Exception as exc:
            await stream.aclose()
            if str(exc) == "File not found":
                return _err(404, str(exc))
            if str(exc) == "Range not satisfiable":
                return _err(416, str(exc))
            return _err(502, str(exc))

        async def _iter():
            try:
                if first is not None:
                    yield first
                async for chunk in stream:
                    yield chunk
            finally:
                await stream.aclose()

        import mimetypes
        media_type = None
        headers = {}
        if inline:
            media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            headers["Content-Disposition"] = "inline; filename*=UTF-8''" + quote(filename, safe="")
        else:
            headers["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(filename, safe="")
        sent_total = meta.get("total_size")
        file_size = meta.get("file_size", sent_total)
        headers["Accept-Ranges"] = "bytes"
        if sent_total is not None:
            headers["Content-Length"] = str(sent_total)
        status_code = 200
        if range_spec and sent_total:
            headers["Content-Range"] = f"bytes {offset}-{offset + sent_total - 1}/{file_size}"
            status_code = 206
        return StreamingResponse(_iter(), status_code=status_code,
                                 media_type=media_type or "application/octet-stream",
                                 headers=headers)

    @router.post("/upload")
    async def upload(file: UploadFile = File(...), folder: str = Form("uploads")):
        async def _chunks():
            while True:
                chunk = await file.read(ws_transport.CHUNK_BYTES)
                if not chunk:
                    break
                yield chunk

        backend = _provider()
        try:
            path, error = await ws_transport.training_upload(
                backend, file.filename or "model.bin", _chunks(), file.size, folder=folder)
        except Exception as exc:
            return _err(502, str(exc))
        if error:
            return _err(400, error)
        return {"path": path, "filename": file.filename}

    return router

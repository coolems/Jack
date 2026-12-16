"""WS transport for the CLIENT training router (no extra port).

The SERVER training subsystem is reached over the SAME authenticated WebSocket the
client already uses for chat/tools/OCR:

  * control calls (gpu / jobs / presets / files) reuse the persistent CONTROL CHANNEL
    (one multiplexed, req_id-correlated WS);
  * file upload/download open ONE short-lived authenticated WS and stream base64 chunks,
    mirroring OCR file provisioning, so a firewall that allows the client's normal
    traffic also allows training traffic.

Nothing here opens or listens on a new port.
"""

import asyncio
import base64
import json
import logging
import uuid


logger = logging.getLogger("COOLEMS.Training.WSTransport")

CHUNK_BYTES = 2 * 1024 * 1024
RECV_TIMEOUT = 300


# --- control (persistent control channel) ------------------------------------

async def training_request(provider, action: str, params: dict = None, timeout: float = 30.0):
    """Send one training control action, return (result, error, status).

    result is None on error; status is a suggested HTTP status code (None when the
    SERVER did not specify one, in which case callers use 400).
    """
    try:
        from app.providers.coolems_client.control_channel import get_control_channel

        resp = await get_control_channel(provider).request(
            "training_request", timeout=timeout, action=action, params=params or {}
        )
    except Exception as e:
        return None, f"training request failed: {e}", 502

    if not resp:
        return None, "no response from SERVER training subsystem", 502
    if resp.get("type") != "training_response":
        return None, f"unexpected response type: {resp.get('type')}", 502
    if resp.get("error"):
        return None, str(resp["error"]), int(resp.get("status") or 400)
    return resp.get("result"), None, 200


# --- shared short-lived authenticated WS -------------------------------------

async def _open_ws(provider):
    from app.providers.coolems_client import open_with_failover

    candidates = provider._get_ws_candidates()
    ws, _url = await open_with_failover(
        candidates, max_size=provider.max_msg_size,
        ping_interval=provider.heartbeat_interval, ping_timeout=provider.ping_timeout,
    )
    try:
        api_key = provider._load_api_key()
        from client_config.client_version import auth_frame
        await ws.send(json.dumps(auth_frame(api_key)))
        auth_response = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
        if auth_response.get("type") != "auth_ok":
            raise ConnectionError(f"training WS auth failed: {auth_response}")
        return ws
    except Exception:
        try:
            await ws.close()
        except Exception:
            pass
        raise


# --- file download (SERVER -> CLIENT) ----------------------------------------

async def training_download(provider, folder: str, filename: str, offset: int = 0,
                            limit: int = None, meta: dict = None):
    """Stream one training-roots file from the SERVER. Yields bytes chunks.

    ``offset`` / ``limit`` ask the SERVER for a byte slice (HTTP Range support). When
    ``meta`` is given it is filled from the begin frame with ``total_size`` (bytes being
    sent) and ``file_size`` (the whole file). Raises RuntimeError when the SERVER refuses
    or the stream is interrupted.
    """
    ws = await _open_ws(provider)
    req_id = uuid.uuid4().hex
    try:
        request = {"type": "training_download", "req_id": req_id,
                   "folder": folder or "", "filename": filename}
        if offset:
            request["offset"] = int(offset)
        if limit is not None:
            request["limit"] = int(limit)
        await ws.send(json.dumps(request))

        total = None
        received = 0
        while True:
            raw = await asyncio.wait_for(ws.recv(), timeout=RECV_TIMEOUT)
            msg = json.loads(raw)
            if msg.get("req_id") != req_id:
                continue
            t = msg.get("type")
            if t == "training_chunk":
                chunk = base64.b64decode(msg["data"], validate=True)
                received += len(chunk)
                if total is None or received > total:
                    raise RuntimeError("Invalid download length")
                yield chunk
            elif t == "training_download_end":
                if received != total:
                    raise RuntimeError("Incomplete download")
                return
            elif t in ("training_error", "error"):
                raise RuntimeError(msg.get("message", "SERVER aborted the download"))
            elif t == "training_download_begin":
                total = int(msg["total_size"])
                if meta is not None:
                    meta["total_size"] = total
                    meta["file_size"] = int(msg.get("file_size") or total)
            else:
                logger.debug("[Training] ignoring frame type=%s during download", t)
    finally:
        try:
            await ws.close()
        except Exception:
            pass


# --- file upload (CLIENT -> SERVER) ------------------------------------------

async def training_upload(provider, filename: str, chunks, total_size=None, folder=None):
    """Stream *chunks* (async iterable of bytes) to the SERVER. Returns (path, error).

    ``folder`` is an optional training-root-relative destination folder (default uploads/).
    """
    ws = await _open_ws(provider)
    req_id = uuid.uuid4().hex
    try:
        begin = {"type": "training_upload_begin", "req_id": req_id,
                 "filename": filename, "total_size": total_size}
        if folder:
            begin["folder"] = folder
        await ws.send(json.dumps(begin))
        async for chunk in chunks:
            if chunk:
                await ws.send(json.dumps({"type": "training_chunk", "req_id": req_id,
                                          "data": base64.b64encode(chunk).decode("ascii")}))
        await ws.send(json.dumps({"type": "training_upload_end", "req_id": req_id}))

        while True:
            raw = await asyncio.wait_for(ws.recv(), timeout=RECV_TIMEOUT)
            msg = json.loads(raw)
            if msg.get("req_id") == req_id:
                break
        if msg.get("type") == "training_upload_done":
            return msg.get("path") or msg.get("filename"), None
        return None, msg.get("message", "upload failed")
    finally:
        try:
            await ws.close()
        except Exception:
            pass

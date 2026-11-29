"""Route training frames by authenticated relay client and transfer ID."""

from ..direct_ws.training_handler import Upload, _handle_training_download, _handle_training_request
from .relay_handlers import _RelayTargetAdapter, _relay_send, _resolve_relay_client_user_info


def close_uploads(uploads, client=None):
    for key in list(uploads):
        if client is None or key[0] == client:
            uploads.pop(key).close()


async def _relay_training(ws, msg, server_provider, uploads):
    client, req = msg.get("_relay_from"), msg.get("req_id")
    if not isinstance(client, str) or not client or not isinstance(req, str) or not req:
        return
    kind = msg.get("type")
    key = (client, req)
    try:
        user = await _resolve_relay_client_user_info(ws, msg, server_provider)
        if kind == "training_request":
            await _handle_training_request(_RelayTargetAdapter(ws, client), msg, user)
        elif kind == "training_download":
            await _handle_training_download(_RelayTargetAdapter(ws, client), msg, user)
        elif not user or user.get("role") != "admin":
            raise ValueError("Training requires an administrator profile")
        elif kind == "training_upload_begin":
            if any(k[0] == client for k in uploads):
                raise ValueError("Upload already active for this client")
            uploads[key] = Upload(msg)
        elif key in uploads:
            result = uploads[key].consume(msg)
            if result:
                uploads.pop(key).close()
                await _relay_send(ws, result, client)
        else:
            raise ValueError("No matching upload")
    except Exception as exc:
        if key in uploads:
            uploads.pop(key).close()
        await _relay_send(ws, {"type": "training_error", "req_id": req, "message": str(exc)}, client)

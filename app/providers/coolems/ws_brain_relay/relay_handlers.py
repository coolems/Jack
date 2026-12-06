"""Relay response adapters and message handlers for the brain relay link.

_RelayTargetAdapter tags every outgoing JSON frame with 'target_client' so the shared
brain socket can route frames to exactly one client; _relay_send() is the one-frame
helper around it. The model_switch / tools_request / tool_code_request handlers all run
their authorization against the RELAYED CLIENT's profile - never the brain
socket's own admin profile.
"""

import json
import logging

from app.auth_gateway.model_resolver import is_model_allowed

logger = logging.getLogger("COOLEMS.Provider.CoolemsServer")

class _RelayTargetAdapter:
    """WebSocket wrapper that tags EVERY outgoing JSON frame with target_client.

        The brain<->relay link is ONE shared socket for N clients;
        the relay only routes a brain frame to a client when it carries a valid 'target_client'.
        llama streaming writes raw frames through this adapter, so every content/thinking/
        tool_calls chunk reaches exactly the requesting client. Non-JSON or already-tagged
        frames pass through unchanged (idempotent).
    """

    def __init__(self, ws, target_client: str):
        self._ws = ws
        self._target = target_client or ""

    async def send(self, text):
        if self._target and isinstance(text, str) and text.lstrip().startswith("{"):
            try:
                frame = json.loads(text)
            except (json.JSONDecodeError, ValueError):
                frame = None
            if isinstance(frame, dict) and "target_client" not in frame:
                frame["target_client"] = self._target
                text = json.dumps(frame)
        await self._ws.send(text)

    def __getattr__(self, name):
        # forward everything else (e.g. remote_address) to the real socket
        return getattr(self._ws, name)


async def _relay_send(ws, msg: dict, target_client: str = ""):
    """Send one brain->client response frame over the relay link with its routing tag."""
    if target_client and "target_client" not in msg:
        msg = {**msg, "target_client": target_client}
    await ws.send(json.dumps(msg))


async def _handle_relay_model_switch(ws, server_provider, model_filename, msg):
    """Handle a 'model_switch' frame as a ROUTING CHECK (never reloads).

    *msg* carries '_relay_from' so the check runs against the RELAYED CLIENT's profile.
    The brain socket's own user info is NEVER consulted here.
    """
    client_id = msg.get("_relay_from") or "unknown"
    user_info = await _resolve_relay_client_user_info(ws, msg, server_provider)
    if not user_info:
        logger.warning(f"[SERVER] Relay model request DENIED for unknown/unresolvable relayed client {client_id!r} (fail-closed)")
        await _relay_send(ws, {
            "type": "model_switch_response",
            "success": False,
            "message": f"Model request denied for relayed client {client_id!r} (unresolvable profile).",
        }, client_id)
        return

    # Exact filename authorization (no folders, no substrings).
    if not is_model_allowed(user_info, model_filename):
        logger.warning(f"[SERVER] Model request DENIED via relay: '{model_filename}' is not in client role={user_info.get('role')} allowed models (client={client_id})")
        await _relay_send(ws, {
            "type": "model_switch_response",
            "success": False,
            "message": f"Model '{model_filename}' is not available for your profile.",
        }, client_id)
        return

    from ..direct_ws.model_switch_handler import describe_routing
    from app.providers.llama.backend_registry import get_registry
    from app.providers.coolems.model_catalog import available_models_hint
    hint = await available_models_hint(server_provider, user_info)
    success, message = describe_routing(get_registry(), model_filename, available_hint=hint)
    logger.info("[SERVER] Relay model routing check for '%s' (client=%s): %s",
                model_filename, client_id, message)
    await _relay_send(ws, {
        "type": "model_switch_response",
        "success": success,
        "message": message,
    }, client_id)
async def _resolve_relay_client_user_info(ws, msg: dict, server_provider):
    """Resolve the RELAYED CLIENT's user_info for a proxied frame.
     KEY-BASED AUTHENTICATION - same logic as direct mode:
      The relay tags every client frame with '_relay_from' = that client's id and, in
      authenticate against the relay). We run that key through OUR OWN AuthGateway against
      config/.api_keys.json + profiles.json: role/email/permissions come from server-side
      key lookup - never from a name the relay or the client sends.
    """
    client_id = msg.get("_relay_from") or ""
    keys: dict = getattr(ws, "_relay_client_keys", None) or {}
    api_key = keys.get(client_id) if client_id else None
    if not api_key:
        logger.warning(
            f"[SERVER] Relay request DENIED - no API key known for relayed client "
            f"{client_id!r} (unknown client or relay did not forward its key). Fail-closed."
        )
        return None

    user_info = server_provider._auth_gateway.authenticate(api_key)
    if not user_info:
        logger.warning(
            f"[SERVER] Relay request DENIED - API key of relayed client {client_id!r} "
            f"has no valid entry in our config/.api_keys.json + profiles.json. Fail-closed."
        )
    return user_info


async def _handle_relay_tools_request(ws, msg: dict, server_provider):
    """Answer a relayed tools_request using the RELAYED CLIENT's permissions."""
    client_id = msg.get("_relay_from") or "unknown"
    user_info = await _resolve_relay_client_user_info(ws, msg, server_provider)
    if not user_info:
        await _relay_send(ws, {
            "type": "tools_response",
            "error": f"Tools request denied for relayed client {client_id!r} (unresolvable profile).",
        }, client_id)
        return
    from ..direct_ws.tools_request_handler import _handle_tools_request
    # Route the delegated handler's response frame(s) back to THIS client only.
    await _handle_tools_request(_RelayTargetAdapter(ws, client_id), user_info, server_provider)


async def _handle_relay_tool_code_request(ws, msg: dict, server_provider):
    """Answer a relayed tool_code_request using the RELAYED CLIENT's permissions."""
    client_id = msg.get("_relay_from") or "unknown"
    user_info = await _resolve_relay_client_user_info(ws, msg, server_provider)
    if not user_info:
        await _relay_send(ws, {
            "type": "tool_code_response",
            "error": f"Tool code request denied for relayed client {client_id!r} (unresolvable profile).",
        }, client_id)
        return
    from ..direct_ws.tool_code_handler import _handle_tool_code_request
    # Route the delegated handler's response frame(s) back to THIS client only.
    await _handle_tool_code_request(_RelayTargetAdapter(ws, client_id), msg, user_info, server_provider)


async def _handle_relay_tokenize_request(ws, msg: dict, server_provider):
    """Answer a relayed tokenize_request.

    Tokenizing arbitrary text is harmless (no profile authorization needed), so only the
    routing tag is required to send the response back to the requesting client.
    """
    client_id = msg.get("_relay_from") or "unknown"
    content = msg.get("content", "") or ""
    model = msg.get("model", "") or ""

    tokens = None
    try:
        from ..direct_ws.tokenize_handler import _tokenize_for_model
        tokens = await _tokenize_for_model(server_provider, model, content)
    except Exception as e:
        logger.warning(f"[SERVER] relay tokenize_request failed: {e}")

    await _relay_send(ws, {
        "type": "tokenize_response",
        "req_id": msg.get("req_id"),
        "tokens": tokens,
    }, client_id)


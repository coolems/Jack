"""WebSocket relay mode methods for CoolemsClientProvider.

Methods that connect through the web relay server rather than to the brain directly.
Relay chat stays one-shot (one connection per request); the request frame loop is
stream_core.stream_chat_request(), shared with direct_mode / chat_channel.
"""

import asyncio
import json
import logging
from typing import List, Dict, Any, Tuple, Optional

from client_config import MODEL_SWITCH_PHASE1_TIMEOUT, PROTOCOL_VERSION
from . import _check_protocol, apply_auth_info
from .errors import ServerUnreachableError, StreamStalledError
from .stream_core import UserCancelled, stream_chat_request

logger = logging.getLogger("COOLEMS.Provider.CoolemsClient")


async def chat_stream_websocket(
    provider, model: str, messages: List[Dict], websocket: Any,
    # enable_thinking: bool or canonical level, forwarded verbatim to the SERVER.
    temperature: float = 0.7, enable_thinking: Any = False,
    conv_id: str = None, tools: list = None,
    stop_event: Optional[asyncio.Event] = None
) -> Tuple[str, Any]:
    """Connect to web relay as client and stream chat response."""
    ws_url, ssl_context = provider._get_ws_url_and_ssl()
    api_key = provider._load_api_key()

    if not api_key:
        raise ConnectionError("No API key found for web relay authentication")

    logger.info(f"[CLIENT] Connecting to web relay at {ws_url} as client...")

    try:
        # (2026-09-23 v4) fail-closed TLS for the internet-facing relay link:
        # relay_ws_connect() refuses to connect when no trusted cert config exists.
        from .client_provider import relay_ws_connect
        async with relay_ws_connect(
            provider, max_size=provider.max_msg_size,
            ping_interval=provider.heartbeat_interval, ping_timeout=provider.ping_timeout,
        ) as ws:
            await ws.send(json.dumps({"type": "auth", "api_key": api_key, "role_type": "client",
                                    "protocol_version": PROTOCOL_VERSION}))

            auth_response = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
            if auth_response.get("type") != "auth_ok":
                raise ConnectionError(f"Web relay auth failed: {auth_response}")

            # Protocol check + auth info (single mutation point, 2026-08-20)
            _check_protocol(auth_response, "relay WS chat")
            apply_auth_info(auth_response, "relay WS chat")

            return await stream_chat_request(
                provider, ws, model=model, messages=messages, ui_websocket=websocket,
                temperature=temperature, enable_thinking=enable_thinking, conv_id=conv_id,
                tools=tools, stop_event=stop_event, close_on_stop=True, label="Relay WS",
            )

    except UserCancelled:
        # Re-raise so caller knows it was a user-initiated cancellation
        raise
    except StreamStalledError:
        # Stream watchdog fired mid-request: not a connect timeout - keep the typed stall.
        raise
    except asyncio.TimeoutError:
        raise ServerUnreachableError(f"Timeout connecting to web relay at {ws_url}") from None
    except ConnectionRefusedError as e:
        raise ServerUnreachableError(f"SERVER is not reachable via the web relay: {e}") from e
    except json.JSONDecodeError as e:
        raise ConnectionError(f"Invalid response from relay: {e}")


async def health_check_websocket(provider, force: bool = False):
    """Health check via web relay."""

    ws_url, ssl_context = provider._get_ws_url_and_ssl()
    api_key = provider._load_api_key()

    try:
        # (2026-09-23 v4) fail-closed TLS for the internet-facing relay link:
        # relay_ws_connect() refuses to connect when no trusted cert config exists.
        from .client_provider import relay_ws_connect
        async with relay_ws_connect(
            provider, max_size=provider.max_msg_size,
            ping_interval=provider.heartbeat_interval, ping_timeout=provider.ping_timeout,
        ) as ws:
            await ws.send(json.dumps({"type": "auth", "api_key": api_key, "role_type": "client",
                                    "protocol_version": PROTOCOL_VERSION}))
            auth_response = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
            if auth_response.get("type") != "auth_ok":
                return (False, f"Auth failed: {auth_response}", [])

            # Protocol check + auth info (single mutation point, 2026-08-20)
            _check_protocol(auth_response, "relay health")
            apply_auth_info(auth_response, "relay health")

            await ws.send(json.dumps({"type": "health_check"}))
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
            if msg.get("type") == "health_ok":
                models = [m.get("name", "") for m in msg.get("models", [])]
                return (True, "", models)
            err = msg.get("message", "Unknown") if msg else "No response"
            return (False, err, [])
    except Exception as e:
        return (False, str(e), [])


async def get_models_websocket(provider):
    """Get models list via web relay."""

    ws_url, ssl_context = provider._get_ws_url_and_ssl()
    api_key = provider._load_api_key()

    try:
        # (2026-09-23 v4) fail-closed TLS for the internet-facing relay link:
        # relay_ws_connect() refuses to connect when no trusted cert config exists.
        from .client_provider import relay_ws_connect
        async with relay_ws_connect(
            provider, max_size=provider.max_msg_size,
            ping_interval=provider.heartbeat_interval, ping_timeout=provider.ping_timeout,
        ) as ws:
            await ws.send(json.dumps({"type": "auth", "api_key": api_key, "role_type": "client",
                                    "protocol_version": PROTOCOL_VERSION}))
            auth_response = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
            if auth_response.get("type") != "auth_ok":
                return []
            _check_protocol(auth_response, "relay models")

            await ws.send(json.dumps({"type": "models_request"}))
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
            if msg.get("type") == "models_response":
                return msg.get("models", [])
            return []
    except Exception:
        return []


async def get_current_model_websocket(provider, force: bool = False):
    """Get currently loaded model via web relay.

    force=True tells the SERVER to bypass its fresh in-memory model-state cache
    and verify via /v1/models for an immediate, authoritative answer.
    """

    ws_url, ssl_context = provider._get_ws_url_and_ssl()
    api_key = provider._load_api_key()

    try:
        # (2026-09-23 v4) fail-closed TLS for the internet-facing relay link:
        # relay_ws_connect() refuses to connect when no trusted cert config exists.
        from .client_provider import relay_ws_connect
        async with relay_ws_connect(
            provider, max_size=provider.max_msg_size,
            ping_interval=provider.heartbeat_interval, ping_timeout=provider.ping_timeout,
        ) as ws:
            await ws.send(json.dumps({"type": "auth", "api_key": api_key, "role_type": "client",
                                    "protocol_version": PROTOCOL_VERSION}))
            auth_response = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
            if auth_response.get("type") != "auth_ok":
                return None
            _check_protocol(auth_response, "relay current_model")

            frame = {"type": "current_model"}
            if force:
                frame["force"] = True
            await ws.send(json.dumps(frame))
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
            if msg.get("type") == "current_model_response":
                model = msg.get("model", "")
                return model or None
            return None
    except Exception:
        return None


async def switch_model_websocket(provider, model_filename: str):
    """Ask the SERVER whether the swarm serves *model_filename* (via the web relay).

    (2026-10 fleet) the SERVER never reloads: every node keeps the model it started with,
    so the 'model_switch' frame is answered INSTANTLY with a routing verdict. This function
    returns that verdict as-is - success or failure - and never polls. The old Phase-2
    reload poll (up to MODEL_SWITCH_MAX_WAIT_SEC) waited for a restart that never happens,
    which left the switch task stuck for minutes and blocked every later switch with a
    409 "already in progress".
    """
    ws_url, ssl_context = provider._get_ws_url_and_ssl()
    api_key = provider._load_api_key()

    try:
        async with asyncio.timeout(MODEL_SWITCH_PHASE1_TIMEOUT):
            # (2026-09-23 v4) fail-closed TLS for the internet-facing relay link:
            # relay_ws_connect() refuses to connect when no trusted cert config exists.
            from .client_provider import relay_ws_connect
            async with relay_ws_connect(
                provider, max_size=provider.max_msg_size,
                ping_interval=provider.heartbeat_interval, ping_timeout=provider.ping_timeout,
            ) as ws:
                await ws.send(json.dumps({"type": "auth", "api_key": api_key, "role_type": "client",
                                        "protocol_version": PROTOCOL_VERSION}))

                auth_response = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
                if auth_response.get("type") != "auth_ok":
                    return False, f"Auth failed: {auth_response}"
                _check_protocol(auth_response, "relay switch")

                await ws.send(json.dumps({"type": "model_switch", "model": model_filename}))

                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                if msg.get("type") == "model_switch_response":
                    success = msg.get("success", False)
                    message = msg.get("message", "")
                    logger.info(f"[MODEL SWITCH] SERVER routing verdict for {model_filename}: "
                                f"{'served' if success else 'not served'} - {message}")
                    return success, message
                return False, f"Unexpected SERVER response to model_switch: {msg.get('type')}"
    except TimeoutError:  # asyncio.timeout expiry (py3.11+)
        return False, (f"SERVER did not answer the model routing check within "
                       f"{MODEL_SWITCH_PHASE1_TIMEOUT}s")
    except Exception as e:
        # Unexpected transport problem before we even got a response.
        logger.error(f"[MODEL SWITCH] Routing check failed: {type(e).__name__}: {e}")
        return False, f"Could not ask the SERVER about this model ({type(e).__name__})"

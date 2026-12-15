"""Direct WebSocket mode methods for CoolemsClientProvider.

All methods that connect directly to the server via wss:// (no relay).
chat_stream_direct_websocket is the ONE-SHOT transport (fallback + relay-less mode); the
per-conversation persistent socket lives in chat_channel.py. The request frame loop is
stream_core.stream_chat_request(), shared with relay_mode and chat_channel.
"""

import asyncio
import json
import logging
from typing import List, Dict, Any, Tuple, Optional

from client_config import MODEL_SWITCH_PHASE1_TIMEOUT, PROTOCOL_VERSION
from . import _check_protocol, apply_auth_info, connect_with_failover, NoServerReachable
from .client_provider import is_model_switching
from .errors import BackendUnavailableError, ServerUnreachableError, StreamStalledError
from .stream_core import UserCancelled, stream_chat_request

logger = logging.getLogger("COOLEMS.Provider.CoolemsClient")


async def chat_stream_direct_websocket(
    provider, model: str, messages: List[Dict], websocket: Any,
    # enable_thinking: bool or canonical level, forwarded verbatim; the SERVER
    # translates the level into this model's own vocabulary.
    temperature: float = 0.7, enable_thinking: Any = False,
    conv_id: str = None, tools: list = None,
    stop_event: Optional[asyncio.Event] = None
) -> Tuple[str, Any]:
    """One-shot direct WS chat: connect + auth, stream ONE request, close.

    Fallback transport behind chat_channel.chat_stream_direct_persistent(). The frame loop
    (incl. stop -> close socket, typed error frames) is stream_core.stream_chat_request().
    """
    candidates = provider._get_ws_candidates()
    # No "connecting..." line here on purpose (2026-09-01): open_with_failover() logs the
    # single "[CLIENT] Connected to Direct WS at <url>" line once a real endpoint answers.

    try:
        async with connect_with_failover(
            candidates, max_size=provider.max_msg_size,
            ping_interval=provider.heartbeat_interval, ping_timeout=provider.ping_timeout,
        ) as ws:
            api_key = provider._load_api_key()
            await ws.send(json.dumps({"type": "auth", "api_key": api_key, "role_type": "client",
                                    "protocol_version": PROTOCOL_VERSION}))

            auth_response = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
            if auth_response.get("type") != "auth_ok":
                raise ConnectionError(f"Direct WS auth failed: {auth_response}")

            # Protocol check + auth info (single mutation point, 2026-08-20)
            _check_protocol(auth_response, "direct WS chat")
            apply_auth_info(auth_response, "direct WS chat")

            return await stream_chat_request(
                provider, ws, model=model, messages=messages, ui_websocket=websocket,
                temperature=temperature, enable_thinking=enable_thinking, conv_id=conv_id,
                tools=tools, stop_event=stop_event, close_on_stop=True, label="Direct WS",
            )

    except UserCancelled:
        # Re-raise so caller knows it was a user-initiated cancellation
        raise
    except NoServerReachable as e:
        raise ServerUnreachableError(
            f"SERVER is not reachable - no configured address answered ({e})") from e
    except BackendUnavailableError:
        # (2026-11 strata resilience) A recoverable outage (503 / OOM / engine restart)
        # subclasses ConnectionError -> OSError, so the clause below would flatten it into
        # "SERVER is not reachable" and the resume/switch dialog would never trigger.
        # Re-raise so call_provider_with_retry sees the typed, recoverable error.
        raise
    except StreamStalledError:
        # The socket was open and the SERVER went silent mid-request (stream watchdog):
        # NOT a connect timeout - keep the typed stall error and its honest message.
        raise
    except asyncio.TimeoutError:
        # No SERVER accepted within the connect window - recoverable (SERVER down/slow).
        raise ServerUnreachableError("Timeout connecting to Direct WS") from None
    except ConnectionRefusedError as e:
        raise ServerUnreachableError("SERVER is not reachable (connection refused)") from e
    except OSError as e:
        # auth/protocol/other transport problems - keep the legacy wording (NOT tagged as
        # server-down, so a wrong API key is never mistaken for an outage to wait on).
        raise ConnectionError("SERVER is not reachable") from e


async def health_check_direct_websocket(provider, force: bool = False):
    """Health check via direct WebSocket."""

    candidates = provider._get_ws_candidates()
    try:
        async with connect_with_failover(
            candidates, max_size=provider.max_msg_size,
            ping_interval=provider.heartbeat_interval, ping_timeout=provider.ping_timeout,
        ) as ws:
            api_key = provider._load_api_key()
            await ws.send(json.dumps({"type": "auth", "api_key": api_key, "role_type": "client",
                                    "protocol_version": PROTOCOL_VERSION}))
            auth_response = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
            if auth_response.get("type") != "auth_ok":
                return (False, f"Auth failed: {auth_response}", [])

            # Protocol check + auth info (single mutation point, 2026-08-20)
            _check_protocol(auth_response, "direct health")
            apply_auth_info(auth_response, "direct health")

            await ws.send(json.dumps({"type": "health_check"}))
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))

            if msg.get("type") == "health_ok":
                models = [m.get("name", "") for m in msg.get("models", [])]
                return (True, "", models)
            err = msg.get("message", "Unknown") if msg else "No response"
            return (False, err, [])
    except NoServerReachable as e:
        from client_config import COOLEMS_DIRECT_WS_PORT
        return (False, f"SERVER unavailable at any configured address ({e}) - check the server is running and firewall allows port {COOLEMS_DIRECT_WS_PORT}", [])
    except ConnectionRefusedError:
        from client_config import COOLEMS_DIRECT_WS_PORT
        return (False, f"SERVER unavailable - check it is running and firewall allows port {COOLEMS_DIRECT_WS_PORT}", [])
    except OSError as e:
        return (False, f"Network error: {e}", [])
    except asyncio.TimeoutError:
        return (False, "SERVER not responding - connection timed out", [])
    except Exception as e:
        return (False, str(e), [])


async def get_models_direct_websocket(provider):
    """Get models list via direct WebSocket."""

    candidates = provider._get_ws_candidates()
    try:
        async with connect_with_failover(
            candidates, max_size=provider.max_msg_size,
            ping_interval=provider.heartbeat_interval, ping_timeout=provider.ping_timeout,
        ) as ws:
            api_key = provider._load_api_key()
            await ws.send(json.dumps({"type": "auth", "api_key": api_key, "role_type": "client",
                                    "protocol_version": PROTOCOL_VERSION}))
            auth_response = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
            if auth_response.get("type") != "auth_ok":
                logger.error(f"[CLIENT] Auth rejected by SERVER for models request: {auth_response}")
                return []
            _check_protocol(auth_response, "direct models")

            await ws.send(json.dumps({"type": "models_request"}))
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
            if msg.get("type") == "models_response":
                return msg.get("models", [])
            return []
    except (ConnectionRefusedError, OSError) as e:
        if not is_model_switching():
            logger.error(f"[CLIENT] Cannot connect to SERVER - {e}")
        return []
    except asyncio.TimeoutError:
        if not is_model_switching():
            logger.error("[CLIENT] Timeout connecting to SERVER")
        return []
    except Exception as e:
        if not is_model_switching():
            logger.error(f"[CLIENT] Get models via Direct WS failed: {e}")
        return []


async def get_current_model_direct_websocket(provider, force: bool = False):
    """Get currently loaded model via direct WebSocket.

    force=True tells the SERVER to bypass its fresh in-memory model-state cache
    and verify via /v1/models for an immediate, authoritative answer.
    """

    candidates = provider._get_ws_candidates()
    try:
        async with connect_with_failover(
            candidates, max_size=provider.max_msg_size,
            ping_interval=provider.heartbeat_interval, ping_timeout=provider.ping_timeout,
        ) as ws:
            api_key = provider._load_api_key()
            await ws.send(json.dumps({"type": "auth", "api_key": api_key, "role_type": "client",
                                    "protocol_version": PROTOCOL_VERSION}))
            auth_response = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
            if auth_response.get("type") != "auth_ok":
                return None
            _check_protocol(auth_response, "direct current_model")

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


async def switch_model_direct_websocket(provider, model_filename: str):
    """Ask the SERVER whether the swarm serves *model_filename* (direct WebSocket).

    (2026-10 fleet) the SERVER never reloads: every node keeps the model it started with,
    so the 'model_switch' frame is answered INSTANTLY with a routing verdict. This function
    returns that verdict as-is - success or failure - and never polls. The old Phase-2
    reload poll (up to MODEL_SWITCH_MAX_WAIT_SEC) waited for a restart that never happens,
    which left the switch task stuck for minutes and blocked every later switch with a
    409 "already in progress".
    """
    candidates = provider._get_ws_candidates()

    try:
        async with asyncio.timeout(MODEL_SWITCH_PHASE1_TIMEOUT):
            async with connect_with_failover(
                candidates, max_size=provider.max_msg_size,
                ping_interval=provider.heartbeat_interval, ping_timeout=provider.ping_timeout,
            ) as ws:
                api_key = provider._load_api_key()
                await ws.send(json.dumps({"type": "auth", "api_key": api_key, "role_type": "client",
                                    "protocol_version": PROTOCOL_VERSION}))

                auth_response = json.loads(await asyncio.wait_for(ws.recv(), timeout=provider.handshake_timeout))
                if auth_response.get("type") != "auth_ok":
                    return False, f"Auth failed: {auth_response}"
                _check_protocol(auth_response, "direct switch")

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
    except NoServerReachable as e:
        return False, f"SERVER unavailable at any configured address ({e})"
    except (ConnectionRefusedError, OSError):
        return False, "SERVER unavailable"
    except Exception as e:
        # Unexpected transport problem before we even got a response.
        logger.error(f"[MODEL SWITCH] Routing check failed: {type(e).__name__}: {e}")
        return False, f"Could not ask the SERVER about this model ({type(e).__name__})"

"""Authenticated message loop for one direct WS client (per-frame router).

Routes frames by type: request/stop with owner-scoped stop events and rate limiting,
health_check/models_request/current_model/model_switch, and the tools/OCR handlers. Disconnect cleanup stays in ws_entry's finally block.
"""

import json

from config import LLAMA_SERVER_TEMP, PROFILE_DEFAULT_RATE_LIMIT

from app.auth_gateway.model_resolver import is_model_allowed

from ..connection_enforcement import rate_limiter
from .active_conversations import _active_convs
from .log import logger
from .model_switch_handler import _handle_model_switch_direct
from .ocr_handler import _handle_ocr_request
from .ocr_files_handler import _handle_ocr_provision_request
from .tokenize_handler import _handle_tokenize_request
from .tools_request_handler import _handle_tools_request
from .training_handler import (
    _handle_training_request,
    _handle_training_download,
    _handle_training_upload,
)

async def _run_authenticated_loop(ws, server_provider, user_info, conn_id, authenticated_api_key, client_convs):
    """Message loop for one authenticated direct WS client.

    Routes every frame by type (request/stop, health_check, models_request, current_model,
    model_switch with req_id echo, tools_request) and handles all
    exceptions here; the caller's finally block does disconnect cleanup using *client_convs*
    (mutated in place).
    """
    import websockets

    peer = ws.remote_address if hasattr(ws, 'remote_address') else "unknown"

    # CLIENT update stream state for THIS connection (client_update_begin/next frames).
    update_session = None

    try:
        async for raw_msg in ws:
            if not server_provider._running:
                break

            try:
                msg = json.loads(raw_msg)
            except json.JSONDecodeError as e:
                # One malformed frame must not kill the session - skip it and keep going.
                logger.error(f"[SERVER] Invalid JSON from direct WS client {peer}: {e}")
                continue
            if not isinstance(msg, dict):
                logger.error(f"[SERVER] Non-object JSON frame from {peer}: {type(msg).__name__}")
                continue
            t = msg.get("type", "")
            # DEBUG: one line per frame - every handler below already logs the meaningful
            # ones with details; this generic trace was pure duplication ('full' mode sees it).
            logger.debug(f"[SERVER<-CLIENT] Direct WS frame from {peer}: type={t}")

            # --- Rate limiting enforcement for chat requests (Fix #2) ---
            if t == "request":
                max_rate = user_info.get("max_rate_limit", PROFILE_DEFAULT_RATE_LIMIT)
                if not await rate_limiter.allow_request(authenticated_api_key, max_rate):
                    logger.warning(
                        f"[SERVER] Rate limit exceeded for key={authenticated_api_key[:8]}... "
                        f"(limit={max_rate}/s) from {peer}"
                    )
                    await ws.send(json.dumps({
                        "type": "error",
                        "message": f"Rate limit exceeded ({max_rate} requests/sec). Slow down."
                    }))
                    continue  # Skip processing this request

                # --- Per-request model authorization (H1 fix, 2026-09-08; fleet 2026-10) ---
                # Mirrors the relay path. profiles.json lists the model FILENAMES this
                # role may use ("allowed_models"); the resolver is exact, case-insensitive
                # basename matching - no folders, no substrings, no fuzzy logic.
                _req_model = msg.get("model", "") or ""
                if _req_model:  # empty model is rejected by the queue (no model specified)
                    if not is_model_allowed(user_info, _req_model):
                        logger.warning(
                            f"[SERVER] Chat request DENIED via direct WS: model '{_req_model}' "
                            f"not allowed for role={user_info.get('role')} from {peer}"
                        )
                        await ws.send(json.dumps({
                            "type": "error",
                            "message": f"Model '{_req_model}' is not available for your profile.",
                        }))
                        continue

                conv_id = msg.get("conv_id", "")
                model = msg.get("model", "?")
                n_msgs = len(msg.get("messages", []))

                # using the same conv_id cannot clobber each other's stop events.
                # using the same conv_id cannot clobber every other connection's events.
                # 2026-09-08 multi-chat: ALWAYS registered (even with empty conv_id) —
                # the queued request needs its stop event to be cancellable at any time.
                server_stop_event = _active_convs.register(conn_id, conv_id)
                client_convs.add(_active_convs._key(conn_id, conv_id))

                logger.info(f"[SERVER<-CLIENT] Chat request via Direct WS: model={model}, msgs={n_msgs}, conv={conv_id}")

                # (2026-09-08 multi-chat) ENQUEUE instead of inline await: the receive loop
                # returns immediately, so this connection can carry further frames (stop,
                # health checks, or another chat's request) while generation runs in the
                # worker pool. Frames come back over THIS socket via the request's sink.
                from app.server_queue import ChatRequest, DirectWsSink, wait_queue
                from app.providers.llama.backend_registry import get_registry

                # The port is bound before the queue/worker warm-up exists, so an early
                # request WAITS for it instead of being told the server is broken.
                queue = await wait_queue()
                if queue is None:
                    logger.error("[SERVER] Request queue not initialized - cannot accept chat requests")
                    # Server-side failure (the warm-up never published a queue): refund the
                    # rate-limit token and mark the frame retryable, so the CLIENT raises
                    # BackendUnavailableError and RESUMES this turn instead of losing it.
                    await rate_limiter.refund(
                        authenticated_api_key,
                        user_info.get("max_rate_limit", PROFILE_DEFAULT_RATE_LIMIT),
                    )
                    await ws.send(json.dumps({
                        "type": "error",
                        "message": "Server request queue unavailable (internal error). Please retry.",
                        "retryable": True,
                        "retry_after_sec": 30,
                    }))
                    continue

                from app.providers.llama.thinking import level_or_bool
                req = ChatRequest(
                    owner_key=f"{conn_id}|{conv_id}",
                    user_key=user_info.get("email") or str(conn_id),
                    max_parallel=int(user_info.get("max_parallel_slots") or 0),
                    sink=DirectWsSink(ws),
                    model=msg.get("model", ""),
                    messages=msg.get("messages", []),
                    temperature=msg.get("temperature", LLAMA_SERVER_TEMP),
                    # Bool or canonical level, normalized but never coerced to
                    # bool - a level must survive to the provider.
                    enable_thinking=level_or_bool(msg.get("enable_thinking")),
                    conv_id=conv_id,
                    tools=msg.get("tools") or None,
                    stop_event=server_stop_event,
                    user_info=user_info,
                )

                # (2026-10 fleet) "bad luck, dude" path: no node serves this model at all.
                # Configured-but-down models are queued and handled by the worker watchdog.
                reg = get_registry()
                if reg is not None:
                    # (2026-11 strata) A client may name the model by the alias id the
                    # endpoint reports; re-key it into the queue its workers actually poll.
                    req.model_key = reg.canonical_model_key(req.model_key) or req.model_key
                if reg is not None and not reg.model_configured(req.model_key):
                    logger.warning(
                        "[SERVER] Chat request for model=%s (key=%s) has no configured node. "
                        "Fleet: %s", req.model, req.model_key or "?", reg.describe_models(),
                    )
                    # Server-side unavailability, not the user's fault: refund the token.
                    await rate_limiter.refund(
                        authenticated_api_key,
                        user_info.get("max_rate_limit", PROFILE_DEFAULT_RATE_LIMIT),
                    )
                    from ..model_catalog import available_models_hint
                    hint = await available_models_hint(server_provider, user_info)
                    await ws.send(json.dumps({
                        "type": "error",
                        # Kind-aware wording (2026-11): the strata fleet is not a llama node.
                        "message": (f"No {reg.backend_noun()} is serving '{req.model}' right now. "
                                    f"Available: {hint}."),
                        "retryable": False,
                        "model": req.model_key,
                    }))
                    continue

                res = await queue.enqueue(req)
                if not res.accepted:
                    logger.warning("[SERVER] Chat request rejected for conv=%s: %s",
                                   conv_id, res.reason)
                    if res.retryable or res.refund:
                        # Server-side rejection / transport-gone: do not charge the rate limiter.
                        await rate_limiter.refund(
                            authenticated_api_key,
                            user_info.get("max_rate_limit", PROFILE_DEFAULT_RATE_LIMIT),
                        )
                    await ws.send(json.dumps({
                        "type": "error",
                        "message": res.reason,
                        "retryable": bool(res.retryable),
                        "retry_after_sec": res.retry_after_sec,
                        "model": res.model_key,
                    }))
                    continue

                # Let the chat know it is waiting behind other requests (per model group).
                if res.position > 1:
                    await ws.send(json.dumps({
                        "type": "queue_status",
                        "conv_id": conv_id,
                        "position": res.position,
                        "model": res.model_key,
                    }))

            elif t == "stop":
                # Client explicitly requested stop for a conversation.
                # FIX (2026-08-19): owner-scoped -- the composite key includes this
                # connection's conn_id, so a client can only stop conversations IT owns
                # (previously any authenticated client could stop any conv_id globally).
                conv_id = msg.get("conv_id", "")
                if conv_id:
                    stopped_it = _active_convs.unregister_and_stop(conn_id, conv_id)
                    logger.info(f"[SERVER] Stop request received for conv={conv_id} "
                                f"(owned by this connection: {stopped_it})")

            elif t == "health_check":
                logger.info(f"[SERVER<-CLIENT] Health check via Direct WS from {peer}")
                # Fleet-aware availability only: server_provider.health_check() answers from
                # the backend registry (llama nodes / Strata / DeepSeek / OpenAI) in dynamic
                # mode and from the single local engine otherwise. The legacy per-node llama
                # probe is NOT called here - a provider that is not up is a normal state, not
                # an error, so this poll must not log or raise one.
                ok, err, _names = await server_provider.health_check(force=False)
                # (2026-10 fleet) The SERVER is healthy when ANY node serves traffic -
                # the brain's local node being down must not report the whole fleet down.
                from app.providers.llama.backend_registry import get_registry
                _reg = get_registry()
                if _reg is not None and _reg.total_slots() > 0:
                    ok, err = True, ""
                # catalog = local disk models + every model the fleet serves, filtered
                # by the caller's profile (filenames).
                from ..model_catalog import build_model_catalog
                models = await build_model_catalog(server_provider, user_info if user_info else None)
                await ws.send(json.dumps({
                    "type": "health_ok" if ok else "error",

                    # req_id echoed for the CLIENT persistent control channel (2026-08-20)

                    "req_id": msg.get("req_id"),
                    "models": models,
                    "message": err
                }))

            elif t == "models_request":
                logger.info(f"[SERVER<-CLIENT] Models request via Direct WS from {peer}")
                from ..model_catalog import build_model_catalog
                models = await build_model_catalog(server_provider, user_info if user_info else None)
                await ws.send(json.dumps({
                    "type": "models_response",

                    "req_id": msg.get("req_id"),
                    "models": models
                }))

            elif t == "balance_request":
                # (2026-11 balance chip) Balance of the provider serving the
                # requested model. Gated by the profile flag: users without
                # show_provider_balance never learn the number.
                if not user_info or not user_info.get("show_provider_balance"):
                    await ws.send(json.dumps({
                        "type": "balance_response",
                        "req_id": msg.get("req_id"),
                        "enabled": False,
                        "balance": None,
                    }))
                    continue
                logger.info(f"[SERVER<-CLIENT] Balance request via Direct WS from {peer}: model={msg.get('model', '?')}")
                balance = await server_provider.get_balance_for_model(msg.get("model", "") or "")
                await ws.send(json.dumps({
                    "type": "balance_response",
                    "req_id": msg.get("req_id"),
                    "enabled": True,
                    "balance": balance,
                }))

            elif t == "current_model":
                # (2026-08-23 fix) force=True bypasses the fresh model-state cache so a
                # post-switch verification reports the NEW model immediately.
                # (2026-11 dynamic) route through the fleet-aware method so the "current"
                # model is reported even when the local llama node is down but another
                # backend is serving (dynamic mode).
                logger.info(f"[SERVER<-CLIENT] Current model request via Direct WS from {peer}")
                current = (await server_provider.get_current_model(force=bool(msg.get("force")))) or ""
                await ws.send(json.dumps({
                    "type": "current_model_response",

                    "req_id": msg.get("req_id"),
                    "model": current
                }))

            elif t == "model_switch":
                model_filename = msg.get("model", "")
                logger.info(f"[SERVER<-CLIENT] Model switch request via Direct WS from {peer}: {model_filename}")
                await _handle_model_switch_direct(ws, server_provider, user_info, model_filename, req_id=msg.get("req_id"))

            elif t == "tools_request":
                logger.info(f"[SERVER<-CLIENT] Tools request via Direct WS from {peer}")
                await _handle_tools_request(ws, user_info, server_provider)

            elif t == "client_version_check":
                # CLIENT presents its version stamp; answer with the verdict against OUR hash.
                from app.client_dist.version import version_response
                await ws.send(json.dumps(
                    version_response(msg.get("client_hash"), msg.get("req_id"))
                ))

            elif t in ("client_update_begin", "client_update_next"):
                # CLIENT update stream: the frozen updater pulls the SERVER-owned files
                # one by one over this connection (UpdateSession holds the state).
                from app.client_dist.update_session import update_frame
                update_session, frame = update_frame(update_session, msg)
                await ws.send(json.dumps(frame))

            elif t == "ocr_request":
                # (2026-08-23 revive) LEGACY path: OCR on the SERVER. Kept for older clients
                # that predate CLIENT-local OCR; the CLIENT now runs its own llama instance.
                logger.info(f"[SERVER<-CLIENT] OCR request via Direct WS from {peer}: models={msg.get('ocr_models')}")
                await _handle_ocr_request(ws, msg, server_provider, user_info)

            elif t == "ocr_provision_request":
                logger.info(f"[SERVER<-CLIENT] OCR provision request via Direct WS from {peer}")
                await _handle_ocr_provision_request(ws, msg, user_info)

            elif t == "tokenize_request":
                await _handle_tokenize_request(ws, msg, server_provider)

            elif t == "training_request":
                logger.info(f"[SERVER<-CLIENT] Training request via Direct WS from {peer}: action={msg.get('action', '?')}")
                await _handle_training_request(ws, msg, user_info)

            elif t == "training_download":
                logger.info(f"[SERVER<-CLIENT] Training download via Direct WS from {peer}: {msg.get('filename', '?')}")
                await _handle_training_download(ws, msg, user_info)

            elif t == "training_upload_begin":
                logger.info(f"[SERVER<-CLIENT] Training upload via Direct WS from {peer}: {msg.get('filename', '?')}")
                await _handle_training_upload(ws, msg, user_info)

    except websockets.exceptions.ConnectionClosed as e:
        logger.info(f"[SERVER] Direct WS client {peer} connection closed: {e}")
    except Exception as e:
        logger.error(f"[SERVER] Error handling direct WS client {peer}: {e}", exc_info=True)

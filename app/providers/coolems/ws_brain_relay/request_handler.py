"""Chat-request pipeline for clients relayed through the brain link.

_handle_relay_request() runs each 'request' frame through, in order: resolve the relayed
client's profile (fail-closed), per-client rate limiting ('relay:<client_id>'), per-client
model authorization (exact folder-name match via auth_gateway), owner-scoped stop-event
registration, then enqueue with a RelayTargetSink. Called from connect_to_web_relay()'s
message loop; every denial sends its error frame and returns.
"""

import logging

from app.auth_gateway.model_resolver import is_model_allowed
from ..connection_enforcement import rate_limiter
from config import LLAMA_SERVER_TEMP, PROFILE_DEFAULT_RATE_LIMIT
from .connection import _relay_convs  # shared stop-event tracker for the brain<->relay link
from .relay_handlers import _relay_send, _resolve_relay_client_user_info

logger = logging.getLogger("COOLEMS.Provider.CoolemsServer")


async def _handle_relay_request(ws, server_provider, msg, client_relay_convs):
    # (2026-10-07 split) *client_relay_convs* is the per-link set owned by
    # connect_to_web_relay() - passed explicitly now that this function no longer
    # closes over it (it was a local in the monolith's inline branch).
    # (2026-09-01 S1 fix) resolve the RELAYED CLIENT's profile FIRST. Every
    # authorization decision below (rate limit, model access, tool filtering)
    # uses THIS client's permissions -- never the brain socket's own admin
    # profile. Unresolvable client -> fail-closed denial frame.
    _client_user_info = await _resolve_relay_client_user_info(ws, msg, server_provider)
    if not _client_user_info:
        await _relay_send(ws, {
            "type": "error",
            "message": (f"Request denied for relayed client "
                        f"{(msg.get('_relay_from') or 'unknown')!r} (unresolvable profile)."),
        }, msg.get("_relay_from") or "")
        return
    # --- Rate limit enforcement PER RELAYED CLIENT (S1 fix) ---
    # Old code keyed the bucket on the BRAIN's admin key, so every client
    # behind one relay shared a single bucket. Key 'relay:<client_id>' is
    # unique per client and can never collide with a real API key.
    _rl_key = f"relay:{msg.get('_relay_from') or 'unknown'}"
    _client_max_rate = _client_user_info.get("max_rate_limit", PROFILE_DEFAULT_RATE_LIMIT)
    if not await rate_limiter.allow_request(_rl_key, _client_max_rate):
        logger.warning(
            f"[SERVER] Brain relay rate limit exceeded for client={_rl_key} "
            f"(limit={_client_max_rate}/s)"
        )
        # Notify the offending client through relay instead of silently dropping (Fix #2-c)
        await _relay_send(ws, {
            "type": "error",
            "message": (f"Rate limit exceeded ({_client_max_rate} requests/sec). "
                        f"Slow down or upgrade your profile."),
        }, msg.get("_relay_from") or "")
        return
    # --- Per-client model authorization (S1 fix; fleet 2026-10) ---
    # profiles.json lists the model FILENAMES this role may use; exact, case-insensitive
    # basename matching (no folders, no substrings).
    _req_model = msg.get("model", "")
    if _req_model and not is_model_allowed(_client_user_info, _req_model):
        logger.warning(
            f"[SERVER] Chat request DENIED via relay: model '{_req_model}' "
            f"not allowed for client role={_client_user_info.get('role')} (client={msg.get('_relay_from', '?')})"
        )
        await _relay_send(ws, {
            "type": "error",
            "message": f"Model '{_req_model}' is not available for your profile.",
        }, msg.get("_relay_from") or "")
        return
    logger.info(f"[SERVER<-RELAY] Chat request via relay (client={msg.get('_relay_from', '?')}, role={_client_user_info.get('role')})")
    # (2026-08-20) SERVER-SIDE STOP PROPAGATION for the relay path:
    # register an owner-scoped stop event keyed by the RELAY's client id
    # and hand it to the queued request so llama.cpp generation aborts when
    # the client sends 'stop' or disappears behind the relay.
    _relay_client_id = msg.get("_relay_from") or "unknown"
    _conv_id = msg.get("conv_id", "")
    _stop_ev = _relay_convs.register(_relay_client_id, _conv_id)
    client_relay_convs.add((_relay_client_id, _conv_id))
    # (2026-09-08 multi-chat) ENQUEUE instead of inline await: the relay
    # receive loop returns immediately; frames come back over this shared
    # brain socket tagged with target_client via the request's sink.
    from app.server_queue import ChatRequest, RelayTargetSink, wait_queue
    from app.providers.llama.backend_registry import get_registry

    # Bound before the queue warm-up exists on a fresh boot: wait for it (see
    # server_queue.wait_queue) instead of failing the client's first turn.
    _queue = await wait_queue()
    if _queue is None:
        logger.error("[SERVER] Request queue not initialized - cannot accept relayed chat requests")
        # Server-side failure (the warm-up never published a queue): refund the rate-limit
        # token and mark the frame retryable, so the CLIENT resumes the turn instead of
        # failing it.
        await rate_limiter.refund(_rl_key, _client_max_rate)
        await _relay_send(ws, {
            "type": "error",
            "message": "Server request queue unavailable (internal error). Please retry.",
            "retryable": True,
            "retry_after_sec": 30,
        }, msg.get("_relay_from") or "")
        return
    from ..chat_relay import _filter_tools_by_profile
    from app.providers.llama.thinking import level_or_bool
    _req = ChatRequest(
        owner_key=f"relay:{_relay_client_id}|{_conv_id}",
        user_key=_client_user_info.get("email") or f"relay:{_relay_client_id}",
        max_parallel=int(_client_user_info.get("max_parallel_slots") or 0),
        sink=RelayTargetSink(ws, _relay_client_id),
        model=msg.get("model", ""),
        messages=msg.get("messages", []),
        temperature=msg.get("temperature", LLAMA_SERVER_TEMP),
        # Bool or canonical level; never coerced, a level must survive.
        enable_thinking=level_or_bool(msg.get("enable_thinking")),
        conv_id=_conv_id,
        tools=_filter_tools_by_profile(server_provider, _client_user_info,
                                       msg.get("tools") if msg.get("tools") else None),
        stop_event=_stop_ev,
        user_info=_client_user_info,
    )

    _reg = get_registry()
    if _reg is not None:
        # (2026-11 strata) A client may name the model by the alias id the endpoint
        # reports; re-key it into the queue its workers actually poll.
        _req.model_key = _reg.canonical_model_key(_req.model_key) or _req.model_key
    if _reg is not None and not _reg.model_configured(_req.model_key):
        logger.warning(
            "[SERVER] Relayed request for model=%s (key=%s) has no configured node. Fleet: %s",
            _req.model, _req.model_key or "?", _reg.describe_models(),
        )
        # Server-side unavailability, not the user's fault: refund the token.
        await rate_limiter.refund(_rl_key, _client_max_rate)
        from ..model_catalog import available_models_hint
        hint = await available_models_hint(server_provider, _client_user_info)
        await _relay_send(ws, {
            "type": "error",
            # Kind-aware wording (2026-11): the strata fleet is not a llama node.
            "message": (f"No {_reg.backend_noun()} is serving '{_req.model}' right now. "
                        f"Available: {hint}."),
            "retryable": False,
            "model": _req.model_key,
        }, msg.get("_relay_from") or "")
        return

    _res = await _queue.enqueue(_req)
    if not _res.accepted:
        logger.warning("[SERVER] Relayed chat request rejected (client=%s): %s",
                       _relay_client_id, _res.reason)
        if _res.retryable:
            # Server-side rejection: refund the rate-limit token (no penalty).
            await rate_limiter.refund(_rl_key, _client_max_rate)
        await _relay_send(ws, {
            "type": "error",
            "message": _res.reason,
            "retryable": bool(_res.retryable),
            "retry_after_sec": _res.retry_after_sec,
            "model": _res.model_key,
        }, msg.get("_relay_from") or "")
        return

    # Let the chat know it is waiting behind other requests (per model group).
    if _res.position > 1:
        await _relay_send(ws, {
            "type": "queue_status",
            "conv_id": _conv_id,
            "position": _res.position,
            "model": _res.model_key,
        }, msg.get("_relay_from") or "")

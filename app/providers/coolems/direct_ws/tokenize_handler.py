"""tokenize_request handler: exact token counts for the model actually serving the request."""

import json

from .log import logger


async def _tokenize_for_model(server_provider, model: str, content: str):
    """Exact token count of *content* using the tokenizer of the backend serving *model*.

    Hosted (DeepSeek/OpenAI) and Strata backends expose no /tokenize endpoint, so they
    return None immediately instead of probing a local llama node that is not serving the
    requested model (a refused connect costs ~2 s on this machine). A llama backend that is
    not known-down answers with its own ``provider.tokenize``. A model no backend claims
    falls back to the local provider (legacy single-backend mode).
    """
    if model:
        try:
            from app.providers.llama.backend_registry import get_registry
            reg = get_registry()
            if reg is not None:
                backends = reg.backends_for_model(model)
                if backends:
                    # A model the fleet DOES know: only a llama node owns a tokenizer.
                    # Hosted/Strata endpoints have none, and a configured-but-down llama
                    # node has none either - answer None for both instead of probing an
                    # unrelated local node (a refused connect costs ~2 s here). healthy
                    # None means "not probed yet", so that node is still worth asking.
                    llamas = [b for b in backends
                              if b.kind == "llama" and b.healthy is not False]
                    if not llamas:
                        return None
                    tok = getattr(llamas[0].provider(), "tokenize", None)
                    return await tok(content) if callable(tok) else None
        except Exception as e:
            logger.warning(f"[SERVER] model-aware tokenize lookup failed: {e}")

    # No backend claims this model (legacy single-backend mode): ask the local provider.
    local = server_provider._get_local_provider()
    tok = getattr(local, "tokenize", None)
    if callable(tok):
        return await tok(content)
    return None


async def _handle_tokenize_request(ws, msg, server_provider):
    """Handle tokenize_request from a Direct WS client.

    Protocol:
        CLIENT -> {"type": "tokenize_request", "content": "<text>", "model": "<model>", "req_id": ...}
        SERVER -> {"type": "tokenize_response", "req_id": ..., "tokens": <int|null>}

    Counts tokens with the model's own tokenizer so the client's budget math uses exact
    numbers instead of a chars/4 estimate. ``tokens`` is null when the tokenizer is
    unavailable (deepseek backend / llama down); the client falls back.
    """
    req_id = msg.get("req_id")
    content = msg.get("content", "") or ""
    model = msg.get("model", "") or ""

    tokens = None
    try:
        tokens = await _tokenize_for_model(server_provider, model, content)
    except Exception as e:
        logger.warning(f"[SERVER] tokenize_request failed: {e}")

    await ws.send(json.dumps({
        "type": "tokenize_response",
        "req_id": req_id,
        "tokens": tokens,
    }))

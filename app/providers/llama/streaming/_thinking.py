"""Thinking-policy resolution helpers.

Translate a canonical UI level into the serving node's chat_template_kwargs, and demote a
node whose advertised thinking knob just failed so later requests send nothing.
"""
import logging

from ..thinking import ThinkingPolicy, normalize_mode

logger = logging.getLogger("COOLEMS.Provider.Llama.Streaming")


def _thinking_policy_for(api_url: str, model: str) -> ThinkingPolicy:
    """The thinking policy of the backend that will answer this request.

    Registry-first: the node's /props already says what its baked template accepts. With no
    registry (direct single-node use, tests) the answer is ThinkingPolicy.none() - a guessed
    kwarg on a strict template is an HTTP 400 on every request. Imported lazily to keep the
    import graph acyclic.
    """
    try:
        from ..backend_registry import get_registry
        reg = get_registry()
    except Exception:  # pragma: no cover - defensive
        return ThinkingPolicy.none()
    if reg is None:
        return ThinkingPolicy.none()
    backend = reg.get_for_api_url(api_url)
    if backend is not None:
        return backend.thinking
    return reg.thinking_for_model(model or "")


def _resolve_thinking(api_url: str, model: str, thinking_mode, enable_thinking):
    """(mode, chat_template_kwargs, display) for one request - two separate decisions.

    What the MODEL is told: only from a canonical level, translated by the serving node's
    ThinkingPolicy; no level means no keys, so the model keeps its default and a strict
    template never sees an undeclared variable. Whether reasoning is SHOWN: a level other
    than 'none' shows it, otherwise the boolean decides. enable_thinking may be a bool or a
    level string, so the existing single field carries both.
    """
    mode = normalize_mode(thinking_mode) if thinking_mode not in (None, "") else ""
    if not mode and isinstance(enable_thinking, str):
        mode = normalize_mode(enable_thinking)
    policy = _thinking_policy_for(api_url, model)
    kwargs = policy.kwargs(mode) if mode else {}
    if mode:
        display = mode != "none"
    else:
        display = bool(enable_thinking)
    if mode and not kwargs:
        logger.debug(
            "[THINKING] mode=%s requested but %s/%s exposes no thinking knob "
            "(policy %s: %s) - sending nothing",
            mode, api_url, model or "?", policy.source, policy.hint or "no controls",
        )
    elif kwargs:
        logger.debug("[THINKING] %s/%s -> chat_template_kwargs %s", api_url, model or "?", kwargs)
    if mode and kwargs.get("thinking_budget"):
        logger.info(
            "[THINKING] %s/%s level=%s reasoning capped at %d tokens (thinking_budget)",
            api_url, model or "?", mode, kwargs["thinking_budget"],
        )
    return mode, kwargs, bool(display)


def _demote_thinking(api_url: str, model: str, reason: str, sent_kwargs: dict) -> None:
    """Stop sending thinking keys to a node whose advertised knob just failed.

    A template can declare a knob its build does not honor, and that only surfaces as an
    HTTP 4xx on a real request. On the first rejection the node's policy becomes
    ThinkingPolicy.demote(): later requests carry no thinking keys, the turn succeeds, and
    the catalog/UI shows "Think: n/a" with the reason. Only demoted when we actually sent
    keys, so an unrelated 400 cannot disable thinking for the whole node.
    """
    if not sent_kwargs:
        return
    try:
        from ..backend_registry import get_registry
        reg = get_registry()
    except Exception:  # pragma: no cover - defensive
        return
    if reg is None:
        return
    backend = reg.get_for_api_url(api_url)
    if backend is None:
        return
    if backend.thinking.source == "runtime":
        return                      # already demoted - do not rewrite the reason
    if not backend.thinking.supported:
        return                      # nothing was ever advertised - nothing to demote
    backend.thinking = ThinkingPolicy.demote(backend.thinking, reason)
    logger.warning(
        "[THINKING] %s/%s rejected thinking keys (%s) - demoted to 'not available'; "
        "requests now send none. UI shows 'Think: n/a'. Pin it in the server config's "
        "'thinking' block if the model really supports these controls.",
        backend.label, model or "?", reason,
    )




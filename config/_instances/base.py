"""Shared building blocks for backend-instance loaders (llama / strata / deepseek / openai).

Holds the frozen LlamaServerInstance dataclass and the forgiving JSON-entry validators that
every hand-editable *_servers.json loader uses. Bad input is logged and skipped/ignored - a
hand-edited file must never stop a boot.
"""

import logging
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger("COOLEMS.Config")


@dataclass(frozen=True)
class LlamaServerInstance:
    """One llama-server instance to create/attach at boot.

    name/host/port identify the endpoint. concurrency=None means DISCOVER from
    /props.total_slots; an int is an upper bound. thinking optionally pins what this model's
    thinking controls are instead of chat-template discovery, e.g.
      "thinking": {"efforts": ["low","medium","xhigh"], "default": "medium",
                   "toggle": true, "preserve": true, "hint": "unsloth patch"}
    or the shorthand "thinking": ["low","medium","xhigh"]. Unstated fields stay discovered.
    """
    name: str
    host: str
    port: int
    concurrency: Optional[int] = None
    thinking: Optional[dict] = None

    @property
    def api_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def is_local(self) -> bool:
        """Loopback = the instance WE spawn. Everything else is attach-only."""
        return self.host.strip().lower() in ("127.0.0.1", "localhost", "::1")


def parse_instance_concurrency(entry: dict, loopback: bool, index: int,
                               default_parallel: int, max_concurrency: int) -> Optional[int]:
    """Validate one server-entry 'concurrency' (alias 'parallel') value.

    None on missing/bad input means "discover from /props.total_slots". A local instance with
    None is spawned with --parallel <default_parallel>, then discovery takes over. An explicit
    int is an upper bound and the exact spawn value for a local instance.
    """
    raw = entry.get("concurrency", entry.get("parallel"))
    if raw is None:
        return None

    # bool is a subclass of int in Python - reject it explicitly.
    if isinstance(raw, bool) or not isinstance(raw, int):
        logger.warning(
            "[CONFIG] server entry #%d has an invalid 'concurrency' (%r) - %s", index, raw,
            f"spawning with {default_parallel} slot(s), then discovering from /props"
            if loopback else "will discover it from /props",
        )
        return None

    if raw < 1:
        logger.warning(
            "[CONFIG] server entry #%d has 'concurrency' < 1 (%r) - %s", index, raw,
            f"spawning with {default_parallel} slot(s), then discovering from /props"
            if loopback else "will discover it from /props",
        )
        return None

    if raw > max_concurrency:
        logger.warning(
            "[CONFIG] server entry #%d 'concurrency' %d exceeds LLAMA_MAX_CONCURRENCY=%d - clamped",
            index, raw, max_concurrency,
        )
        return max_concurrency

    return raw


def parse_instance_ctx_per_slot(entry: dict, source: str, index: int) -> Optional[int]:
    """Validate an optional ``ctx_per_slot`` override on a server entry.

    Only a fallback for an endpoint whose /props reports no n_ctx; a reported per-slot context
    always wins. Bad input is logged and ignored - it must never stop a boot.
    """
    raw = entry.get("ctx_per_slot")
    if raw is None:
        return None
    # bool is a subclass of int in Python - reject it explicitly.
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        logger.warning(
            "[CONFIG] %s entry #%d has an invalid 'ctx_per_slot' (%r) - ignored "
            "(the per-slot context comes from /props)", source, index, raw
        )
        return None
    return raw


def parse_thinking(entry: dict, source: str, index: int) -> Optional[dict]:
    """Validate an optional 'thinking' override on a server entry.

    Accepts the shorthand list ["low","medium","xhigh"] or an object
    {efforts, default, toggle, preserve, budget, enforced, emit_only, hint}. Bad input is
    logged and ignored, leaving thinking to chat-template discovery.
    """
    raw = entry.get("thinking")
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        efforts = [str(e).strip().lower() for e in raw if str(e).strip()]
        return {"efforts": efforts} if efforts else None
    if not isinstance(raw, dict):
        logger.warning("[CONFIG] %s entry #%d has an invalid 'thinking' (%r) - ignored "
                       "(expected a list of levels or an object)", source, index, raw)
        return None
    out: dict = {}
    efforts = raw.get("efforts", raw.get("values"))
    if isinstance(efforts, (list, tuple)):
        cleaned = [str(e).strip().lower() for e in efforts if str(e).strip()]
        if cleaned:
            out["efforts"] = cleaned
    elif efforts is not None:
        logger.warning("[CONFIG] %s entry #%d 'thinking.efforts' is not a list (%r) - ignored",
                       source, index, efforts)
    for key in ("default", "hint"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip().lower() if key == "default" else val.strip()
    for key in ("toggle", "preserve", "budget", "enforced", "emit_only"):
        val = raw.get(key)
        if isinstance(val, bool):
            out[key] = val
    budgets = raw.get("budgets")
    if isinstance(budgets, dict):
        clean: dict = {}
        for k, v in budgets.items():
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                logger.warning("[CONFIG] %s entry #%d 'thinking.budgets.%s' is not a "
                               "non-negative int (%r) - that level stays uncapped",
                               source, index, k, v)
                continue
            clean[str(k).strip().lower()] = v
        if clean:
            out["budgets"] = clean
    elif budgets is not None:
        logger.warning("[CONFIG] %s entry #%d 'thinking.budgets' is not an object (%r) "
                       "- ignored (global LLAMA_THINKING_BUDGET applies)", source, index, budgets)
    return out or None


def bearer_headers(api_key: Optional[str]) -> Optional[dict]:
    """Bearer auth headers for an endpoint, or None when no key is configured."""
    key = (api_key or "").strip()
    if not key:
        return None
    return {"Authorization": f"Bearer {key}"}
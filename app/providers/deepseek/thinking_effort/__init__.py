"""Per-model thinking mechanisms for the DeepSeek provider - one file per generation.

DeepSeek's generations disagree on how reasoning is controlled, so each keeps its own
module here instead of being merged into one default:

* v3.py  V3-era models: thinking.type toggle + low/high/max ladder, documented mapping
         none->disabled, low->low, medium->high, high->max.
* v4.py  V4 models (deepseek-flash / deepseek-v4-pro): same request shape but their OWN
         reported supported_levels/default_level are read per model; kept separate so
         future V4 wire changes touch ONE module.

Each module exposes:
    EFFORTS                tuple of that family's real wire vocabulary, cheapest first
    build(meta, override)  -> ThinkingPolicy from one /models entry
    thinking_body(policy, mode) -> the request body keys for one canonical level

detect(model_id) routes a model id to the right generation module by name prefix and
returns None when nothing matches - then the caller falls back to the generic builder
rather than guess. Adding a new generation means adding ONE file here plus routing it
in detect().
"""

from __future__ import annotations

# One entry per supported generation; order matters only for overlap resolution.
_MODULES = ("v4", "v3")

# The shared effort vocabulary across all DeepSeek families (for logs/fallbacks).
DEEPSEEK_EFFORTS = ("low", "high", "max")


def detect(model_id: str):
    """The generation module handling one model id, or None when unknown.

    Routing is by model-id prefix against each module's MATCHERS_NAME; an unmatched id
    returns None so the caller can fall back to the generic policy rather than guess.
    """
    mid = (model_id or "").strip().lower()
    for mod_name in _MODULES:
        mod = _load(mod_name)
        if any(mid.startswith(m) for m in mod.MATCHERS_NAME):
            return mod.build
    return None


def _load(mod_name: str):
    """Import one generation module lazily (keeps package import cheap and test-friendly)."""
    import importlib
    return importlib.import_module(f".{mod_name}", __name__)


__all__ = ["detect", "DEEPSEEK_EFFORTS"]
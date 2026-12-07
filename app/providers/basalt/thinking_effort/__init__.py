"""Basalt per-model thinking mechanisms - one file per supported model family.

The Basalt dialects disagree on HOW reasoning is controlled, so each family keeps its
own approach here instead of being merged into one default policy:

* qwen4.py   Qwen4 encoder: effort words only (xhigh/high/low/off); 'off' is a level
             that switches thinking off by itself; any toggle paired with an effort
             word is refused ("conflict thinking settings", HTTP 400).
* qwen3x.py  Qwen3.x Jinja dialect: enable_thinking toggle (never paired with an
             effort); efforts low/medium/xhigh where frontend 'high'/'max' mean xhigh.

Each module exposes:
    MATCHERS_SOURCE / MATCHERS_NAME  substrings identifying this family in the /props
                                     chat_template source string and/or model name
    build(...)                       -> ThinkingPolicy for that family (imported lazily
                                       from app.providers.llama.thinking)

detect(props, model_name) routes a node's /props to the right module and returns None
when no known family matches - then the caller falls back to GGUF template discovery.
Adding a new model means adding ONE file here plus one line in _MODULES below.
"""

from __future__ import annotations

from typing import Optional

# One entry per supported family; order matters only for overlap resolution.
_MODULES = ("qwen4", "qwen3x")


def detect(props: dict, *, model_name: str = "") -> Optional[object]:
    """The ThinkingPolicy for a Basalt-style /props payload, or None when unknown.

    Only called when props carries the `basalt` key (the routing decision lives in
    ThinkingPolicy.from_props). Matching uses the dialect source string Basalt reports
    as chat_template plus the model name; an unmatched payload returns None so the
    caller can fall back to template discovery rather than guess.
    """
    source = str((props or {}).get("chat_template") or "").lower()
    low_name = (model_name or "").lower()
    for mod_name in _MODULES:
        mod = _load(mod_name)
        if any(m in source for m in mod.MATCHERS_SOURCE) or \
           any(m in low_name for m in mod.MATCHERS_NAME):
            return mod.build(model_name=model_name)
    return None


def _load(mod_name: str):
    """Import one family module lazily (keeps package import cheap and test-friendly)."""
    import importlib
    return importlib.import_module(f".{mod_name}", __name__)


__all__ = ["detect"]
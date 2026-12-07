"""Per-model thinking mechanisms for the OpenAI provider - one file per family.

OpenAI's families disagree on how reasoning is controlled, so each keeps its own module
here instead of being merged into one default:

* gpt.py      GPT families (gpt-4o .. gpt-6): top-level reasoning_effort low/medium/high,
              identity mapping; classic families take no reasoning key at all.
* o_series.py o1/o3/o4-mini: same knob but tools must route via /v1/responses and
              reasoning_effort='none' is rejected - 'none' sends no key.

Each module exposes:
    EFFORTS         tuple of that family's real wire vocabulary, cheapest first
    build(meta, override)  -> ThinkingPolicy for one model metadata row
    thinking_body(policy, mode) -> the request body keys for one canonical level

detect(model_id) routes a model id to the right family module using wire_profiles
(the single source of truth for family prefixes); unknown ids get safe defaults.
Adding a new family means adding ONE file here plus routing it in detect().
"""

from __future__ import annotations

from typing import Optional

# One entry per supported family; order matters only for overlap resolution.
_MODULES = ("gpt", "o_series")

# The shared effort vocabulary across all OpenAI families (for logs/fallbacks).
OPENAI_EFFORTS = ("low", "medium", "high")


def detect(model_id: str):
    """The family module handling one model id, or None when nothing matches.

    Routing reuses wire_profiles.family_for (longest non-digit prefix wins), so the
    family table stays the single source of truth; an unmatched id returns None and
    the caller falls back to the classic shape rather than guess.
    """
    from ..wire_profiles import family_for
    family = family_for(model_id)
    if not family:
        return None
    mod_name = "o_series" if family.startswith("o") else "gpt"
    return _load(mod_name)


def _load(mod_name: str):
    """Import one family module lazily (keeps package import cheap and test-friendly)."""
    import importlib
    return importlib.import_module(f".{mod_name}", __name__)


__all__ = ["detect", "OPENAI_EFFORTS"]
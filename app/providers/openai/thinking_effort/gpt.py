"""GPT families on OpenAI - top-level reasoning_effort, identity level mapping.

Mechanism (verified against api.openai.com and wire_profiles.py):
* Every reasoning GPT family (gpt-5 / gpt-5.x / gpt-6) takes a TOP-LEVEL
  reasoning_effort with the vocabulary low/medium/high; a nested text.format body is
  rejected ("Unknown parameter: 'text'"). There is no off switch word - 'none' simply
  sends no reasoning key and the model keeps its own default.
* Classic non-reasoning families (gpt-4o, gpt-4.1) take NO reasoning key at all.
* Canonical UI levels map identically here: none -> no key, low/medium/high -> same words.
"""

from __future__ import annotations

from .base import rank_efforts

# The GPT reasoning families' real wire vocabulary, cheapest first.
EFFORTS = ("low", "medium", "high")

# Canonical level -> GPT effort spelling (identity for the shared levels).
_LEVEL_TO_EFFORT = {"low": "low", "medium": "medium", "high": "high"}


def build(meta: dict, override=None):
    """The ThinkingPolicy for one GPT-family model from its static metadata row."""
    from ..thinking import OpenAIThinkingPolicy
    meta = meta or {}
    supported = [str(e).strip().lower() for e in (meta.get("efforts") or [])
                 if str(e).strip()]
    ordered = rank_efforts(supported)
    ordered = [e for e in EFFORTS if e in ordered] + \
              [e for e in ordered if e not in EFFORTS]
    default = str(meta.get("default") or "").strip().lower()
    hint = "" if ordered else "this model reports no effort levels - no " \
                              "reasoning_effort is sent"
    policy = OpenAIThinkingPolicy(toggle=False, efforts=tuple(ordered), default=default,
                                  budget=False, source="openai-gpt", hint=hint,
                                  placement=meta.get("placement") or "top")
    return OpenAIThinkingPolicy.from_override(override, policy) if override else policy


def thinking_body(policy, mode: str) -> dict:
    """The OpenAI body keys for one canonical level; {} sends no reasoning keys."""
    if not hasattr(policy, "placement"):
        return {}
    mode = policy.normalize(mode)
    if not mode or mode == "none":
        return {}
    effort = policy.map(mode)
    return {"reasoning_effort": effort} if effort else {}
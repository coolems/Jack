"""DeepSeek V4 models - same toggle/effort shape as V3 but a different ladder.

Mechanism (verified against the deployed deepseek-flash / deepseek-v4-pro endpoints):
* The request shape matches V3 (thinking.type + reasoning_effort), but these models
  report their OWN effort.supported_levels - typically ["low","high","max"] with
  default_level "high". Nothing here assumes V3's mapping blindly: build() reads each
  model's reported levels and map() falls back to nearest-ranked when a canonical
  level has no literal spelling on this ladder.
* Kept as its own file so future V4 wire changes (new words, new defaults) touch ONE
  module without disturbing the V3-era behaviour.
"""

from __future__ import annotations

from .base import rank_efforts

# The V4 wire vocabulary seen on live endpoints, cheapest first.
EFFORTS = ("low", "high", "max")
DEFAULT = "high"

# Model-id prefixes this generation answers for (checked before v3's catch-all).
MATCHERS_NAME = ("deepseek-v4", "deepseek-flash")

# Canonical level -> DeepSeek effort spelling (same identity-ish shape as V3).
_LEVEL_TO_EFFORT = {"low": "low", "medium": "high", "high": "max"}


def build(meta: dict, override=None):
    """The ThinkingPolicy for one V4 model from its /models entry."""
    from ..thinking import DeepSeekThinkingPolicy
    effort = (meta or {}).get("effort") or {}
    supported = [str(e).strip().lower() for e in (effort.get("supported_levels") or [])
                 if str(e).strip()]
    ordered = rank_efforts(supported)
    ordered = [e for e in EFFORTS if e in ordered] + \
              [e for e in ordered if e not in EFFORTS]
    default = str(effort.get("default_level") or "").strip().lower() or DEFAULT
    hint = "" if ordered else "this model reports no effort levels - only " \
                              "thinking.type is sent"
    policy = DeepSeekThinkingPolicy(toggle=True, efforts=tuple(ordered), default=default,
                                    budget=False, source="deepseek-v4", hint=hint)
    return DeepSeekThinkingPolicy.from_override(override, policy) if override else policy


def thinking_body(policy, mode: str) -> dict:
    """The DeepSeek body keys for one canonical level; {} sends no thinking keys."""
    mode = getattr(policy, "normalize", lambda m: m)(mode) if hasattr(policy, "normalize") else mode
    if not mode:
        return {}
    if mode == "none":
        return {"thinking": {"type": "disabled"}} if policy.toggle else {}
    body: dict = {"thinking": {"type": "enabled"}} if policy.toggle else {}
    effort = policy.map(mode)
    if effort:
        body["reasoning_effort"] = effort
    return body
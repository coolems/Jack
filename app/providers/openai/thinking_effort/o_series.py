"""o-series on OpenAI - top-level reasoning_effort with tools routed to /v1/responses.

Mechanism (verified against api.openai.com and wire_profiles.py TOOLS_RESPONSES):
* o1/o3/o4-mini take a TOP-LEVEL reasoning_effort (low/medium/high), same knob as the
  gpt-5 families, but they reject function tools in /v1/chat/completions outright even
  with reasoning_effort omitted - tool calls must go through /v1/responses instead.
* They do not accept reasoning_effort='none'; 'none' therefore sends NO key at all.
* Level mapping is identity: low/medium/high mean exactly that here.
"""

from __future__ import annotations

EFFORTS = ("low", "medium", "high")

# Canonical level -> o-series effort spelling (identity).
_LEVEL_TO_EFFORT = {"low": "low", "medium": "medium", "high": "high"}


def build(meta: dict, override=None):
    """The ThinkingPolicy for one o-series model from its static metadata row."""
    from ..thinking import OpenAIThinkingPolicy
    meta = meta or {}
    supported = [str(e).strip().lower() for e in (meta.get("efforts") or [])
                 if str(e).strip()]
    ordered = tuple(e for e in EFFORTS if e in supported) + \
              tuple(e for e in supported if e not in EFFORTS)
    default = str(meta.get("default") or "").strip().lower()
    hint = "" if ordered else "this model reports no effort levels - no " \
                              "reasoning_effort is sent"
    policy = OpenAIThinkingPolicy(toggle=False, efforts=ordered, default=default,
                                  budget=False, source="openai-o-series", hint=hint,
                                  placement="top")
    return OpenAIThinkingPolicy.from_override(override, policy) if override else policy


def thinking_body(policy, mode: str) -> dict:
    """The OpenAI body keys for one canonical level; {} sends no reasoning keys.

    'none' never becomes an explicit key: o-series reject reasoning_effort='none'.
    """
    if not hasattr(policy, "placement"):
        return {}
    mode = policy.normalize(mode)
    if not mode or mode == "none":
        return {}
    effort = policy.map(mode)
    return {"reasoning_effort": effort} if effort else {}
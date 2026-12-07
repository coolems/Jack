"""Qwen3.x on Basalt - Jinja-dialect thinking control via an enable_thinking toggle.

Mechanism (verified against providers/basalt/code/serve/models/__init__.py Dialect +
serve/chat_template.jinja):
* A REAL Jinja template decides everything. Off-switch is enable_thinking:false ALONE -
  there is NO 'off' effort word in this dialect, and pairing the toggle with an effort
  value must be avoided (the frontend reads the toggle only while thinking is enabled).
* Accepted effort spellings are low/medium/xhigh; the base Dialect.effort_level rewrites
  BOTH 'high' and 'max' to 'xhigh', so canonical 'high' means the top tier here.
* preserve_thinking is supported.
"""

from __future__ import annotations

# Substrings identifying this family in Basalt's /props payload.
# chat_template arrives as e.g. "frontend.ChatTemplate(chat_template.jinja)".
MATCHERS_SOURCE = ("chattemplate",)
MATCHERS_NAME = ("qwen",)

# The dialect's wire vocabulary, cheapest first.
EFFORTS = ("low", "medium", "high", "xhigh")
DEFAULT = "xhigh"


def build(*, model_name: str = ""):
    """The ThinkingPolicy for one Qwen3.x/Basalt node."""
    from ...llama.thinking import ThinkingPolicy
    return ThinkingPolicy(
        toggle=True,
        efforts=EFFORTS,
        default=DEFAULT,
        preserve=True,
        source="basalt-jinja",
        hint="Basalt Qwen3.x Jinja dialect: enable_thinking switches it, never "
             "paired with an effort word; 'high'/'max' mean 'xhigh' here")
"""Qwen4 on Basalt - effort-word-only thinking control over the encoder's vocabulary.

Mechanism (verified against serve/models/qwen4_encoding.py + qwen4.py):
* NO Jinja template exists at all; prompts come from Qwen's own encoder. Basalt's
  /props therefore reports chat_template as the dialect source string
  "qwen4 encoder (serve/models/qwen4_encoding.py)".
* The ONLY request knob is reasoning_effort with the encoder's exact vocabulary
  SUPPORTED_REASONING_EFFORTS = ("xhigh", "high", "low", "off"). There is no medium:
  the dialect maps medium->high before rendering, but Jack sends real words only.
* 'off' turns thinking off BY ITSELF. Pairing it with enable_thinking (either value)
  raises "conflict thinking settings" -> HTTP 400, so a toggle key is NEVER sent here.
* preserve_thinking is supported by the dialect.
"""

from __future__ import annotations

from .base import OFF_EFFORT

# Substrings identifying this family in Basalt's /props payload.
MATCHERS_SOURCE = ("qwen4_enco",)          # "qwen4 encoder (serve/models/qwen4_encoding.py)"
MATCHERS_NAME = ("qwen4",)

# The encoder's real wire vocabulary, cheapest first ('off' handled separately).
EFFORTS = ("low", "high", "xhigh")


def build(*, model_name: str = ""):
    """The ThinkingPolicy for one Qwen4/Basalt node."""
    from ...llama.thinking import ThinkingPolicy
    return ThinkingPolicy(
        toggle=False,
        efforts=(*EFFORTS, OFF_EFFORT),
        preserve=True,
        source="basalt-qwen4",
        hint="Basalt Qwen4 encoder: reasoning_effort xhigh/high/low/off only - "
             "'off' alone switches thinking off; no toggle key is ever sent")
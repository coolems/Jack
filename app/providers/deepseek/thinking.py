"""DeepSeek thinking policy - thin re-export over the per-generation modules in thinking_effort/.

The actual mechanisms live in ONE file per generation under deepseek/thinking_effort/
(v3.py for V3-era models, v4.py for deepseek-v4-pro / deepseek-flash), so generations
never get merged into one default and a new generation is added by adding ONE module
there. This shim keeps the historical import paths working: DeepSeekThinkingPolicy,
DEEPSEEK_EFFORTS and thinking_body keep their names; detect(model_id) routes each model
to its generation builder, falling back to the generic V3 shape when nothing matches.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from ..llama.thinking import ThinkingPolicy, normalize_mode
from .thinking_effort import DEEPSEEK_EFFORTS, detect
from .thinking_effort.v3 import _LEVEL_TO_EFFORT as DS_LEVEL_MAP


class DeepSeekThinkingPolicy(ThinkingPolicy):
    """Thinking capability of one DeepSeek model, built through its generation module.

    toggle=True because thinking.type is a real switch; efforts come from the model's
    effort.supported_levels. No token-budget knob exists, so budget stays False.
    """

    def map(self, mode: str) -> Optional[str]:
        """This generation's spelling for a canonical level, or None when it has none."""
        mode = self.normalize(mode)
        if not mode or mode == "none":
            return None
        wanted = DS_LEVEL_MAP.get(mode)  # shared identity-ish maps across generations today
        if wanted and wanted in self.efforts:
            return wanted
        if not self.efforts:
            return None
        # A model with an unexpected level list: take the closest one we do have.
        ranked = [e for e in DEEPSEEK_EFFORTS if e in self.efforts]
        if not ranked:
            return None
        if mode == "high":
            return ranked[-1]
        if mode == "low":
            return ranked[0]
        return ranked[len(ranked) // 2] if len(ranked) > 1 else ranked[0]

    @staticmethod
    def normalize(mode: str) -> str:
        return normalize_mode(mode)

    @classmethod
    def from_model(cls, meta: dict, override: Optional[dict] = None,
                   model_id: str = "") -> "DeepSeekThinkingPolicy":
        """Build from one /models entry ({effort: {supported_levels, default_level}}).

        The generation module (detected from model_id) owns the build; no match means
        the generic V3-era builder. No effort block means the model says nothing about
        reasoning: still toggle-capable, but no effort levels are sent.
        """
        builder = detect(model_id) or _v3().build
        policy = builder(meta, override)
        return cls(toggle=policy.toggle, efforts=policy.efforts, default=policy.default,
                   budget=False, source=policy.source, hint=policy.hint)

    def levels(self) -> List[str]:
        """Canonical levels to offer: none + every level this model can be told."""
        out = ["none"] if self.can_disable else []
        for mode in ("low", "medium", "high"):
            if self.map(mode) is not None:
                out.append(mode)
        return out or ["none", "medium"]

    @classmethod
    def merge(cls, policies: Sequence[ThinkingPolicy]) -> "DeepSeekThinkingPolicy":
        """One policy for a model served by several endpoints: the INTERSECTION.

        ThinkingPolicy.merge builds a plain ThinkingPolicy, which would lose DeepSeek's
        level mapping, so the result is rebuilt here from the shared effort intersection.
        """
        live = [p for p in policies if p is not None]
        if not live:
            return cls.from_model({})
        if len(live) == 1:
            return live[0]
        common = set(live[0].efforts)
        for p in live[1:]:
            common &= set(p.efforts)
        ordered = [e for e in DEEPSEEK_EFFORTS if e in common]
        ordered += [e for e in common if e not in ordered]
        return cls(toggle=all(p.toggle for p in live), efforts=ordered,
                   default=live[0].default, budget=False, source="merged",
                   hint=live[0].hint)


def thinking_body(policy: ThinkingPolicy, mode: str) -> Dict:
    """The DeepSeek body keys for one canonical level; {} sends no thinking keys.

    Routed through the generation module that owns this policy's source ('deepseek-v4'
    vs 'deepseek-v3'); an unknown source keeps the V3-era shape.
    """
    if getattr(policy, "source", "") == "deepseek-v4":
        from .thinking_effort.v4 import thinking_body as v4_body
        return v4_body(policy, mode)
    from .thinking_effort.v3 import thinking_body as v3_body
    return v3_body(policy, mode)


def effort_levels(policy: ThinkingPolicy) -> Sequence[str]:
    """The model's own effort spellings (for logs)."""
    return tuple(policy.efforts)


def _v3():
    """Lazy import of the V3-era generation module (used when nothing matches)."""
    from . import thinking_effort
    return thinking_effort._load("v3")
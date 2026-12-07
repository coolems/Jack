"""OpenAI thinking policy - thin re-export over the per-family modules in thinking_effort/.

The actual mechanisms live in ONE file per model family under openai/thinking_effort/
(gpt.py for gpt-4o..gpt-6, o_series.py for o1/o3/o4-mini), so families never get merged
into one default and a new family is added by adding ONE module there. This shim keeps
the historical import paths working: OpenAIThinkingPolicy, OPENAI_EFFORTS and
thinking_body keep their names; the level mapping now comes from the family module
detected via wire_profiles.family_for(model_id).
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from ..llama.thinking import ThinkingPolicy, normalize_mode
from .thinking_effort import OPENAI_EFFORTS, detect
from .thinking_effort.gpt import _LEVEL_TO_EFFORT as GPT_LEVEL_MAP


class OpenAIThinkingPolicy(ThinkingPolicy):
    """Thinking capability of one OpenAI model, built through its family module.

    placement is kept for shape compatibility; reasoning_effort is always sent
    top-level, so only "top" is meaningful. No token-budget knob exists, so budget
    stays False.
    """

    def __init__(self, *, placement: str = "top", **kwargs):
        super().__init__(**kwargs)
        self.placement = "top"

    def map(self, mode: str) -> Optional[str]:
        """This family's spelling for a canonical level, or None when it has none."""
        mode = self.normalize(mode)
        if not mode or mode == "none":
            return None
        wanted = GPT_LEVEL_MAP.get(mode)  # identity maps shared by every family today
        if wanted and wanted in self.efforts:
            return wanted
        if not self.efforts:
            return None
        # A model with an unexpected level list: take the closest one we do have.
        ranked = [e for e in OPENAI_EFFORTS if e in self.efforts]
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
                   model_id: str = "") -> "OpenAIThinkingPolicy":
        """Build from one static metadata row ({efforts, default, placement}).

        The family module (detected from model_id via wire_profiles) owns the build;
        no model id means the generic GPT builder. No efforts means the model says
        nothing about reasoning: still display-capable, but no effort levels are sent.
        """
        mod = detect(model_id) if model_id else None
        policy = (mod.build if mod else _gpt().build)(meta, override)
        return cls(toggle=policy.toggle, efforts=policy.efforts, default=policy.default,
                   budget=False, source=policy.source, hint=policy.hint,
                   placement=getattr(policy, "placement", "top"))

    def levels(self) -> List[str]:
        """Canonical levels to offer: every level this model can be told."""
        out = []
        for mode in ("low", "medium", "high"):
            if self.map(mode) is not None:
                out.append(mode)
        return out or ["none"]

    @classmethod
    def merge(cls, policies: Sequence[ThinkingPolicy]) -> "OpenAIThinkingPolicy":
        """One policy for a model served by several endpoints: the INTERSECTION.

        ThinkingPolicy.merge builds a plain ThinkingPolicy, which would lose OpenAI's
        level mapping and placement, so the result is rebuilt here from the shared
        effort intersection.
        """
        live = [p for p in policies if p is not None]
        if not live:
            return cls.from_model({})
        if len(live) == 1:
            return live[0]
        common = set(live[0].efforts)
        for p in live[1:]:
            common &= set(p.efforts)
        ordered = [e for e in OPENAI_EFFORTS if e in common]
        ordered += [e for e in common if e not in ordered]
        return cls(toggle=all(p.toggle for p in live), efforts=ordered,
                   default=live[0].default, budget=False, source="merged",
                   hint=live[0].hint, placement=getattr(live[0], "placement", "top"))


def thinking_body(policy: ThinkingPolicy, mode: str) -> Dict:
    """The OpenAI body keys for one canonical level; {} sends no reasoning keys.

    Routed through the family module that owns this policy's source ('openai-o-series'
    vs 'openai-gpt'); an unknown source keeps the classic top-level shape.
    """
    if getattr(policy, "source", "") == "openai-o-series":
        from .thinking_effort.o_series import thinking_body as o_body
        return o_body(policy, mode)
    from .thinking_effort.gpt import thinking_body as gpt_body
    return gpt_body(policy, mode)


def effort_levels(policy: ThinkingPolicy) -> Sequence[str]:
    """The model's own effort spellings (for logs)."""
    return tuple(policy.efforts)


def _gpt():
    """Lazy import of the GPT family module (used when no model id is known)."""
    from . import thinking_effort
    return thinking_effort._load("gpt")
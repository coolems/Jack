"""Shared mutable figures for one agentic ReAct loop run.

The token-budget chain (``budget.TokenBudget``) and the loop body both read/write these
fields, so they live on one dataclass instead of being threaded as ~14 locals.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class LoopState:
    # token budget figures (refreshed every iteration)
    token_limit: int = 0
    window_tokens: int = 0
    est_tools_tokens: int = 0
    current_tokens: int = 0
    guardian_limit: int = 0

    # tool schema used for the token estimate
    tools_for_est: List[Dict[str, Any]] = field(default_factory=list)

    # server-truth token anchor (overhead form)
    anchor_overhead: int = 0
    anchor_set: bool = False
    # True once the start-of-turn calibration was attempted (its answer - exact count or
    # None - is final for this run: an unavailable tokenizer is not re-asked every iteration)
    seed_attempted: bool = False
    stats_without_prompt_logged: bool = False
    prev_tokens: Optional[int] = None

    # token warning / context guardian
    token_warning_sent: bool = False
    guardian_armed: bool = True
    context_guardian_injections: int = 0

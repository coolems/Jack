"""Per-turn (and per-sub-agent) runtime context for agentic runs (2026-12-15 M7).

Before this module the mutable state of a turn lived in several process globals
(attachments dict, context-window global, shared ``config.ollama_tools`` list) and the
loop returned only a string. Two concurrent loops - or a future sub-agent nested in the
same task - could therefore overwrite each other's images, budget window or tool schema,
and the caller could not learn why/how the run ended.

``AgentTurnContext`` owns one run's state:

* ``working_root`` / ``attachments`` - published per task through ContextVars with reset
  tokens (nested activate/deactivate restores the parent turn, never clears it);
* ``tool_schema`` - the turn-private schema list (built from the config seed, grown by
  request_tools / markup recovery without mutating the shared config);
* ``sink`` / ``cycle`` / ``session_timer`` / ``steer_source`` - the turn's I/O objects;
* ``state`` - the LoopState used by the token-budget chain;
* ``usage`` / ``outcome`` - counters and the structured result of the run.

``config`` stays the immutable input description; the context is the mutable run.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from client_config import context_window_scope, get_context_window, reset_context_window_scope
from .state import LoopState


@dataclass
class TurnUsage:
    """Token/call counters accumulated by one run."""

    provider_calls: int = 0
    tool_calls: int = 0
    prompt_tokens: int = 0          # last prompt size reported by the backend
    total_prompt_tokens: int = 0    # sum of prompt sizes across provider calls
    generated_tokens: int = 0       # sum of generated tokens across provider calls


@dataclass
class RunOutcome:
    """Structured result of one run_react_loop call."""

    final_response: str
    stop_reason: str
    iterations: int = 0
    messages: int = 0
    usage: TurnUsage = field(default_factory=TurnUsage)

    def __str__(self) -> str:
        return self.final_response


@dataclass
class AgentTurnContext:
    """Mutable state of one agentic turn/sub-agent run."""

    config: Any = None
    conversation_id: Optional[str] = None
    working_root: Optional[str] = None
    owner_ip: Optional[str] = None
    attachments: Dict[str, str] = field(default_factory=dict)
    tool_schema: List[Dict[str, Any]] = field(default_factory=list)
    sink: Any = None
    cycle: Any = None
    session_timer: Any = None
    steer_source: Any = None
    context_window: Optional[int] = None
    state: LoopState = field(default_factory=LoopState)
    usage: TurnUsage = field(default_factory=TurnUsage)
    outcome: Optional[RunOutcome] = None
    _activation_stack: List[list] = field(default_factory=list, repr=False)

    @classmethod
    def from_config(cls, config: Any, working_root: Optional[str] = None,
                    owner_ip: Optional[str] = None) -> "AgentTurnContext":
        """Build a context from a mode config, copying mutable inputs (never aliasing them)."""
        seed = list(getattr(config, "ollama_tools", None) or [])
        image_data = list(getattr(config, "image_data", None) or [])
        image_paths = list(getattr(config, "image_paths", None) or [])
        attachments = {}
        if image_data and image_paths:
            try:
                from tools.utils import build_turn_attachments
                attachments = build_turn_attachments(image_data, image_paths)
            except Exception:
                attachments = {}
        if working_root is None:
            try:
                from tools.utils import get_published_working_root
                working_root = get_published_working_root()
            except Exception:
                working_root = None
        conversation_id = getattr(config, "conversation_id", None)
        if owner_ip is None:
            try:
                from app.utils.common import get_conversation_owner_ip
                owner_ip = get_conversation_owner_ip(conversation_id)
            except Exception:
                owner_ip = None
        ctx = cls(
            config=config,
            conversation_id=conversation_id,
            working_root=working_root,
            owner_ip=owner_ip,
            attachments=attachments,
            tool_schema=seed,
            sink=getattr(config, "websocket", None),
            cycle=getattr(config, "cycle", None),
            session_timer=getattr(config, "session_timer", None),
            steer_source=getattr(config, "steer_source", None),
            context_window=get_context_window(),
        )
        ctx.state.tools_for_est = ctx.tool_schema
        return ctx

    def bind_config(self, config: Any) -> None:
        """Make *config* point at this context (helpers resolve schema via config.turn_context)."""
        self.config = config
        try:
            config.turn_context = self
        except Exception:
            pass

    def set_tool_schema(self, new_schema: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Replace the turn-private schema; the shared config seed is never mutated."""
        self.tool_schema = list(new_schema or [])
        self.state.tools_for_est = self.tool_schema
        return self.tool_schema

    def record_provider_stats(self, stats: Any) -> Dict[str, int]:
        """Fold one provider stats frame into the turn usage counters."""
        self.usage.provider_calls += 1
        prompt = int(getattr(stats, "prompt_tokens", 0) or 0) if stats else 0
        generated = int(getattr(stats, "generated_tokens", 0) or 0) if stats else 0
        if prompt > 0:
            self.usage.prompt_tokens = prompt
            self.usage.total_prompt_tokens += prompt
        self.usage.generated_tokens += generated
        window = int(getattr(stats, "context_window", 0) or 0) if stats else 0
        if window > 0:
            self.context_window = window  # keep the snapshot current for nested re-activation
        return {"prompt_tokens": prompt, "generated_tokens": generated}

    def record_tool_calls(self, count: int) -> None:
        self.usage.tool_calls += max(0, int(count or 0))

    # ---- ContextVar activation (nested-safe, task-local) ----

    def activate(self) -> list:
        """Publish working root, attachments and window override for this task.

        Returns an opaque tokens list for deactivate(); calls nest (agentic_mode wraps the
        whole turn, run_react_loop wraps its body), and reset restores the previous values
        instead of clearing them - so a sub-agent never destroys its parent's context.
        """
        tokens = []
        if self.working_root is not None:
            try:
                from tools.utils import working_root_scope
                tokens.append(("working_root", working_root_scope(self.working_root)))
            except Exception:
                pass
        if self.owner_ip is not None:
            try:
                from tools.utils import owner_ip_scope
                tokens.append(("owner_ip", owner_ip_scope(self.owner_ip)))
            except Exception:
                pass
        try:
            from tools.utils import turn_attachments_scope
            tokens.append(("attachments", turn_attachments_scope(self.attachments)))
        except Exception:
            pass
        tokens.append(("context_window", context_window_scope(self.context_window)))
        self._activation_stack.append(tokens)
        return tokens

    def deactivate(self, tokens: Optional[list] = None) -> None:
        """Restore the ContextVars published by activate() (reverse order)."""
        if tokens is None:
            if not self._activation_stack:
                return
            tokens = self._activation_stack.pop()
        elif self._activation_stack and self._activation_stack[-1] is tokens:
            self._activation_stack.pop()
        for kind, token in reversed(tokens):
            try:
                if kind == "working_root":
                    from tools.utils import reset_working_root_scope
                    reset_working_root_scope(token)
                elif kind == "owner_ip":
                    from tools.utils import reset_owner_ip_scope
                    reset_owner_ip_scope(token)
                elif kind == "attachments":
                    from tools.utils import reset_turn_attachments_scope
                    reset_turn_attachments_scope(token)
                elif kind == "context_window":
                    reset_context_window_scope(token)
            except Exception:
                pass


def schema_of(owner: Any) -> List[Dict[str, Any]]:
    """Return the LIVE schema list for a context, a context-bound config, or a plain config."""
    if isinstance(owner, AgentTurnContext):
        return owner.tool_schema
    ctx = getattr(owner, "turn_context", None)
    if isinstance(ctx, AgentTurnContext):
        return ctx.tool_schema
    return getattr(owner, "ollama_tools", None) or []


def set_schema(owner: Any, new_schema: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Replace the live schema on a context / context-bound config, else on a plain config."""
    new_list = list(new_schema or [])
    if isinstance(owner, AgentTurnContext):
        return owner.set_tool_schema(new_list)
    ctx = getattr(owner, "turn_context", None)
    if isinstance(ctx, AgentTurnContext):
        return ctx.set_tool_schema(new_list)
    owner.ollama_tools = new_list
    return new_list


__all__ = [
    "AgentTurnContext",
    "RunOutcome",
    "TurnUsage",
    "schema_of",
    "set_schema",
]

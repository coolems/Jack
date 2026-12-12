"""Token-budget chain (STAGE 1-4) extracted from the ReAct loop.

Owns the "is the prompt about to overflow?" decision ladder that runs once per iteration:
    1. WARNING  - safe-margin console/UI warning
    2. TRIM     - remove oldest atomic history units when the budget is exceeded
    3. GUARDIAN - when trimming cannot free room, inject a finish-and-plan notice
    4. POST-GUARDIAN TRIM - shrink the loop only after the guardian has spoken

The chain reads/writes the shared figures on ``LoopState`` and returns the (possibly
rebuilt) message list.
"""

import json
from typing import Any, Dict, List

from client_config import (
    AGENTIC_TOKEN_WARNING_THRESHOLD,
    AGENTIC_CONTEXT_GUARDIAN_WINDOW_FRACTION,
    AGENTIC_MAX_CONTEXT_GUARDIAN_INJECTIONS,
)

from utils.history_trimmer import safe_trim_history, get_token_count
from utils.token_counter import refresh_exact_token_cache

from ..context_report import build_budget_report, log_budget
from .errors import _loop_boundary
from .state import LoopState


class TokenBudget:
    """Run the per-iteration token-budget decision ladder against shared loop state."""

    def __init__(self, logger, max_history_tokens, get_context_window):
        self.logger = logger
        self._max_history_tokens = max_history_tokens
        self._get_context_window = get_context_window

    async def apply(self, state: LoopState, messages: List[Dict], config: Any, tool_iteration: int) -> List[Dict]:
        """Refresh the budget figures and run STAGE 1-4, mutating *state*.

        Returns the (possibly rebuilt) message list - ``safe_trim_history`` reassigns it.
        """
        # EXACT COUNTS: budget decisions use the server's real tokenizer
        # (provider.tokenize -> llama.cpp /tokenize), cached per message.
        await refresh_exact_token_cache(
            getattr(config, "provider", None), messages,
            model=getattr(config, "model", None),
        )

        # WINDOW REFRESH (every iteration): a window learned mid-run applies to THIS run.
        state.token_limit = self._max_history_tokens()
        state.window_tokens = self._get_context_window() or state.token_limit

        # BUDGET EXPRESSION - defined ONCE per iteration and used by every stage below.
        message_budget = max(1024, state.token_limit - state.est_tools_tokens)
        local_est_now = get_token_count(messages) + state.est_tools_tokens
        state.current_tokens = local_est_now + state.anchor_overhead
        trim_budget = max(1024, min(state.token_limit, message_budget - state.anchor_overhead))
        state.guardian_limit = int(state.window_tokens * AGENTIC_CONTEXT_GUARDIAN_WINDOW_FRACTION)

        # ROUTINE TRACE: one line per iteration so the growth curve is visible in the log.
        self.logger.info(
            f"[CONTEXT-BUDGET] iter={tool_iteration} msgs={len(messages)} "
            f"cost={state.current_tokens} (local {local_est_now} + overhead {state.anchor_overhead} + schema {state.est_tools_tokens}) "
            f"| history_budget={state.token_limit} guardian_limit={state.guardian_limit} trim_budget={trim_budget} "
            f"| window={state.window_tokens} left={max(0, state.window_tokens - state.current_tokens)} "
            f"delta={state.current_tokens - (state.prev_tokens or 0)}"
        )

        if state.anchor_set:
            if not state.est_drift_logged and abs(state.current_tokens - local_est_now) > 20000:
                state.est_drift_logged = True
                self.logger.warning(
                    f"[AGENTIC.DEBUG] react_loop - TOKEN ESTIMATE DRIFT: server-truth "
                    f"{state.current_tokens} vs local chars/4 estimate {local_est_now} tokens "
                    f"(overhead {state.anchor_overhead}). Budget decisions use the server number "
                    f"(authoritative); the overhead is chat-template markup, not message text."
                )

        # ---- STAGE 1: safe-margin console/UI warning ----
        warn_limit = int(state.token_limit * AGENTIC_TOKEN_WARNING_THRESHOLD)
        if state.current_tokens >= warn_limit and not state.token_warning_sent:
            state.token_warning_sent = True
            pct_hist = round(100.0 * state.current_tokens / state.token_limit) if state.token_limit else 0
            self.logger.warning(
                f"[AGENTIC.DEBUG] react_loop - TOKEN SAFE-MARGIN WARNING: {state.current_tokens}/{state.token_limit} "
                f"history-budget tokens ({pct_hist}% of the budget, threshold "
                f"{round(100 * AGENTIC_TOKEN_WARNING_THRESHOLD)}%), {state.window_tokens} total window. "
                f"Trimming engages as soon as the budget is exceeded."
            )
            log_budget(self.logger, "safe-margin-warning", build_budget_report(
                "safe-margin-warning", window_tokens=state.window_tokens, token_limit=state.token_limit,
                message_budget=message_budget, trim_budget=trim_budget, warn_limit=warn_limit,
                guardian_limit=state.guardian_limit, local_est=local_est_now,
                current_tokens=state.current_tokens, anchor_overhead=state.anchor_overhead,
                anchor_set=state.anchor_set, est_tools_tokens=state.est_tools_tokens,
                prev_tokens=state.prev_tokens, messages=messages, tools=state.tools_for_est,
                guardian_injections=state.context_guardian_injections,
                guardian_max=AGENTIC_MAX_CONTEXT_GUARDIAN_INJECTIONS,
                guardian_armed=state.guardian_armed, token_warning_sent=state.token_warning_sent))
            if config.websocket:
                await config.websocket.send_text(json.dumps({
                    "type": "system",
                    "content": (f"History budget at {pct_hist}% ({state.current_tokens} sent, "
                                f"{max(0, state.window_tokens - state.current_tokens)} left of the "
                                f"{state.window_tokens} window). History will be trimmed automatically "
                                f"if it grows further.")
                }))


        # ---- STAGE 2: hard limit exceeded -> trim oldest atomic units ----
        stuck_at_limit = False
        trim_removed = 0
        before_trim_tokens = 0   # set by stage 2; the trim log quotes before -> after
        if state.current_tokens > state.token_limit:
            self.logger.warning(f"[AGENTIC.DEBUG] react_loop - TOKEN LIMIT EXCEEDED! Trimming history...")
            # Recompute protected indices live on every trim: each previous trim rebuilt
            # `messages`, so any index computed earlier is stale after the first removal.
            live_protected = [0]
            for _pi in range(len(messages) - 1, -1, -1):
                if messages[_pi].get("role") == "user":
                    live_protected.append(_pi)
                    break
            before_trim_tokens = state.current_tokens
            # LOOP RULE: trim only what sits BEFORE the current loop.
            messages = safe_trim_history(
                messages, trim_budget, live_protected,
                loop_start=_loop_boundary(messages),
                compact=True,
            )
            state.current_tokens = get_token_count(messages) + state.est_tools_tokens + state.anchor_overhead
            trim_removed = before_trim_tokens - state.current_tokens
            if state.current_tokens < state.guardian_limit:
                state.guardian_armed = True
            self.logger.warning(
                f"[AGENTIC.DEBUG] react_loop - After trim: {len(messages)} messages, "
                f"{before_trim_tokens} -> {state.current_tokens} tokens "
                f"(server overhead + local est, incl. tool schema), removed={trim_removed} tok "
                f"({round(100.0 * trim_removed / before_trim_tokens) if before_trim_tokens else 0}% of context), "
                f"message_budget={message_budget}, trim_budget={trim_budget}, "
                f"guardian_limit={state.guardian_limit}"
            )
            log_budget(self.logger, "hard-trim", build_budget_report(
                "hard-trim", window_tokens=state.window_tokens, token_limit=state.token_limit,
                message_budget=message_budget, trim_budget=trim_budget, warn_limit=warn_limit,
                guardian_limit=state.guardian_limit,
                local_est=get_token_count(messages) + state.est_tools_tokens,
                current_tokens=state.current_tokens, anchor_overhead=state.anchor_overhead,
                anchor_set=state.anchor_set, est_tools_tokens=state.est_tools_tokens,
                prev_tokens=state.prev_tokens, messages=messages, tools=state.tools_for_est,
                guardian_injections=state.context_guardian_injections,
                guardian_max=AGENTIC_MAX_CONTEXT_GUARDIAN_INJECTIONS,
                guardian_armed=state.guardian_armed, token_warning_sent=state.token_warning_sent))
            # STUCK LIMIT: a trim that removed nothing means the budget is held entirely by
            # unremovable messages (system prompt + protected current user prompt + CURRENT LOOP).
            if state.current_tokens > state.token_limit:
                stuck_at_limit = True
                self.logger.warning(
                    f"[AGENTIC.DEBUG] react_loop - TRIM NO-OP: still {state.current_tokens} > {state.token_limit} "
                    f"after removing every removable unit OUTSIDE the current loop "
                    f"(loop messages={max(0, len(messages) - _loop_boundary(messages))}). "
                    f"The cost sits in UNREMOVABLE messages "
                    f"(see 'unremovable total' in the report above) plus tool schema "
                    f"({state.est_tools_tokens}) and server overhead ({state.anchor_overhead})."
                )
            state.prev_tokens = state.current_tokens

        # ---- STAGE 3: context guardian ----
        # Fires when trimming CANNOT help this run: stuck_at_limit means the trim removed
        # nothing. The only correct response is a continuation plan.
        if state.guardian_armed and stuck_at_limit:
            pct = round(100.0 * state.current_tokens / state.window_tokens) if state.window_tokens else 0
            left = max(0, state.window_tokens - state.current_tokens)
            loop_msgs = max(0, len(messages) - _loop_boundary(messages))
            reason = ("history trimming can no longer free room - the cost sits in "
                      "UNREMOVABLE material: system prompt + the current user prompt + "
                      f"the CURRENT LOOP ({loop_msgs} messages), which is your working "
                      "context and is never trimmed")

            if state.context_guardian_injections < AGENTIC_MAX_CONTEXT_GUARDIAN_INJECTIONS:
                state.context_guardian_injections += 1
                state.guardian_armed = False   # crossing consumed - re-arms after a trim drops usage back
                self.logger.warning(
                    f"[AGENTIC.DEBUG] react_loop - CONTEXT GUARDIAN {state.context_guardian_injections}/{AGENTIC_MAX_CONTEXT_GUARDIAN_INJECTIONS}: "
                    f"{state.current_tokens}/{state.window_tokens} context tokens ({pct}% of window), {left} left, "
                    f"history_budget={state.token_limit}, trim_removed={trim_removed} tok, stuck={stuck_at_limit}. "
                    f"Reason: {reason}. Injecting finish-current-work + plan message."
                )
                log_budget(self.logger, "context-guardian-fire", build_budget_report(
                    "context-guardian-fire", window_tokens=state.window_tokens, token_limit=state.token_limit,
                    message_budget=message_budget, trim_budget=trim_budget, warn_limit=warn_limit,
                    guardian_limit=state.guardian_limit, local_est=local_est_now,
                    current_tokens=state.current_tokens, anchor_overhead=state.anchor_overhead,
                    anchor_set=state.anchor_set, est_tools_tokens=state.est_tools_tokens,
                    prev_tokens=state.prev_tokens, messages=messages, tools=state.tools_for_est,
                    guardian_injections=state.context_guardian_injections,
                    guardian_max=AGENTIC_MAX_CONTEXT_GUARDIAN_INJECTIONS,
                    guardian_armed=False, token_warning_sent=state.token_warning_sent))
                context_guardian_msg = {
                    "role": "user",
                    "content": (
                        f"[SYSTEM NOTICE] The context window is at {pct}% ({state.current_tokens} tokens sent, "
                        f"{left} left of {state.window_tokens}) and {reason}. "
                        "You MUST now finish the current work step and STOP calling tools. "
                        "Write a plan file (plan_<YYYYMMDD_HHMM>_continue.md - write_file with path='' puts it in .temp/plans/) that captures: "
                        "(1) what is already DONE, (2) the exact remaining steps to finish the task, and "
                        "(3) any context/decisions needed to continue in the next work loop. "
                        "Then begin your response with 'Agentic AI: TASK DONE' so we can resume from that plan later."
                    )
                }
                messages.append(context_guardian_msg)

        # ---- STAGE 4: post-guardian last-resort trim (loop may shrink ONLY now) ----
        if state.context_guardian_injections > 0 and state.current_tokens > state.window_tokens:
            self.logger.warning(
                f"[AGENTIC.DEBUG] react_loop - POST-GUARDIAN TRIM: {state.current_tokens} > "
                f"{state.window_tokens} full window. Guardian already fired (plan requested), so the "
                f"current loop may be shrunk - oldest loop units first, newest kept."
            )
            live_protected = [0]
            for _pi in range(len(messages) - 1, -1, -1):
                if messages[_pi].get("role") == "user":
                    live_protected.append(_pi)
                    break
            messages = safe_trim_history(
                messages, trim_budget, live_protected,
                loop_start=_loop_boundary(messages), allow_loop_trim=True,
                compact=True,
            )
            state.current_tokens = get_token_count(messages) + state.est_tools_tokens + state.anchor_overhead
            if state.current_tokens < state.guardian_limit:
                state.guardian_armed = True
            self.logger.warning(
                f"[AGENTIC.DEBUG] react_loop - After post-guardian trim: {len(messages)} messages, "
                f"{state.current_tokens} tokens (window {state.window_tokens}), loop messages now "
                f"{max(0, len(messages) - _loop_boundary(messages))}"
            )

        # Remember this iteration's cost so the NEXT iteration's report shows the growth.
        state.prev_tokens = state.current_tokens
        return messages

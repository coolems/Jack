"""The agentic ReAct loop: provider/tool iteration, token budget, steering, completion.

``run_react_loop`` is the entry point. The reusable helpers live in sibling modules of this
package (``parsing``, ``steering``, ``tools_control``, ``execution``, ``errors``); the
token-budget chain is owned by ``budget.TokenBudget``.
"""

import json
import logging
import sys
import time
from typing import List, Dict, Any, Optional

from client_config import (
    AGENTIC_MAX_TOOL_ITERATIONS,
    AGENTIC_MAX_THINKING_ITERATIONS,
    AGENTIC_TOKEN_WARNING_THRESHOLD,
    AGENTIC_CONTEXT_GUARDIAN_WINDOW_FRACTION,
    AGENTIC_MAX_CONTEXT_GUARDIAN_INJECTIONS,
    AGENTIC_REPEAT_CALL_WINDOW,
    AGENTIC_MAX_CONSECUTIVE_SAME_TOOL,
    AGENTIC_MAX_TOOL_ARGS_CHARS,
    AGENTIC_TRUNCATION_RESUME_THINKING,
)

from utils.history_manager import invalidate_message_tokens
from utils.history_trimmer import safe_trim_history, get_token_count
from utils.token_counter import refresh_exact_token_cache

from ..base_mode import push_token_stats, check_stop_event
from ..vision_notice import is_vision_unavailable_error, vision_unavailable_reply
from ..context_report import build_budget_report, log_budget
from ..read_tasks import ReadTasks
from ..repeat_guard import RepeatToolCallGuard
from ..tool_markup import (
    parse_markup_tool_calls as _parse_markup_tool_calls,
    looks_like_tool_markup as _looks_like_tool_markup,
)
from .errors import _is_context_exhaustion, _loop_boundary, _get_tool_compilation_error
from .parsing import _oversized_tool_calls, _extract_tool_calls, _extract_reasoning_content, _is_valid_tool_call
from .steering import _has_pending_steers, _apply_pending_steers, _append_skipped_tool_results
from .tools_control import (
    _schema_by_name,
    _schema_token_cost,
    _refresh_local_tools,
    _handle_request_tools_categories_call,
    _handle_request_tools_call,
    _recover_markup_tools,
)
from .execution import _execute_single_tool_call
from .state import LoopState
from .budget import TokenBudget

logger = logging.getLogger("COOLEMS.Logic.ReactLoop")


def _hooks():
    """Late-bound reference to the package namespace.

    ``monkeypatch.setattr(react_loop, "max_history_tokens" | "get_context_window" |
    "call_provider_with_retry", ...)`` patches the PACKAGE. Reading the three provider
    hooks through the package at call time (instead of binding them at import time) keeps
    that contract intact after the module -> package split.
    """
    return sys.modules[__package__]



async def run_react_loop(
    config: Any,
    messages: List[Dict],
    tool_executor: Any,
    conversation_history: List[Dict],
) -> str:
    """
        Run the ReAct loop for agentic mode.

        Args:
            config: AgenticModeConfig with provider, websocket, etc.
            messages: Initial messages list (system + history + user).
            tool_executor: ToolExecutor instance for tool execution.
            conversation_history: Original full conversation history.

        Returns:
            Final AI response string (includes all accumulated thinking steps).

        HISTORY TRIMMING CONTRACT (atomic units):
            - messages[0] (system prompt) is NEVER removed.
            - The CURRENT USER PROMPT (tagged `_protect` by build_messages) is NEVER
              removed - it must remain in the list at all times.
            - THE CURRENT LOOP IS NEVER REMOVED. `_loop_boundary(messages)` is the boundary:
              everything appended after build_messages - this loop's assistant replies,
              tool_calls, tool results and mid-run steering - is the working context and
              stays available for the whole run. Trimming eats only the PREVIOUS turns of
              the session.
            - Everything removable is grouped into atomic units (a turn = user msg + the
              AI reply that answered it + ALL its tool results) and only whole units are
              ever removed, oldest first. An assistant message with `tool_calls` can
              therefore never be separated from its tool results.
            - When the loop alone cannot fit the budget, the trim is a no-op and the
              context guardian fires: the AI writes plan_<...>_continue.md (in .temp/plans/) and stops, so
              the NEXT loop resumes from user input + AI output + that plan. Only after
              the guardian has spoken may a trim shrink the loop (allow_loop_trim=True),
              to give the wrap-up answer room. Per-message token counts are cached on the
              dicts by estimate_message_tokens, so trimming is a cheap sum of ints.
    """
    func_start = time.time()

    # Shared mutable figures for the token-budget chain + provider/recovery phases.
    state = LoopState()
    budget = TokenBudget(logger, _hooks().max_history_tokens, _hooks().get_context_window)

    # The turn's recorder, when the chat bus attached one. Every recorder call goes
    # through _rec() so a dead recorder can never break the loop.
    cycle = getattr(config, "cycle", None)

    async def _rec(coro) -> None:
        """Await one recorder coroutine, swallowing every failure (history is best-effort)."""
        if coro is None:
            return
        try:
            await coro
        except Exception as e:  # pragma: no cover - defensive
            logger.debug(f"[AGENTIC.DEBUG] react_loop - cycle recorder failed: {e}")

    final_response = ""
    ai_response = ""
    tool_iteration = 0


    # TEMP THINKING ARRAY - accumulates AI reasoning responses between tool calls
    # When TASK DONE is encountered, ALL thinking steps are saved to history together
    temp_thinking: List[str] = []


    # CONSECUTIVE THINKING COUNTER - tracks thinking-only iterations without tool use
    consecutive_thinking_count = 0

    # TOTAL tokens generated by the provider across ALL loops of this agentic run
    # (loop 1 -> current). Pushed to the UI with every token_stats frame so the turn's
    # loop-history block shows cumulative output for the whole run, not just one call.
    session_generated_tokens = 0

    # CONTEXT-RECOVERY BUDGET - how many times this run may recover from a
    # truncated tool-call JSON (server error marker: "truncated its own tool-call").
    # Each recovery aggressively re-trims history and tells the model to use
    # smaller payloads. Bounded so a pathological prompt cannot loop forever.
    context_recoveries = 0
    MAX_CONTEXT_RECOVERIES = 3

    # TRUNCATION-RESUME COUNTER - how many times this run has resumed a response cut off at
    # the output token limit (finish_reason == "length"). A truncated answer is now a
    # CONTINUATION signal, never a terminal failure: the loop keeps resuming (thinking
    # disabled, see suppress_thinking_next) until the model emits finish_reason == "stop",
    # bounded only by the global AGENTIC_MAX_TOOL_ITERATIONS cap. The partial is preserved so
    # no user-visible work is ever lost to the truncation notice.
    truncation_resumes = 0
    suppress_thinking_next = False

    # CONTEXT-GUARDIAN BUDGET - how many times this run may inject the near-limit
    # guardian message. It fires at AGENTIC_CONTEXT_GUARDIAN_WINDOW_FRACTION of the FULL
    # window AND only when trimming could not free any room (see stage 3 below).
    # The AI is told to finish its current work step and dump everything into a plan
    # file so the next work loop can pick up where this one left off.
    #
    # ARMING: the guardian fires on a CROSSING, not on a state. It is armed while usage
    # sits below the threshold and disarmed the moment it injects, so a run cannot get a
    # second "stop calling tools" notice while still sitting at the same percentage (no
    # new information arrived). A trim that brings usage back below the threshold re-arms
    # it, so a genuinely re-grown context can still get a fresh notice.

    # MARKUP AUTO-RECOVERY BUDGET: when the model writes a tool call as literal text
    # Bound retries for malformed replies and attempt each missing tool name once.
    markup_recoveries = 0
    MAX_MARKUP_RECOVERIES = 3
    markup_injected_names: set = set()

    # SERVER-TRUTH TOKEN ANCHOR (OVERHEAD form): after each provider call we remember the
    # REAL prompt_tokens llama.cpp reported for exactly the list we sent, and store it as
    # an OFFSET against our own estimate:
    #     state.anchor_overhead = server prompt_tokens - local estimate of that same list
    #     state.current_tokens  = state.anchor_overhead + local estimate of the CURRENT list
    # The chat-template markup the server counts but the local estimate does not is the
    # overhead, so the server number stays authoritative while the local estimate still
    # tracks every change - including a TRIM, which an index-slice anchor cannot represent
    # (it would keep the anchor high forever and re-count messages the server already
    # counted).

    # PREVIOUS ITERATION'S COST. A percentage alone cannot say what grew or what could not
    # be trimmed, so every budget stage logs the full report (see logic/context_report.py)
    # and this value makes the per-iteration JUMP visible.

    state.token_limit = _hooks().max_history_tokens()

    # FULL context window as reported by the SERVER - the same number the UI status bar
    # shows ("200K ctx"). The guardian threshold is measured against THIS, not against the
    # 0.90 history budget, so a notice can never claim "nearly full" while the bar shows
    # ~100K tokens still free. This is only the starting value: both numbers are re-read
    # at the top of every iteration (see WINDOW REFRESH below), because the window that
    # matters is the one the backend that answers THIS run reports in its stats frame.
    state.window_tokens = _hooks().get_context_window() or state.token_limit

    # Output room is guaranteed SERVER-side now: streaming.py clamps
    # max_tokens to (context window - real prompt estimate), so llama.cpp can
    # never run out of room mid tool-call JSON. The client's only job here is
    # keeping the whole message list under state.token_limit via atomic-unit trim.

    # Tool schema is sent to the model EVERY request but get_token_count() does not
    # count it. Count it EXACTLY once (server tokenizer) and cache it in
    # state.est_tools_tokens; it is re-counted only when the schema changes mid-turn.
    state.tools_for_est = getattr(config, "ollama_tools", None) or []
    state.est_tools_tokens = await _schema_token_cost(config, state.tools_for_est)


    reads = ReadTasks()

    # REPEAT-TOOL-CALL GUARD (per turn): blocks the endless "same call -> same result ->
    # same call" loop. When the last N executed calls all match an incoming one exactly,
    # the duplicate is not executed and a [SYSTEM NOTICE] replaces its history entry.
    repeat_guard = RepeatToolCallGuard(
        window=AGENTIC_REPEAT_CALL_WINDOW,
        same_tool_limit=AGENTIC_MAX_CONSECUTIVE_SAME_TOOL,
    )

    async def run_read(name, arguments):
        result = await tool_executor.execute(tool_name=name, tool_args=arguments,
                    conversation_history=[], live_messages=[], websocket=config.websocket,
                    conversation_id=getattr(config, "conversation_id", None))
        return str(result)

    try:
        while tool_iteration < AGENTIC_MAX_TOOL_ITERATIONS:
            iteration_start = time.time()
            logger.info("-" * 50)

            # Cycle history: every provider call is ONE reasoning step of this turn.
            # begin_step() flushes the PREVIOUS step's AI text first (so a step's speech
            # never leaks into the next group) and returns the new step number; the step is
            # settled after the provider stats arrive, so the row carries real counters.
            step_no = tool_iteration + 1
            if cycle is not None:
                try:
                    step_no = await cycle.begin_step()
                except Exception:
                    pass  # history is best-effort


            # Check for stop signal at START of each iteration
            stopped = check_stop_event(config)
            if stopped:
                logger.warning("[AGENTIC.DEBUG] react_loop - STOP EVENT DETECTED, breaking loop")
                final_response = stopped
                if config.websocket:
                    await config.websocket.send_text(json.dumps({
                        "type": "system",
                        "content": "Generation stopped. Type new message to continue."
                    }))
                break




            # ---- LIVE STEERING: drain queued user messages FIRST ----
            # A steer that arrived while the previous provider call / tool batch was
            # running becomes the newest user turn for THIS provider call. Reset the
            # thinking counter: fresh user input is not the model "stalling".
            _steers_applied = await _apply_pending_steers(config, messages)
            if _steers_applied:
                consecutive_thinking_count = 0
                logger.info(f"[AGENTIC.DEBUG] react_loop - injected {_steers_applied} live "
                            f"steering message(s) before provider call")

            # TOOL SCHEMA REFRESH: the schema was built once per turn
            # by the websocket handler, so an MCP server enabled + connected AFTER the turn
            # started (Settings > MCP re-wire) never reaches the model. It then writes the
            # call as literal tool-call markup text - which is not dispatched - and the run
            # stalls.
            # Done BEFORE the budget chain so state.est_tools_tokens below always matches the
            # schema actually sent.
            _refreshed = await _refresh_local_tools(config)
            if _refreshed is not None:
                state.tools_for_est = _refreshed
                state.est_tools_tokens = await _schema_token_cost(config, state.tools_for_est)

            # TOKEN BUDGET CHAIN (STAGE 1-4): warning / trim / guardian / post-guardian trim.
            messages = await budget.apply(state, messages, config, tool_iteration)

            updated_messages = messages

            # Provider call with automatic restart on connection error.
            # Bounded recovery: if the SERVER reports its own tool-call JSON was truncated
            # (marker: "truncated its own tool-call"), re-trim history aggressively and tell
            # the model to split payloads - instead of letting one context exhaustion kill
            # a multi-hour agentic run. The trim-budget rule above makes this rare; this is
            # the safety net for when it still happens (e.g. protected messages alone are huge).
            try:
                provider_result, stats = await _hooks().call_provider_with_retry(
                    config, updated_messages,
                    enable_thinking_override=(
                        AGENTIC_TRUNCATION_RESUME_THINKING if suppress_thinking_next else None
                    ),
                )
                # One-shot: the truncation-resume suppression applies to exactly this call.
                suppress_thinking_next = False


            except RuntimeError as _prov_err:
                # ---- VISION REFUSAL: answer honestly, never pretend to have seen it ----
                # The model cannot accept image input, so the pixels never arrived. There is
                # no text-only retry (no image stripping): the turn ends with the plain
                # "I can't see the image" answer, and the user decides what to do next.
                if is_vision_unavailable_error(_prov_err):
                    _image_count = sum(
                        len(m.get("images") or []) for m in messages if isinstance(m, dict)
                    )
                    logger.warning(
                        f"[AGENTIC.DEBUG] react_loop - VISION UNAVAILABLE for '{config.model}' "
                        f"({_image_count} image(s) could not be delivered): ending the turn "
                        f"with an honest 'cannot see' answer. {_prov_err}"
                    )
                    final_response = vision_unavailable_reply(
                        getattr(config, "model", ""),
                        image_count=_image_count,
                        filenames=getattr(config, "image_paths", None),
                    )
                    await _rec(cycle.announce_final(step_no) if cycle else None)
                    break
                if _is_context_exhaustion(_prov_err) and context_recoveries < MAX_CONTEXT_RECOVERIES:
                    context_recoveries += 1
                    logger.warning(
                        f"[AGENTIC.DEBUG] react_loop - CONTEXT RECOVERY {context_recoveries}/{MAX_CONTEXT_RECOVERIES}: "
                        f"the prompt outgrew the context window ({_prov_err}). "
                        f"Aggressively re-trimming history..."
                    )
                    live_protected = [0]
                    for _pi in range(len(messages) - 1, -1, -1):
                        if messages[_pi].get("role") == "user":
                            live_protected.append(_pi)
                            break
                    # Same LOCAL-estimate units as the other trims, but sized against the
                    # SERVER-reported window (not the fleet-wide budget): a node that answered
                    # with a small window (e.g. 4096) must be trimmed to ITS limit, not the
                    # 185000 the client assumed. Falls back to the local budget when the frame
                    # carried no window. LOOP RULE: it may shrink the CURRENT LOOP only after
                    # the guardian already spoke (a continue plan exists) - otherwise it eats
                    # previous turns only.
                    err_window = getattr(_prov_err, "context_window", None) or state.window_tokens or state.token_limit
                    _protected = [messages[i] for i in dict.fromkeys(live_protected)]
                    _floor = get_token_count(_protected) + state.est_tools_tokens + state.anchor_overhead
                    # The local floor is a chars/4 estimate, and chars/4 runs ~5.9 chars/token
                    # on repetitive prose but ~3.7 on digit/JSON-heavy text - giving up on it
                    # alone would refuse payloads that actually fit. The engine reported the
                    # REAL prompt size for the request it just rejected, so rescale the floor
                    # by the measured error first. Only a floor that still does not fit the
                    # window - the truly impossible case - stops the run here.
                    _real_prompt = getattr(_prov_err, "prompt_tokens", None)
                    _est_sent = get_token_count(messages) + state.est_tools_tokens + state.anchor_overhead
                    _scale_note = "local estimate"
                    if _real_prompt and _est_sent > 0:
                        _floor = int(_floor * (_real_prompt / _est_sent))
                        _scale_note = (f"engine reported {_real_prompt} tokens for an "
                                       f"estimated {_est_sent}")
                    if _floor >= err_window:
                        logger.error(
                            f"[AGENTIC.DEBUG] react_loop - CONTEXT RECOVERY IMPOSSIBLE: "
                            f"irreducible payload (system prompt + tools + current input) "
                            f"needs ~{_floor} of {err_window} tokens available "
                            f"({_scale_note}). Use a larger model."
                        )
                        raise RuntimeError(
                            "The request cannot fit this model's context window "
                            f"(~{_floor} tokens needed vs {err_window} available). "
                            "Switch to a larger model or a node with more context."
                        )
                    aggressive_limit = max(1024, int(err_window * 0.75) - state.est_tools_tokens - state.anchor_overhead)
                    messages = safe_trim_history(
                        messages, aggressive_limit, live_protected,
                        loop_start=_loop_boundary(messages),
                        allow_loop_trim=state.context_guardian_injections > 0,
                        compact=True,
                    )
                    # Same re-arm rule as the other trims: the aggressive trim lowered the
                    # real cost, so the guardian must not stay armed/disarmed on a stale figure.
                    state.current_tokens = get_token_count(messages) + state.est_tools_tokens + state.anchor_overhead
                    if state.current_tokens < state.guardian_limit:
                        state.guardian_armed = True
                    recovery_notice = {"role": "user", "content": (
                        "[SYSTEM NOTICE] The context window ran out. Continue the task with SMALLER "
                        "payloads: split large code into multiple small calls (one file per call, "
                        "< ~200 lines each) and avoid re-sending content you already have.")
                    }
                    messages.append(recovery_notice)
                    continue
                raise
            except Exception as _cancel_err:
                # The user clicked Stop WHILE this provider call was streaming.
                # direct_mode/relay_mode raise UserCancelled in that case (matched by class
                # name - it is defined per module and crosses the retry boundary as a plain
                # exception). Treat it exactly like the loop-start stop check: no error log,
                # no re-raise, just break with the clean "stopped" result - a deliberate user
                # cancel must never surface as a provider failure.
                if type(_cancel_err).__name__ == "UserCancelled":
                    logger.warning("[AGENTIC.DEBUG] react_loop - UserCancelled raised by provider mid-stream; stopping cleanly without executing further tools")
                    final_response = "Generation stopped by user."
                    if config.websocket:
                        try:
                            await config.websocket.send_text(json.dumps({
                                "type": "system",
                                "content": "Generation stopped. Type new message to continue."
                            }))
                        except Exception:
                            pass  # UI socket may already be closed after a stop click
                    break
                # Not a user cancel - this was a real error: re-raise so the normal
                # handlers below (truncated-tool-call recovery / generic error path) apply.
                raise _cancel_err


            # Push token stats to UI
            logger.debug("[AGENTIC.DEBUG] react_loop - Sending token stats to UI")
            if stats and getattr(stats, "generated_tokens", 0):
                session_generated_tokens += int(stats.generated_tokens or 0)
            await push_token_stats(config.websocket, stats, {
                # Session-stats UI field: cumulative generated tokens for the whole turn.
                "session_generated_tokens": session_generated_tokens,
            })

            if stats:
                logger.info(
                    f"prompt={stats.prompt_tokens}, "
                    f"generated={stats.generated_tokens}, "
                    f"speed={stats.calculated_speed}, "
                    f"remaining={stats.tokens_remaining}"
                )

                # Cycle history: settle THIS reasoning step with the real provider counters.
                await _rec(cycle.settle_step(stats, time.time() - iteration_start) if cycle else None)

                # Refresh the SERVER-TRUTH anchor as an OVERHEAD: server prompt_tokens minus
                # our estimate of exactly the list we just sent (system + history + tool
                # schema). That difference is the chat-template markup the server counts and
                # our estimate does not; adding it to the estimate of the CURRENT list gives a
                # faithful figure that also goes DOWN when history is trimmed.
                #
                # A missing/zero prompt_tokens is a real bug signal, not a no-op: silently
                # skipping the anchor leaves the previous overhead in place forever, so the
                # guardian keeps counting messages the server has already counted. Log it once
                # per run so the provider-side cause stays diagnosable.
                prompt_tokens = int(getattr(stats, "prompt_tokens", 0) or 0)
                if prompt_tokens > 0:
                    state.anchor_overhead = prompt_tokens - (get_token_count(updated_messages) + state.est_tools_tokens)
                    state.anchor_set = True
                elif not state.stats_without_prompt_logged:
                    state.stats_without_prompt_logged = True
                    logger.warning(
                        "[AGENTIC.DEBUG] react_loop - Provider stats carried NO prompt_tokens - "
                        "the server-truth anchor cannot be refreshed; budget decisions fall back "
                        "to the local chars/4 estimate. Check the provider's usage/usage-per-field "
                        "reporting (this inflates the context-guardian count)."
                    )




            # Handle incomplete generations before parsing tool markup or honoring
            # a completion marker. The backend may have emitted either before cutoff.
            if getattr(stats, "truncated", False):
                stopped = check_stop_event(config)
                if stopped:
                    final_response = stopped
                    break
                discarded = getattr(stats, "discarded_tool_calls", False)
                partial = provider_result if isinstance(provider_result, str) else ""
                if discarded or _extract_tool_calls(partial) or _looks_like_tool_markup(partial):
                    discarded = True
                    partial = ""
                # A marker in an incomplete generation is not a completion signal.
                partial = partial.replace("Agentic AI: TASK DONE", "").strip()
                if _has_pending_steers(config) and await _apply_pending_steers(config, messages):
                    tool_iteration += 1
                    continue
                if partial:
                    temp_thinking.append(partial)
                # Terminal only at the GLOBAL iteration cap: a truncated generation is now a
                # continuation signal, so the loop keeps resuming until the model finishes
                # naturally (finish_reason == "stop"). The partial is already in temp_thinking
                # above, so no visible work is discarded even if the cap is eventually hit.
                if tool_iteration + 1 >= AGENTIC_MAX_TOOL_ITERATIONS:
                    notice = "The model response was cut off and could not be completed."
                    if discarded:
                        notice += " The incomplete tool-call batch did not run."
                    final_response = "\n\n".join([*temp_thinking, notice])
                    await _rec(cycle.announce_final(step_no) if cycle else None)
                    break

                truncation_resumes += 1
                # Force the continuation call to be concise: disable thinking so the model does
                # not re-burn the whole output budget on a reasoning block before producing the
                # actual answer/tool call (the observed root cause of finish_reason == "length").
                suppress_thinking_next = True
                if discarded:
                    instruction = ("Your previous tool-call batch was cut off and none of that batch ran. "
                                   "If still needed, send one small, complete tool call with valid arguments. "
                                   "Do not repeat tools whose results are already in history.")
                elif partial:
                    # Preserve the full answer for the user, but only send the tail back
                    # so a large partial response does not consume the next context window.
                    messages.append({"role": "assistant", "content": partial[-8192:]})
                    instruction = ("Your previous answer was cut off. The preceding message contains its tail. "
                                   "Continue from there without repeating earlier text and finish concisely.")
                else:
                    instruction = ("Your previous response was cut off before producing a visible answer. "
                                   "Answer directly and briefly, or make one small tool call if needed.")
                logger.warning("[AGENTIC] Recovering incomplete generation (attempt %s, discarded_tools=%s)",
                               truncation_resumes, discarded)
                if config.websocket:
                    try:
                        await config.websocket.send_text(json.dumps({
                            "type": "system",
                            "content": ("The model response was cut off. "
                                        f"Recovering (attempt {truncation_resumes})…"),
                        }))
                    except Exception:
                        pass  # UI socket may already be closed
                messages.append({"role": "user", "content": (
                    "[SYSTEM NOTICE] " + instruction
                    + " Begin with 'Agentic AI: TASK DONE' only when the task is finished."
                )})
                tool_iteration += 1
                continue

            # Check for tool calls — FILTER OUT MALFORMED ONES (empty/whitespace names)
            raw_tool_calls = _extract_tool_calls(provider_result)
            tool_calls = [tc for tc in raw_tool_calls if _is_valid_tool_call(tc)]
            markup_calls = []
            if not raw_tool_calls and _looks_like_tool_markup(provider_result):
                markup_calls = _parse_markup_tool_calls(provider_result)
                declared = {(d.get("function") or {}).get("name")
                            for d in (getattr(config, "ollama_tools", None) or [])}
                if all(tc["function"]["name"] in declared for tc in markup_calls):
                    tool_calls = markup_calls


            if raw_tool_calls and len(tool_calls) != len(raw_tool_calls):
                tool_calls = []  # Do not execute a partial batch.

            if tool_calls:

                # The stop event can be set WHILE the provider call is in flight (user
                # clicked Stop mid-stream). The response still arrives with tool calls, but
                # executing them after a cancel is the "processes keep running" bug. Check
                # again right before execution: if we were cancelled, do NOT run any of these
                # tools - break out and report stop instead.
                stopped = check_stop_event(config)
                if stopped:
                    logger.warning("[AGENTIC.DEBUG] react_loop - STOP EVENT set during provider call; discarding %d pending tool call(s), not executing", len(tool_calls))
                    final_response = stopped
                    if config.websocket:
                        try:
                            await config.websocket.send_text(json.dumps({
                                "type": "system",
                                "content": "Generation stopped. Type new message to continue."
                            }))
                        except Exception:
                            pass  # UI socket may already be closed after a stop click
                    break

                # TOOL EXECUTION - clear temp thinking array (new action phase starts)
                logger.debug(f"[AGENTIC.DEBUG] react_loop - Tool execution detected, clearing {len(temp_thinking)} accumulated thinking step(s)")
                temp_thinking = []


                # Reset consecutive thinking counter on tool use
                consecutive_thinking_count = 0


                logger.debug(f"[AGENTIC.DEBUG] react_loop - Processing {len(tool_calls)} native tool call(s) (filtered from {len(raw_tool_calls)})")


                # Add assistant message with tool calls.
                # content must be None (not an empty string) - the standard OpenAI format for
                # pure tool-call messages; an empty string can confuse chat templates and is one
                # of the triggers for malformed follow-up output from llama.cpp.
                assistant_msg = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": tool_calls
                }
                _reasoning = _extract_reasoning_content(provider_result)
                if _reasoning:
                    assistant_msg["reasoning_content"] = _reasoning
                messages.append(assistant_msg)

                # ---- PRE-FLIGHT PAYLOAD BUDGET ----
                # Reject any single tool call whose serialized arguments exceed the per-call
                # budget BEFORE execution. This is the deterministic root-cause guard for the
                # "one write_file carrying a 15KB build script" pattern that truncated a single
                # generation. The model is told to split, and the OpenAI tool-result contract
                # is kept valid with explicit "NOT EXECUTED" results for every skipped id.
                _oversized = _oversized_tool_calls(tool_calls, AGENTIC_MAX_TOOL_ARGS_CHARS)
                if _oversized:
                    _oversized_names = ", ".join(dict.fromkeys(
                        (tc.get("function") or {}).get("name", "?") for tc in _oversized))
                    _skip_reason = ("NOT EXECUTED: this tool call's arguments are too large for "
                                    "one generation. Split the payload into smaller calls - e.g. "
                                    "write_file mode='a' repeatedly, or python_exec in chunks.")
                    for tc in tool_calls:
                        messages.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                         "content": _skip_reason})
                    messages.append({"role": "user", "content": (
                        f"[SYSTEM NOTICE] Tool call(s) {_oversized_names} were rejected: their "
                        f"arguments exceed the per-call budget ({AGENTIC_MAX_TOOL_ARGS_CHARS} chars). "
                        "Split the payload into smaller calls and retry."
                    )})
                    logger.warning(
                        "[AGENTIC] Rejected oversized tool call(s) %s (args > %s chars)",
                        _oversized_names, AGENTIC_MAX_TOOL_ARGS_CHARS,
                    )
                    tool_iteration += 1
                    continue


                # Execute each tool call of this batch. Re-check the stop event between
                # individual tools of a multi-tool batch so a cancel mid-batch stops the
                # remaining ones too.
                schema = _schema_by_name(config)
                for tc_idx, tc in enumerate(tool_calls):
                    if check_stop_event(config) is not None:
                        logger.warning("[AGENTIC.DEBUG] react_loop - STOP EVENT set mid-batch; skipping %d remaining tool call(s)", len(tool_calls) - tc_idx)
                        break

                    # ---- LIVE STEERING pre-empts pending side effects ----
                    # The user redirected the task WHILE this tool batch was pending. Do not
                    # run actions they may no longer want; complete the batch with explicit
                    # "not executed" tool results (the message contract requires one result
                    # per tool_call id) and inject the steering message before the next call.
                    if _has_pending_steers(config):
                        _skipped = _append_skipped_tool_results(messages, tool_calls, tc_idx)
                        _steers_applied = await _apply_pending_steers(config, messages)
                        # No "Steering applied" system notice: the skipped calls already
                        # carry their own "NOT EXECUTED" tool result, so a duplicate banner
                        # in the chat is noise. The log line stays for diagnosis.
                        logger.warning(
                            f"[AGENTIC.DEBUG] react_loop - steering pre-empted {_skipped} pending "
                            f"tool call(s) at index {tc_idx}; injected {_steers_applied} steering message(s)"
                        )
                        break

                    # ---- request_tools intercept: grow the schema on demand ----
                    # request_tools is a control-flow tool owned by the loop, not the
                    # ToolExecutor (no SERVER source to compile). Grow the schema and
                    # re-count its cost so the budget chain matches what is actually sent.
                    _fn = (tc.get("function") or {}).get("name", "") if isinstance(tc, dict) else ""
                    if _fn not in schema:
                        messages.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                         "content": (f"Not executed: '{_fn}' is not in this turn's schema. "
                                                     "Call request_tools with its exact name (or its category "
                                                     "name from request_tools_categories) to load its full "
                                                     "schema, then re-issue the call.")})
                        continue
                    if _fn in ("start_background_read", "collect_background_read"):
                        args = tc["function"].get("arguments", {})
                        try:
                            args = json.loads(args) if isinstance(args, str) else args
                            content = await reads.handle(_fn, args, schema, run_read)
                        except Exception as exc:
                            content = f"Background read failed: {str(exc)[:500]}"
                        messages.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": content})
                        continue
                    if _fn == "request_tools_categories":
                        _new_schema = await _handle_request_tools_categories_call(tc, config, messages)
                        if _new_schema is not None:
                            state.tools_for_est = _new_schema
                            state.est_tools_tokens = await _schema_token_cost(config, _new_schema)
                            schema = _schema_by_name(config)
                        continue
                    if _fn == "request_tools":
                        _new_schema = await _handle_request_tools_call(tc, config, messages)
                        if _new_schema is not None:
                            state.tools_for_est = _new_schema
                            state.est_tools_tokens = await _schema_token_cost(config, _new_schema)
                            # The schema grew mid-batch; refresh the gate map so a later
                            # tool call in THIS batch sees the newly-added names.
                            schema = _schema_by_name(config)
                        continue

                    await _execute_single_tool_call(
                        tc, tool_executor, config, messages,
                        conversation_history, repeat_guard
                    )


                # CONSECUTIVE SAME-TOOL GUARD (nudge, never a stop): a reasoning model can
                # spin through the SAME tool with DIFFERENT arguments (grep pattern A, B, C,
                # ...) that the identical-only repeat guard cannot see. Count calls to one
                # tool name in a row; at the threshold inject ONE gentle convergence notice
                # instead of burning the whole AGENTIC_MAX_TOOL_ITERATIONS budget.
                for _tc in tool_calls:
                    _tc_name = ((_tc.get("function") or {}).get("name", "")
                                if isinstance(_tc, dict) else "")
                    _notice = repeat_guard.track_same_tool(_tc_name)
                    if _notice:
                        messages.append({"role": "user", "content": _notice})
                        logger.warning(
                            "[AGENTIC.DEBUG] react_loop - SAME-TOOL SPIN: '%s' called repeatedly; "
                            "injected convergence notice", _tc_name,
                        )
                        break


                tool_iteration += 1


                continue
            else:
                # No tool calls - check if task is truly done
                ai_response = "" if provider_result is None else str(provider_result)

                if not ai_response.strip() and not raw_tool_calls:
                    stopped = check_stop_event(config)
                    if stopped:
                        final_response = stopped
                        break
                    raise ConnectionError("Model returned no answer or tool calls. Check backend logs.")

                if raw_tool_calls or _looks_like_tool_markup(ai_response):
                    stopped = check_stop_event(config)
                    if stopped:
                        final_response = stopped
                        break
                    if _has_pending_steers(config) and await _apply_pending_steers(config, messages):
                        tool_iteration += 1
                        continue
                    if markup_recoveries >= MAX_MARKUP_RECOVERIES or tool_iteration + 1 >= AGENTIC_MAX_TOOL_ITERATIONS:
                        final_response = ("I couldn't complete the turn because the model repeatedly "
                                          "returned an invalid tool call. The rejected call did not run.")
                        await _rec(cycle.announce_final(step_no) if cycle else None)
                        break
                    markup_recoveries += 1
                    names = list(dict.fromkeys(tc["function"]["name"] for tc in markup_calls))
                    recovered = await _recover_markup_tools(config, messages, names, markup_injected_names)
                    if recovered is not None:
                        state.tools_for_est = recovered
                        state.est_tools_tokens = await _schema_token_cost(config, recovered)
                    else:
                        logger.info("Rejected unresolved tool reply; requesting a native call (%d/%d)",
                                    markup_recoveries, MAX_MARKUP_RECOVERIES)
                        messages.append({"role": "user", "content": (
                            "[SYSTEM NOTICE] Your previous tool call was invalid and did not run. "
                            "Send a native tool call with a declared name and valid arguments, not markup. "
                            "If a tool is missing, use request_tools with its exact catalog name."
                        )})
                    tool_iteration += 1
                    continue

                # ---- LIVE STEERING vs. premature completion ----
                # The user typed a correction while this (possibly final) answer was
                # streaming. Do NOT accept the task as done: keep what was streamed as an
                # assistant turn, inject the steering message AFTER it, and let the model
                # revise/continue. This is what makes steering during a long final answer
                # feel live instead of "too late - the task already finished".
                if _has_pending_steers(config):
                    if ai_response:
                        if messages and messages[-1].get("role") == "assistant":
                            messages[-1]["content"] = (messages[-1].get("content") or "") + "\n\n" + ai_response
                            invalidate_message_tokens(messages[-1])
                        else:
                            messages.append({"role": "assistant", "content": ai_response})
                    _steers_applied = await _apply_pending_steers(config, messages)
                    if _steers_applied:
                        # The streamed answer stays in `messages` (the model must see what it
                        # already wrote) but is NOT accumulated into temp_thinking: it was a
                        # premature completion, superseded by the steering message. Keeping it
                        # would persist a stale "TASK DONE" answer ahead of the revised one.
                        logger.warning(
                            f"[AGENTIC.DEBUG] react_loop - completion deferred: injected "
                            f"{_steers_applied} steering message(s) during the final answer"
                        )
                        consecutive_thinking_count = 0
                        tool_iteration += 1
                        continue

                if "Agentic AI: TASK DONE" in ai_response:
                    # TASK COMPLETE - build final response from ALL accumulated thinking + this last message
                    temp_thinking.append(ai_response)

                    # Cycle history: open the answer row. The UI needs this signal because a
                    # reply to a steer and the real answer are identical content frames.
                    await _rec(cycle.announce_final(step_no) if cycle else None)


                    if len(temp_thinking) > 1:
                        logger.info(f"[AGENTIC.DEBUG] react_loop - TASK DONE with {len(temp_thinking)} accumulated thinking step(s)")
                    else:
                        logger.debug("[AGENTIC.DEBUG] react_loop - TASK DONE (single response)")


                    # Concatenate all thinking steps into final_response for history preservation
                    separator = "\n\n" + "=" * 50 + "\n\n"
                    final_response = separator.join(temp_thinking)
                    break
                else:
                    # Increment consecutive thinking counter
                    consecutive_thinking_count += 1

                    logger.debug(f"[AGENTIC.DEBUG] react_loop - Consecutive thinking count: {consecutive_thinking_count}")


                    logger.debug("[AGENTIC.DEBUG] react_loop - No 'Agentic AI: TASK DONE' marker, accumulating thinking")


                    # Accumulate this thinking step in temp array
                    temp_thinking.append(ai_response)
                    logger.debug(f"[AGENTIC.DEBUG] react_loop - Thinking step {len(temp_thinking)} accumulated (total chars: {sum(len(t) for t in temp_thinking)})")


                    # Add to internal messages for context (merged with previous assistant if consecutive).
                    # None-safe: a pure tool-call assistant message carries content=None (OpenAI format),
                    # so `+=` would raise TypeError when one sits at messages[-1] - use the same
                    # `(content or "") + ...` merge rule as the truncation-resume path above.
                    # ORDER: the reply is appended BEFORE the max-thinking check below, so the
                    # model always sees what it has already written even when the force-completion
                    # notice is injected on this same iteration.
                    if messages and messages[-1].get("role") == "assistant":
                        messages[-1]["content"] = (messages[-1].get("content") or "") + "\n\n" + ai_response
                        invalidate_message_tokens(messages[-1])  # content mutated in place -> refresh cached token count
                    else:
                        assistant_msg = {
                            "role": "assistant",
                            "content": ai_response
                        }
                        messages.append(assistant_msg)

                    # Check if we have exceeded max thinking iterations without tool use
                    if consecutive_thinking_count >= AGENTIC_MAX_THINKING_ITERATIONS:
                        # The notice must name its OWN cause and state the context state, so a
                        # reader (and the model) can never mistake this for a context-guardian
                        # stop: a stall limit can fire while the window still has plenty free.
                        logger.warning(
                            f"[AGENTIC.DEBUG] react_loop - Max thinking iterations ({AGENTIC_MAX_THINKING_ITERATIONS}) "
                            f"reached! Injecting completion message to AI. "
                            f"context={state.current_tokens}/{state.window_tokens} ({round(100.0 * state.current_tokens / state.window_tokens) if state.window_tokens else 0}% of window, "
                            f"{max(0, state.window_tokens - state.current_tokens)} left) - this is a THINKING-STALL limit, "
                            f"NOT a context limit (guardian fired {state.context_guardian_injections} time(s) this run)."
                        )

                        pct_now = round(100.0 * state.current_tokens / state.window_tokens) if state.window_tokens else 0
                        # Send a message forcing the AI to complete with TASK DONE marker
                        force_completion_msg = {
                            "role": "user",
                            "content": (
                                f"[SYSTEM NOTICE] You sent {consecutive_thinking_count} replies in a row with no tool "
                                f"call and no completion marker, so this run is treated as stalled. This is NOT a "
                                f"context limit - the window is at {pct_now}% ({state.current_tokens} of {state.window_tokens} tokens, "
                                f"{max(0, state.window_tokens - state.current_tokens)} still free). "
                                "If the task is finished: provide your final answer and begin with "
                                "'Agentic AI: TASK DONE'. If it is NOT finished: do NOT claim completion - write a "
                                "plan file (plan_<YYYYMMDD_HHMM>_continue.md - write_file with path='' puts it in .temp/plans/) naming what is "
                                "done and the exact remaining steps, then begin with 'Agentic AI: TASK DONE' so the "
                                "next run can resume from that plan."
                            )
                        }
                        messages.append(force_completion_msg)


                        # Reset counter so we do not keep injecting on next iteration
                        consecutive_thinking_count = 0


                        # Continue loop - let provider process the force message
                        tool_iteration += 1
                        continue

                    tool_iteration += 1
                    continue


        # Loop exit fallback
        if not final_response:
            logger.warning("[AGENTIC.DEBUG] react_loop - Loop exited but no final_response, using fallback")


            # If we have accumulated thinking but loop ended without TASK DONE marker, save it anyway
            if temp_thinking:
                separator = "\n\n" + "=" * 50 + "\n\n"
                final_response = separator.join(temp_thinking)
                logger.info(f"[AGENTIC.DEBUG] react_loop - Saving {len(temp_thinking)} thinking step(s) from incomplete loop")
            else:
                final_response = ai_response if ai_response else "I've completed the tasks."
                # Keep the history contract: final answers end with the TASK DONE marker
                # (the model may have been cut off before writing it).
                if "Agentic AI: TASK DONE" not in final_response:
                    final_response = "Agentic AI: TASK DONE\n\n" + final_response


        # Final token usage log
        final_tokens = get_token_count(messages)
        total_time = time.time() - func_start


        logger.info("=" * 60)
        logger.debug(f"[AGENTIC.DEBUG] react_loop - Final token count: {final_tokens} / {state.token_limit} ({len(messages)} messages)")
        logger.debug(f"[AGENTIC.DEBUG] react_loop - Total execution time: {total_time:.2f}s")
        logger.debug(f"[AGENTIC.DEBUG] react_loop - Final response length: {len(final_response)} chars")
        logger.debug(f"[AGENTIC.DEBUG] react_loop - EXIT")
        logger.info("=" * 60)


        return final_response


    except Exception as e:
        elapsed = time.time() - func_start
    
        # ToolCompilationError inherits from RuntimeError, so it must be matched BEFORE the
        # generic (ConnectionError, TimeoutError, FileNotFoundError) classification below -
        # otherwise it is logged as "PROVIDER ERROR", hiding the real compilation failure.
        tool_comp_error = _get_tool_compilation_error()
        if tool_comp_error and isinstance(e, tool_comp_error):
            logger.error(
                f"[AGENTIC.DEBUG] react_loop - TOOL COMPILATION ERROR (non-retryable) "
                f"after {elapsed:.2f}s | iteration={tool_iteration}: {e}"
            )
        elif isinstance(e, (ConnectionError, TimeoutError)):
            logger.error(f"[AGENTIC.DEBUG] react_loop - PROVIDER ERROR after {elapsed:.2f}s | iteration={tool_iteration}")
        elif isinstance(e, FileNotFoundError):
            logger.error(f"[AGENTIC.DEBUG] react_loop - FILE NOT FOUND ERROR after {elapsed:.2f}s | iteration={tool_iteration}: {e}")
        else:
            logger.error(f"[AGENTIC.DEBUG] react_loop - UNEXPECTED ERROR ({type(e).__name__}) after {elapsed:.2f}s | iteration={tool_iteration}: {e}")


        # Even on error, log accumulated thinking if any
        if temp_thinking:
            logger.warning(f"[AGENTIC.DEBUG] react_loop - Error occurred with {len(temp_thinking)} thinking step(s) in buffer")


        raise
    finally:
        await reads.close()

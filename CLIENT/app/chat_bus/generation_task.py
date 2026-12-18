"""Background generation turn runner.

The turn work (dispatch -> retry -> post-processing) runs here as an independent
asyncio task owned by a ChatChannel, not inline in the UI WebSocket receive loop. That
is what makes "switch chat, keep generating" work: the UI socket can come and go while
the task streams into the channel (live push or bounded background buffer)."""

import asyncio
import json
import logging
import time
import uuid

from app.chat_bus.channel import ChannelStatus, ChannelWebSocket
from app.chat_bus.exec_approval import ExecApprovalState
from app.cycle_recorder import CycleRecorder
from app.websocket.message_types import (
    send_recovery_warning,
    send_system,
    send_provider_error,
    send_execution_fail,
    send_search_web_suggestion,
    send_done,
)
from app.websocket.db_ops import (
    save_assistant_message,
    save_user_message,
)
from app.websocket.turn_ops import save_turn_log
from app.workspace_finished import mark_workspace_finished
from logic import normal_mode, agentic_mode, build_normal_config, build_agentic_config
from logic.base_mode import SessionTimer  # (2026-08-23) active-time session timer (pauses on user menus)
from logic.normal import get_ollama_status_message
from utils.retry import retry_with_backoff

logger = logging.getLogger("COOLEMS.ChatBus")


def _is_user_cancelled(error) -> bool:
    """True when an error/result is a user-initiated cancellation."""
    if not isinstance(error, BaseException):
        return False
    name = type(error).__name__
    if "cancel" in name.lower():
        return True
    if name == "WebSocketDisconnect":
        return True
    if name in ("ConnectionClosed", "ConnectionClosedOK", "ConnectionClosedError"):
        return True
    return False


async def _reject_pending_steers(channel, sink, message: str, code: str) -> int:
    """Settle any steering message the loop never reached.

    A steer still queued when the turn ends can never be applied, so its row must not stay
    on "queued": drain the channel and tell attached clients why. Best-effort."""
    try:
        pending = channel.drain_steer()
    except Exception:
        pending = []
    turn_id = str(getattr(channel, "turn_id", "") or "")
    for item in pending:
        try:
            await sink.send_text(json.dumps({
                "type": "steer_rejected",
                "steer_id": item.get("id") if isinstance(item, dict) else None,
                # The steer is a fact of the turn that was running - the UI settles the
                # row inside that turn's block (never a chat bubble).
                "turn_id": turn_id,
                "content": item.get("text", "") if isinstance(item, dict) else "",
                # Placement time (when the user typed it) - the UI puts the rejected row
                # inside the turn block at that moment, like the applied steers do.
                "at_ts": item.get("received_at") if isinstance(item, dict) else None,
                "code": code,
                "message": message,
            }))
            # The block row too, so a steer that never ran still shows in the loop
            # history as "not applied" instead of vanishing.
            await sink.send_text(json.dumps({
                "type": "cycle_steer",
                "conv_id": getattr(channel, "conv_id", ""),
                "turn_id": turn_id,
                "steer_id": item.get("id") if isinstance(item, dict) else None,
                "text": item.get("text", "") if isinstance(item, dict) else "",
                "applied": False,
                "rejected": True,
                "reason": message,
                "step_no": 0,
                "at_ts": item.get("received_at") if isinstance(item, dict) else None,
            }))
        except Exception:
            pass  # UI gone - nothing to update
    return len(pending)


class _StatusSink:
    """Thin wrapper over ChannelWebSocket that keeps channel.status honest.

    queue_start / done / error / cancelled map onto ChannelStatus, driving the sidebar dot
    without extra protocol work. With `cycle` set, every streamed chunk is also captured
    into the turn's CycleRecorder, so step text lands inside the turn block; the recorder
    swallows its own errors."""

    def __init__(self, channel, inner: ChannelWebSocket, cycle=None):
        self._channel = channel
        self._inner = inner
        self.cycle = cycle

    async def send_text(self, data):
        try:
            import json as _json
            msg = _json.loads(data)
            t = msg.get("type") if isinstance(msg, dict) else None
        except (ValueError, TypeError):
            t = None
        if t == "queue_status":
            self._channel.queue_position = int(msg.get("position", 0) or 0)
            self._channel.set_status(ChannelStatus.QUEUED)
        elif t == "queue_start":
            self._channel.set_status(ChannelStatus.GENERATING)
        elif t in ("done",):
            pass  # status set by the runner after post-processing
        if self.cycle is not None and isinstance(msg, dict) and t in ("content", "thinking"):
            chunk = msg.get("content")
            if isinstance(chunk, str) and chunk:
                try:
                    self.cycle.capture(chunk, "thinking" if t == "thinking" else "answer")
                except Exception:
                    pass  # history is best-effort
        await self._inner.send_text(data)

    def __getattr__(self, name):
        return getattr(self._inner, name)


async def run_generation_turn(channel, channel_ws: ChannelWebSocket, *, db_path: str,
                              provider, tool_orchestrator, ws_key: str | None,
                              stop_events: dict, prepared: dict, api_timeout: int):
    """Run ONE chat turn to completion in the background.

    *prepared* is what the message preparation returned; this owns everything after it
    (dispatch + retry + persistence). Never raises - a failure becomes a frame and a log line."""
    conv_id = channel.conv_id
    stop_event = channel.stop_event
    sink = _StatusSink(channel, channel_ws)

    model = prepared["model"]
    agent_mode = prepared["agent_mode"]
    enable_thinking = prepared["enable_thinking"]
    enhanced_message = prepared["enhanced_message"]
    image_data = prepared["image_data"]
    image_paths = prepared["image_paths"]
    file_contents = prepared["file_contents"]
    media_files = prepared["media_files"]
    ollama_tools = prepared["ollama_tools"]
    system_prompt = prepared["system_prompt"]
    user_msg = prepared["user_msg"]

    # fresh state for this turn (the channel outlives it)
    stop_event.clear()
    channel_ws.reset_capture()
    channel._answer_persisted = False   # (2026-09-09 audit) fresh flag for this turn

    # (2026-10-23 live steering) Only an agentic turn has a next step to inject into.
    # Normal one-shot completions are refused by ChatBus.steer() with a clear message.
    channel.agent_mode = bool(agent_mode)
    # (2026-11-08) The turn id of the turn running NOW. Steering frames carry it, so the
    # UI routes a steering message into THIS turn's loop-history block instead of painting
    # a chat-level user bubble. Cleared in the finally-block when the turn ends.
    channel.turn_id = ""
    # Any steering message queued for a PREVIOUS (superseded) turn can never run now.
    # Settle its UI bubble before this new turn starts streaming.
    try:
        await _reject_pending_steers(
            channel, sink,
            "A newer message replaced the task before this steering message could be applied.",
            "task_superseded",
        )
    except Exception as e:  # pragma: no cover - defensive
        logger.debug(f"[CHATBUS] stale-steer cleanup failed (non-fatal): {e}")

    async def _persist_applied_steer(item) -> None:
        """Record one applied steering message in the conversation history.

        Called by logic.react_loop only after the text was injected. Stored raw and flagged
        `is_steer`: the model sees the correction in later turns, while the UI paints it as a
        row of the turn's loop-history block, never as a chat message."""
        text = item.get("text", "") if isinstance(item, dict) else str(item or "")
        if not text.strip():
            return
        try:
            # Blocking sqlite write -> worker thread, same rule as every other DB call
            # in the codebase (websocket/handler.py wraps save_user_message the same way).
            # get_db_connection() opens a FRESH per-call connection, so running in a
            # worker thread is safe.
            await asyncio.to_thread(
                save_user_message, db_path, conv_id, text, auto_title=False, is_steer=True
            )
        except Exception as e:
            logger.error(f"[CHATBUS] Failed to persist steering message for conv={conv_id}: {e}")

# (2026-09-24 python_exec user approval): a FRESH approval state per run - any
    # "run until task done" grant from an earlier loop is gone by design, so the next
    # python_exec in this new loop asks the user again. The channel holds it for the
    # whole turn; ToolExecutor picks it up via conversation_id -> ChatBus.
    channel.exec_approval = ExecApprovalState()

    # (2026-08-23 session stats) FRESH active-time timer for THIS turn. It counts only
    # real working time: ToolExecutor pauses it while a user-decision menu is open
    # (python_exec approval / URL consent), so the reported session time never includes
    # the minutes the AI spends waiting for a click.
    session_timer = SessionTimer()
    session_timer.start()

    # (2026-11-08 loop history) ONE recorder per agentic turn, minted HERE with a fresh
    # turn_id. That id travels on every cycle_* frame and into the persisted turn_log row,
    # which is what lets the UI bind frames to the right workspace's block (see
    # static/ui/cycle-block.js CycleBlock.target). A normal one-shot turn has no loop, so
    # it gets no block - its answer is a plain bubble.
    cycle = None
    _cycle_closed = False
    answer_msg_id = None
    if agent_mode:
        cycle = CycleRecorder(sink, conv_id, turn_id=str(uuid.uuid4()),
                              turn_started_at=time.time())
        # The id of the running turn is the identity steering frames must carry.
        channel.turn_id = cycle.turn_id
        # The live turn's recorder, so the ask_user_question tool can
        # record its card row into THIS turn's block (channel.record_runtime).
        channel.cycle = cycle
        # The sink captures streamed AI text into the recorder (speech rows), so the block
        # shows everything the AI said during this loop, not just the final answer.
        sink.cycle = cycle
        try:
            await cycle.start()
        except Exception as e:  # pragma: no cover - defensive
            logger.debug(f"[CHATBUS] cycle_start failed for conv={conv_id}: {e}")

    async def _close_cycle(final_text: str, stopped: bool) -> None:
        """Settle, persist and announce this turn's cycle history EXACTLY ONCE.

        Idempotent: settle_now() memoizes the payload, so a graceful finish and a hard cancel
        cannot produce two rows or two frames. History is best-effort."""
        nonlocal _cycle_closed
        if cycle is None or _cycle_closed:
            return
        _cycle_closed = True
        try:
            payload = cycle.settle_now(final_text or "", stopped=stopped)
            if answer_msg_id:
                save_turn_log(db_path, conv_id, payload, answer_msg_id)
            else:
                save_turn_log(db_path, conv_id, payload, None)
            await sink.send_text(json.dumps({
                "type": "cycle_end", "conv_id": conv_id,
                "turn_id": cycle.turn_id, "payload": payload,
            }))
        except Exception as e:  # pragma: no cover - history must never break a turn
            logger.debug(f"[CHATBUS] cycle history close failed for conv={conv_id}: {e}")

    try:
        conversation_history = list(prepared.get("history", []))
        final_response = ""

        async def _dispatch_ai_request():
            """Dispatch to the correct chat mode."""
            if agent_mode:
                agent_config = build_agentic_config(
                    model=model,
                    enable_thinking=enable_thinking,
                    provider=provider,
                    system_prompt=system_prompt,
                    image_data=image_data,
                    image_paths=image_paths,
                    file_contents=file_contents,
                    websocket=sink,  # streamed content captured for partial persistence + routed via channel
                    conversation_id=conv_id,
                    stop_event=stop_event,
                    tool_orchestrator=tool_orchestrator,
                    ollama_tools=ollama_tools,
                    api_key=ws_key,
                    # the connection that submitted this turn: download jobs it queues
                    # are owned by that client (not by the workspace row's legacy owner)
                    owner_ip=prepared.get("client_ip"),
                    session_timer=session_timer,
                        # (2026-10-23 live steering) the running ReAct loop drains this
                        # channel's queue at each safe boundary; the callback persists each
                        # message only after it was actually injected.
                        steer_source=channel,
                        on_steer_applied=_persist_applied_steer,
                        # (2026-11-08 loop history) this turn's recorder: steps, tools,
                        # consent cards, steers and every AI text land in one block.
                        cycle=cycle,
                    )
                result = await agentic_mode(agent_config, conversation_history, enhanced_message, media_files)
                conversation_history.append({"role": "assistant", "content": result})
                return result

            normal_config = build_normal_config(
                model=model,
                enable_thinking=enable_thinking,
                provider=provider,
                system_prompt=system_prompt,
                image_data=image_data,
                image_paths=image_paths,
                file_contents=file_contents,
                websocket=sink,
                conversation_id=conv_id,
                stop_event=stop_event,
                session_timer=session_timer,
            )
            return await normal_mode(normal_config, conversation_history, enhanced_message, media_files)

        try:
            if agent_mode:
                # The agentic loop owns its retries: call_provider_with_retry re-sends the
                # SAME in-flight messages after a restart, and resume_after_backend_outage
                # waits out a recoverable outage while keeping the in-loop context (tool
                # results, partial thinking). Wrapping the whole turn in retry_with_backoff
                # restarted the ENTIRE loop on any provider error - discarding every tool
                # result already produced and re-running side effects, up to 60 times.
                # Only normal mode (one provider call, no loop) is retried at turn level.
                try:
                    final_response, succeeded = await _dispatch_ai_request(), True
                except Exception as agentic_error:
                    final_response, succeeded = agentic_error, False
            else:
                final_response, succeeded = await retry_with_backoff(
                    func=_dispatch_ai_request,
                    websocket=sink,
                    stop_event=stop_event,
                    provider_name=provider.name,
                    auto_restart_provider=provider,
                    recovery_callback=send_recovery_warning,
                )

            # --- user cancellation: graceful stop (same behaviour as the old handler) ---
            if _is_user_cancelled(final_response):
                logger.info(f"[CHATBUS] User cancelled generation for conv={conv_id}")
                try:
                    await send_system(sink, "Generation stopped. Type new message to continue.")
                except Exception:
                    pass
                final_response = ""

                channel.set_status(ChannelStatus.CANCELLED)
                await _reject_pending_steers(
                    channel, sink,
                    "The task was stopped before this steering message could be applied.",
                    "task_stopped",
                )
                # The block must settle BEFORE 'done': the UI clears the streaming state on
                # 'done', so a cycle_end arriving after it would land in a closed block.
                await _close_cycle(channel_ws.captured_text or "", stopped=True)
                try:
                    await send_done(sink)
                except Exception:
                    pass
                return

            if not succeeded:
                # All retries exhausted or non-retryable error (NOT user cancellation)
                logger.error(f"[CHATBUS] Provider error after retries for conv={conv_id}: {final_response}")
                status_msg = get_ollama_status_message(final_response, model, api_timeout, provider=provider)
                try:
                    await send_provider_error(sink, type(final_response).__name__, str(final_response))
                    await send_execution_fail(sink, -1, type(final_response).__name__, str(final_response))
                except Exception as e:
                    logger.debug(f"[CHATBUS] error frames not delivered (UI may be gone): {e}")
                final_response = status_msg
                mark_workspace_finished(conv_id)
                channel.set_status(ChannelStatus.ERROR)

        except Exception as e:
            logger.error(f"[CHATBUS] Unexpected error for conv={conv_id}: {e}", exc_info=True)
            final_response = f"**Unexpected Error**\n\nAn unexpected error occurred: {str(e)}"
            try:
                await send_execution_fail(sink, -1, type(e).__name__, str(e))
            except Exception:
                pass
            mark_workspace_finished(conv_id)
            channel.set_status(ChannelStatus.ERROR)

        # --- persist the assistant answer (the bus guarantees this even when nobody was looking) ---
        if final_response and not stop_event.is_set():
            try:
                # (2026-12-12) Images the AI presented this turn (turn_log image rows) ride
                # the answer row too, so a history reload renders them in the assistant
                # bubble as well as inside the turn block.
                _assistant_media = None
                if cycle is not None:
                    _assistant_media = [r["path"] for r in (cycle.log.images or []) if r.get("path")]
                # The returned id links this turn's cycle-history row to the answer it
                # describes (turn_log.message_id), so a reload can place the block exactly
                # where the answer sits in the history.
                answer_msg_id = save_assistant_message(db_path, conv_id, final_response,
                                                       media_urls=_assistant_media)
                channel._answer_persisted = True  # (2026-09-09 audit) answer is now in the DB
            except Exception as e:
                logger.error(f"[CHATBUS] Failed to persist assistant message for conv={conv_id}: {e}")

            # (2026-09-08 multi-chat UI fix): mark the persisted answer on the wire. A re-attaching
            # client replays this frame BEFORE its replay_end marker, so it knows the streamed text
            # of this turn is already in the DB history and must not be rendered again (no duplicate
            # bubble) while still showing that a generation happened here.
            try:
                await sink.send_text(json.dumps({
                    "type": "answer_persisted",
                    "content_length": len(final_response),
                }))
            except Exception:
                pass  # dead channel — the frame is buffered or dropped, never fatal

        # --- search suggestion for plain (non-tool) queries, same as the old handler ---
        if not agent_mode:
            try:
                await send_search_web_suggestion(sink, user_msg, "Search same question on internet")
            except Exception as ws_err:
                logger.warning(f"[CHATBUS] search suggestion not delivered: {ws_err}")

        # (2026-10-23 live steering) Anything still queued here arrived too late for the
        # loop to inject - settle the UI bubble instead of leaving it on "queued".
        await _reject_pending_steers(
            channel, sink,
            "The task finished before this steering message could be applied. Send it as a new message.",
            "task_ended",
        )

        # Settle the turn block BEFORE 'done' (same rule as the cancel path): the UI closes
        # the open block on 'done', so cycle_end must arrive first.
        await _close_cycle(final_response or "", stopped=False)

        mark_workspace_finished(conv_id)
        channel.set_status(ChannelStatus.DONE)
        try:
            await send_done(sink)
        except Exception:
            pass

    finally:
        # (2026-11-08) This turn no longer owns the channel's steering identity. Clear it
        # ONLY if it still holds THIS turn's id: bus.submit() can start a newer turn without
        # awaiting this one's unwind, and wiping that newer id would send steering frames of
        # the running turn to a block that no longer exists.
        _own_turn_id = cycle.turn_id if cycle is not None else ""
        if _own_turn_id and channel.turn_id == _own_turn_id:
            channel.turn_id = ""
        # Same ownership rule for the recorder: a settlement that arrives
        # after this turn ends must NOT record into a newer turn's block, so the channel only
        # keeps the recorder that belongs to the turn that set it.
        if cycle is not None and getattr(channel, "cycle", None) is cycle:
            channel.cycle = None
        # (2026-08-23 session stats) settle this turn's ACTIVE time on EVERY exit path
        # (done / cancel / error - the early 'return' after a user Stop included).
        # Paused time (approval menus) is excluded.
        try:
            _elapsed = float(session_timer.stop())
            logger.info(f"[CHATBUS] Session time settled for conv={conv_id}: {_elapsed:.1f}s active (approval-menu pauses excluded)")
        except Exception as e:  # pragma: no cover - stats must never break the turn
            logger.debug(f"Session timer settle failed for conv={conv_id}: {e}")

        # (2026-11-08 loop history) Safety net: if any path above raised before reaching
        # _close_cycle(), the turn's block must still settle (partial steps/tools/consent
        # are facts). Idempotent - a turn that already closed is a no-op.
        try:
            await _close_cycle(final_response if 'final_response' in locals() else "",
                               stopped=bool(stop_event.is_set()))
        except Exception as e:  # pragma: no cover - history must never break a turn
            logger.debug(f"[CHATBUS] cycle settle in finally failed for conv={conv_id}: {e}")

        # Drop every card this turn never got an answer for and tell the UI to withdraw
        # it. Fail-closed: each waiter gets 'deny'. A question card also leaves the
        # channel's pending store, or /api/runtime would keep advertising a card whose
        # future is gone and a reload would re-render one that can never be answered.
        try:
            _state = getattr(channel, "exec_approval", None)
            if _state is not None:
                for _rid, _kind in _state.cancel_all():
                    if _kind == "question":
                        channel.drop_pending_question(_rid)
                    try:
                        await sink.send_text(json.dumps({
                            "type": "consent_cancelled",
                            "conv_id": conv_id,
                            "turn_id": str(getattr(channel, "turn_id", "") or ""),
                            "request_id": _rid,
                            "kind": _kind,
                        }))
                    except Exception:
                        pass  # UI gone - the card is dead either way
        except Exception as e:  # pragma: no cover - cleanup must never break the turn
            logger.debug(f"[CHATBUS] consent cleanup in finally failed for conv={conv_id}: {e}")


def register_stop_event(stop_events: dict, conv_id: str, event: asyncio.Event) -> None:
    """Keep the legacy stop_events dict in sync so /api/stop/{conv_id} keeps working."""
    stop_events[conv_id] = {"event": event, "created_at": time.time()}


def unregister_stop_event(stop_events: dict, conv_id: str, event: asyncio.Event) -> None:
    """Remove the entry ONLY when it still holds THIS channel's event."""
    entry = stop_events.get(conv_id)
    if entry is not None:
        ev = entry.get("event") if isinstance(entry, dict) else entry
        if ev is event or ev is None:
            del stop_events[conv_id]

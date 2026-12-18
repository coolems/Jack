"""ChatBus - registry of per-chat background sessions.

One ChatChannel per conversation id; each channel owns its generation task, stop event and
frame buffer. The UI WebSocket handler is a subscriber: it attaches/detaches its socket to
the channel instead of owning the turn inline, so several chats can generate at once and
switching chats in the browser never kills a running session.

Responsibilities (and ONLY these):
  * get_or_create / submit - create or reuse a channel, spawn the background task
  * attach / detach - UI socket lifecycle per conversation
  * steer - queue a mid-run user message for the live agentic turn
  * stop - cancel queued-or-running work for one chat (/api/stop)
  * stop_all - cancel EVERY live session (UI closed / backend shutdown)
  * stale cleanup - drop channels idle too long

STOP CONTRACT: the UI's red stop button and the window-close path both rely on this bus. A
chat that is generating or queued ALWAYS has a live channel with a running task, and
/api/stop routes through it (see routers/agent/), so the button cannot report "No active
generation found" for a chat that visibly shows as working.
"""

import asyncio
import json
import logging
import time

from .channel import ChatChannel, ChannelStatus, ChannelWebSocket
from .generation_task import run_generation_turn, register_stop_event, unregister_stop_event

logger = logging.getLogger("COOLEMS.ChatBus")

# Hard-cancel backstop: after this many seconds a stop-requested turn that has not unwound
# on its own (e.g. stuck inside a long tool execution) is force-cancelled. Keep it short -
# the graceful path normally wins within milliseconds to a couple of seconds.
STOP_HARD_CANCEL_GRACE_SEC = 5.0

# Strong references for the tasks this module fires and forgets. The event loop only keeps
# WEAK references to tasks, so an unreferenced task may be garbage collected mid-execution
# (documented CPython asyncio caveat) - for the stop backstop that would silently leave a
# stuck turn running. Every such task is parked here and dropped when it finishes.
_background_tasks: set[asyncio.Task] = set()


def _spawn_background(coro, *, name: str) -> asyncio.Task:
    """Schedule *coro* and keep a strong reference until it finishes."""
    task = asyncio.create_task(coro, name=name)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


def _abort_live_tools(conv_id: str) -> int:
    """Kill the code this chat is running right now (best-effort); returns how many calls.

    A chat Stop cannot unblock a tool that runs in a worker thread (asyncio.to_thread):
    cancelling the turn only cancels the AWAIT, so the child process would keep working.
    Tools that support an out-of-band kill (python_exec) are signalled here instead, so the
    call returns an "aborted" result and the turn unwinds on its own.
    """
    try:
        from . import pyexec_abort
        return pyexec_abort.abort_all(conv_id)
    except Exception as e:  # pragma: no cover - a broken registry must never break Stop
        logger.debug(f"[CHATBUS] tool abort for conv={conv_id} failed: {e}")
        return 0


class ChatBus:
    """conv_id -> ChatChannel registry with background generation tasks."""

    def __init__(self, *, db_path: str, provider, model_name: str, api_timeout: int,
                 tool_orchestrator, stop_events: dict,
                 stop_grace_sec: float | None = None):
        self._db_path = db_path
        self._provider = provider
        self._model_name = model_name
        self._api_timeout = api_timeout
        self._tool_orchestrator = tool_orchestrator
        # legacy stop_events dict stays the source of truth for /api/stop (kept in sync)
        self._stop_events = stop_events
        # tests may shrink this to keep suites fast; production keeps the default
        self._stop_grace_sec = float(stop_grace_sec if stop_grace_sec is not None else STOP_HARD_CANCEL_GRACE_SEC)

        self._channels: dict[str, ChatChannel] = {}
        self._ws_key: str | None = None      # fallback when a turn carries no submitting key
        self._cleanup_task: asyncio.Task | None = None
        # (2026-09-10 stale-task fix) The event loop that owns this bus' generation tasks.
        # stop_all() may be called from a DIFFERENT thread/loop (e.g. the uvicorn shutdown
        # path or a foreign asyncio.run in tests); task.cancel() is cross-loop safe but
        # awaiting the unwind is not - when called off-loop we schedule the awaits on the
        # owner loop instead of deadlocking/corrupting state.
        self._owner_loop: asyncio.AbstractEventLoop | None = None

    # --- context ------------------------------------------------------------------

    def set_ws_key(self, ws_key) -> None:
        """Remember the authenticated API key (used for role-based tool filtering)."""
        if ws_key and self._ws_key is None:
            self._ws_key = ws_key

    @property
    def channels(self) -> dict[str, ChatChannel]:
        return self._channels

    # --- owner loop (cross-thread safe stop_all) --------------------------------------

    def _bind_owner_loop(self) -> None:
        """Remember the event loop that runs this bus' generation tasks.

        Called from hot paths (attach/submit) so the binding is done by the FIRST real
        activity on the main uvicorn loop - before any shutdown or foreign-thread call
        can happen. No-op once bound."""
        if self._owner_loop is None:
            try:
                self._owner_loop = asyncio.get_running_loop()
                logger.debug("[CHATBUS] Owner event loop bound (stop_all cross-loop support)")
            except RuntimeError:
                pass  # no running loop here - will bind on next hot-path call

    async def stop_all(self, reason: str = "ui-closed") -> dict:
        """Stop EVERY live chat session (all tasks). Returns a summary dict.

        Used when the UI closes/crashes or the CLIENT backend shuts down: the user's
        contract is that no task keeps running once the window goes away. Each channel
        gets its stop event set (cooperative abort at every loop boundary) AND its task
        cancelled immediately (hard backstop for tool-execution windows that do not poll
        the event). Unwinds are awaited with a bounded timeout so this never hangs.

        Cross-loop safe: called from another thread/loop it schedules the per-channel
        awaits on the owner loop and waits with a bounded timeout instead of deadlocking.
        """
        self._bind_owner_loop()
        live = [ch for ch in list(self._channels.values())
                if ch.task is not None and not ch.task.done()]

        async def _stop_one(ch: ChatChannel) -> bool:
            # Fail any steering message still waiting for an injection point BEFORE the
            # stop notification, so the UI can settle its bubble honestly.
            try:
                await self._reject_pending_steers(
                    ch,
                    "The task was stopped before this steering message could be applied.",
                    "task_stopped",
                )
            except Exception:
                pass
            try:
                await ch.emit_frame({"type": "system",
                                     "content": f"Generation stopped ({reason}). Type new message to continue."})
            except Exception:
                pass
            if not ch.stop_event.is_set():
                ch.stop_event.set()
            # Same rule as stop(): a tool running in a worker thread is not reachable by
            # task.cancel(), so kill the abortable ones explicitly before cancelling.
            _abort_live_tools(ch.conv_id)
            task = ch.task
            try:
                if task is not None and not task.done():
                    task.cancel()
                    # Observe the unwind WITHOUT swallowing our own cancellation:
                    # asyncio.wait reports the observed task's state instead of raising it.
                    await asyncio.wait({task}, timeout=self._stop_grace_sec + 1.0)
            except Exception as e:  # pragma: no cover - defensive
                logger.debug(f"[CHATBUS] stop_all wait failed for conv={ch.conv_id}: {e}")
            if ch.status not in (ChannelStatus.CANCELLED, ChannelStatus.ERROR):
                ch.set_status(ChannelStatus.CANCELLED)
            return True

        stopped = 0
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        if self._owner_loop is not None and running is not self._owner_loop:
            # Foreign thread/loop (e.g. test harness, or a shutdown path that lost its loop):
            # hop onto the owner loop for the awaits; bounded wait so we never hang a caller.
            async def _run_all():
                nonlocal stopped
                for ch in live:
                    if await _stop_one(ch):
                        stopped += 1

            fut = asyncio.run_coroutine_threadsafe(_run_all(), self._owner_loop)
            try:
                fut.result(timeout=5.0 + (self._stop_grace_sec + 1.0) * len(live))
            except Exception as e:  # pragma: no cover - defensive
                logger.warning(f"[CHATBUS] stop_all cross-loop wait failed: {e}")
        else:
            for ch in live:
                if await _stop_one(ch):
                    stopped += 1

        logger.info(f"[CHATBUS] stop_all({reason}): stopped {stopped} live session(s) "
                    f"of {len(self._channels)} channel(s)")
        return {"stopped": stopped, "total_channels": len(self._channels), "reason": reason}

    # --- channel lifecycle -----------------------------------------------------------

    def get_or_create(self, conv_id: str) -> ChatChannel:
        ch = self._channels.get(conv_id)
        if ch is None:
            ch = ChatChannel(conv_id)
            self._channels[conv_id] = ch
            logger.debug(f"[CHATBUS] Channel created for conv={conv_id}")
        return ch

    def attach(self, ws, conv_id: str):
        """Attach a UI socket to its channel; returns the channel."""
        self._bind_owner_loop()
        ch = self.get_or_create(conv_id)
        ch.attach(ws)
        logger.debug(f"[CHATBUS] UI attached to conv={conv_id} "
                     f"(status={ch.status.value}, buffered={len(ch.buffered_frames())})")
        return ch

    def detach(self, ws, conv_id: str) -> None:
        """Detach a UI socket. The channel (and any running generation) keeps living."""
        ch = self._channels.get(conv_id)
        if ch is not None:
            last = ch.detach(ws)
            logger.debug(f"[CHATBUS] UI detached from conv={conv_id} "
                         f"(status={ch.status.value}, still_attached=not {last})")

    # --- generation -------------------------------------------------------------------

    async def submit(self, ws, conv_id: str, prepared: dict) -> ChatChannel:
        """Start a background generation turn for *prepared* (handler._prepare_user_message).

        A chat with a live session stops it first: a new user message always supersedes the
        generation in flight.
        """
        self._bind_owner_loop()
        ch = self.get_or_create(conv_id)

        if ch.task is not None and not ch.task.done():
            logger.info(f"[CHATBUS] New message supersedes live session for conv={conv_id} — stopping it")
            await self.stop(conv_id, send_frame=False)

        channel_ws = ChannelWebSocket(ch)
        register_stop_event(self._stop_events, conv_id, ch.stop_event)
        ch.set_status(ChannelStatus.GENERATING)  # may be corrected to QUEUED by queue_status frames
        # (2026-10-23 live steering) mark the mode BEFORE the task starts, so a steer sent
        # in the tiny window between submit() and run_generation_turn() is not refused.
        ch.agent_mode = bool(prepared.get("agent_mode"))
        prepared = dict(prepared)
        prepared["history"] = list(prepared.get("history", []))

        task = asyncio.create_task(
            self._guarded_turn(ch, channel_ws, prepared),
            name=f"chat-turn-{conv_id[:8]}",
        )
        ch.task = task
        return ch

    async def steer(self, conv_id: str, text: str, steer_id: str | None = None):
        """Queue a mid-run user message for this chat's LIVE agentic turn.
        Live steering: the UI lets the user keep typing while the agent works; pressing
        Enter sends the text here instead of starting a new turn. The running ReAct loop
        drains this queue at its next safe boundary and injects the text as a fresh user
        instruction (see logic/react_loop._apply_pending_steers), so the current task
        continues with the correction instead of being killed and restarted.
        """
        self._bind_owner_loop()
        text = (text or "").strip()
        if not text:
            return False, "The steering message is empty.", "empty"

        ch = self._channels.get(conv_id)
        if ch is None or ch.task is None or ch.task.done():
            return (False,
                    "The task already finished - send this as a normal message.",
                    "no_active_turn")
        if not getattr(ch, "agent_mode", False):
            return (False,
                    "Steering is only available while an Agent-mode task is running. "
                    "Use Stop to interrupt this response.",
                    "not_agentic")
        if ch.stop_event.is_set():
            return (False,
                    "This task is being stopped - send the message as a new turn instead.",
                    "task_stopping")

        item = ch.queue_steer(text, steer_id)
        logger.info(f"[CHATBUS] Steering message queued for conv={conv_id} "
                    f"(id={item['id'][:12]}, pending={ch.pending_steer_count()})")
        return True, item, ""

    async def _reject_pending_steers(self, ch: ChatChannel, message: str, code: str) -> int:
        """Tell attached UI clients that still-queued steering messages will never run.

        Used on stop/stop_all so a pending steer bubble cannot stay stuck at "queued"
        forever when the turn is torn down before the loop reached an injection point.
        Best-effort: a dead channel must never break the stop path.
        """
        pending = ch.drain_steer()
        turn_id = str(getattr(ch, "turn_id", "") or "")
        for item in pending:
            try:
                await ch.emit_frame({
                    "type": "steer_rejected",
                    "steer_id": item.get("id"),
                    # The steer belongs to the turn that was running when it was typed -
                    # the UI settles that turn's block row, never a chat bubble.
                    "turn_id": turn_id,
                    "content": item.get("text", ""),
                    # Placement time (when the user typed it), same as steer_applied.
                    "at_ts": item.get("received_at"),
                    "code": code,
                    "message": message,
                })
                # The loop-history row too, so a steer that never ran still reads in the
                # turn's block as "not applied" instead of disappearing.
                await ch.emit_frame({
                    "type": "cycle_steer",
                    "conv_id": ch.conv_id,
                    "turn_id": turn_id,
                    "steer_id": item.get("id"),
                    "text": item.get("text", ""),
                    "applied": False,
                    "rejected": True,
                    "reason": message,
                    "step_no": 0,
                    "at_ts": item.get("received_at"),
                })
            except Exception:
                pass  # UI gone - nothing to update
        return len(pending)

    async def _guarded_turn(self, ch: ChatChannel, channel_ws: ChannelWebSocket, prepared: dict) -> None:
        """Run the turn; on completion clean up the legacy stop-event entry."""
        try:
            await run_generation_turn(
                ch, channel_ws,
                db_path=self._db_path,
                provider=self._provider,
                tool_orchestrator=self._tool_orchestrator,
                ws_key=prepared.get("ws_key") or self._ws_key,
                stop_events=self._stop_events,
                prepared=prepared,
                api_timeout=self._api_timeout,
            )
        except asyncio.CancelledError:
            ch.set_status(ChannelStatus.CANCELLED)
            # (2026-09-10 stale-task fix) a HARD-cancelled turn dies here without the
            # graceful unwind of run_generation_turn - still settle attached UI clients by
            # emitting the terminal 'done' frame, so no tab is left with a stuck red button.
            try:
                await channel_ws.send_text(json.dumps({"type": "done"}))
            except Exception:
                pass  # second cancellation or dead channel - nothing more we can do
            raise
        except Exception as e:  # pragma: no cover - defensive: turn must never die silently
            logger.error(f"[CHATBUS] Turn crashed for conv={ch.conv_id}: {e}", exc_info=True)
            ch.set_status(ChannelStatus.ERROR)
        finally:
            unregister_stop_event(self._stop_events, ch.conv_id, ch.stop_event)
            # (2026-09-09 audit fix): drop the buffered tail once a turn's answer is PERSISTED.
            # Replay only matters for an IN-FLIGHT turn: while it streams with nobody attached,
            # its chunks are the ONLY copy (the DB gets them later). Once save_assistant_message
            # has run, a re-attaching UI reloads that answer from the DB history anyway, so stale
            # frames left here would be replayed and rendered as a DUPLICATE assistant bubble before
            # the chat_status frame marks the chat idle. Two guards:
            #   * ch._answer_persisted - only set by THIS turn after successful persistence, so a
            #     finished-but-unpersisted turn (error/cancel) keeps its replayable tail;
            #   * task ownership - bus.submit() supersedes a live turn WITHOUT awaiting the old
            #     task's unwind, and the new turn streams into the SAME buffer: only clear when no
            #     newer task has taken over this channel in the meantime.
            if ch._answer_persisted and ch.task is asyncio.current_task():
                ch.clear_buffer()

    # --- cancellation -------------------------------------------------------------------

    async def stop(self, conv_id: str, send_frame: bool = True) -> bool:
        """Stop a chat's session (queued or running). Returns True when something was active.

        Two layers (see module docstring): cooperative stop_event + hard-cancel backstop so
        the red Stop button ALWAYS stops the task - even if it is stuck inside a long tool
        execution that does not poll the event on its own.
        """
        ch = self._channels.get(conv_id)
        if ch is None or (ch.task is None and not ch.stop_event.is_set()):
            return False
        if not ch.stop_event.is_set():
            ch.stop_event.set()

        task = ch.task
        if task is not None and not task.done():
            # Hard backstop: only fires when the graceful unwind did NOT finish in time.
            async def _backstop(t=task):
                try:
                    await asyncio.sleep(self._stop_grace_sec)
                except asyncio.CancelledError:
                    return  # bus stopped / app shutting down - nothing to enforce anymore
                if not t.done():
                    # A tool that started AFTER the stop request is still killable work:
                    # signal it once more before the await itself is cancelled.
                    _abort_live_tools(conv_id)
                    logger.warning(f"[CHATBUS] conv={conv_id} did not stop within "
                                   f"{self._stop_grace_sec:.0f}s of the stop request - hard-cancelling task")
                    t.cancel()

            _spawn_background(_backstop(), name=f"chat-stop-backstop-{conv_id[:8]}")

        # The turn may be inside a tool running in a worker thread (asyncio.to_thread);
        # cancelling the task would only cancel the AWAIT and leave that work running. Kill
        # the abortable calls now so the graceful path wins within the grace window.
        _abort_live_tools(conv_id)

        logger.info(f"[CHATBUS] Stop requested for conv={conv_id} "
                    f"(status={ch.status.value}, task_running={bool(ch.task and not ch.task.done())})")
        # A steering message still waiting for an injection point will never run now.
        await self._reject_pending_steers(
            ch,
            "The task was stopped before this steering message could be applied.",
            "task_stopped",
        )
        if send_frame:
            try:
                await ch.emit_frame({"type": "system",
                                     "content": "Generation stopped. Type new message to continue."})
            except Exception:
                pass
        return True

    # --- stale cleanup (replaces endpoints._cleanup_stale_stop_events) -------------------

    def start_cleanup(self, interval_sec: int = 300) -> None:
        """Drop channels idle too long and prune the legacy stop_events dict alongside."""
        if self._cleanup_task is not None:
            return

        async def _loop():
            while True:
                await asyncio.sleep(interval_sec)
                try:
                    now = time.time()
                    stale = []
                    for cid, ch in list(self._channels.items()):
                        task_idle = ch.task is None or ch.task.done()
                        if not ch.subscribers and task_idle and now - ch.last_activity > interval_sec:
                            stale.append(cid)
                    for cid in stale:
                        del self._channels[cid]
                    # prune the legacy stop_events dict on the same cadence
                    for cid, e in list(self._stop_events.items()):
                        created = e.get("created_at", 0) if isinstance(e, dict) else 0
                        if now - created > interval_sec:
                            self._stop_events.pop(cid, None)
                except Exception as e:  # pragma: no cover - cleanup must never raise
                    logger.debug(f"[CHATBUS] cleanup tick failed: {e}")

        self._cleanup_task = asyncio.create_task(_loop(), name="chat-bus-cleanup")
        logger.info("[CHATBUS] Stale-channel cleanup task started (10 min interval)")

    def stop_cleanup(self) -> None:
        if self._cleanup_task is not None and not self._cleanup_task.done():
            self._cleanup_task.cancel()
        self._cleanup_task = None


# ---------------------------------------------------------------------------
# Module-level singleton (created at app startup; tests build their own bus).
# ---------------------------------------------------------------------------

_bus: ChatBus | None = None


def set_chat_bus(bus: ChatBus) -> None:
    global _bus
    _bus = bus


def get_chat_bus() -> ChatBus | None:
    return _bus

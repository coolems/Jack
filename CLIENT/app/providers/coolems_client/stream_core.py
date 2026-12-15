"""Frame loop for ONE chat request over an already-authenticated WebSocket.

Shared by the one-shot transports (direct_mode, relay_mode) and the persistent direct
chat channel (chat_channel): sends the request frame, relays content/thinking chunks to
the UI websocket, captures response / tool_calls / token_stats, maps SERVER error frames
to typed exceptions, and returns at the terminal frame.

Stop handling has two modes:
  close_on_stop=True   one-shot socket: the stop watcher sends "stop" AND closes the
                       socket (the disconnect is what makes the SERVER abort generation).
  close_on_stop=False  persistent socket: only the "stop" frame is sent and the loop
                       keeps draining (nothing is forwarded to the UI) until the SERVER's
                       terminal frame, bounded by STOP_GRACE_SEC, so the socket stays
                       usable for the next request. UserCancelled.socket_clean tells the
                       caller whether that terminal frame arrived (socket reusable).
"""

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from client_config import (
    PROVIDER_STREAM_WAIT_TIMEOUT_SEC,
    PROVIDER_STREAM_IDLE_TIMEOUT_SEC,
)
from .errors import ServerUnreachableError, StreamStalledError
from .lang_tag import LangTagGate, strip_lang_tag

logger = logging.getLogger("COOLEMS.Provider.CoolemsClient")

# How long a persistent socket waits for the SERVER's terminal frame after "stop" before
# the socket is dropped (the disconnect then aborts the generation server-side).
STOP_GRACE_SEC = 10.0

# Frames that prove the SERVER started answering THIS request (ends the WAIT phase and
# switches the watchdog to the shorter IDLE budget). queue_status only says "still queued".
_ANSWER_STARTED_FRAMES = frozenset({
    "queue_start", "content", "thinking", "response", "tool_calls", "token_stats",
    "done", "error", "cancelled",
})


class UserCancelled(Exception):
    """Raised when the user clicks stop — NOT an error, just a clean cancellation.

    socket_clean=True means the stream ended on the SERVER's own terminal frame, so a
    persistent socket has no trailing frames left and can carry the next request.
    """

    def __init__(self, message: str = "User cancelled generation.", *, socket_clean: bool = False):
        super().__init__(message)
        self.socket_clean = socket_clean


def build_request_payload(model: str, messages: List[Dict], temperature: Any,
                          enable_thinking: Any, conv_id: Optional[str], tools: list = None) -> dict:
    """The chat request frame every transport sends (same field set for all)."""
    return {
        "type": "request", "model": model, "messages": messages,
        "temperature": temperature, "enable_thinking": enable_thinking,
        "conv_id": conv_id or "", "tools": tools if tools else []
    }


async def _emit(ui_websocket: Any, frame: dict) -> None:
    """Forward one frame to the UI websocket (no-op when there is none)."""
    if ui_websocket is not None:
        await ui_websocket.send_text(json.dumps(frame))


async def stream_chat_request(provider, ws, *, model: str, messages: List[Dict],
                              ui_websocket: Any, temperature: float = 0.7,
                              enable_thinking: Any = False, conv_id: Optional[str] = None,
                              tools: list = None, stop_event: Optional[asyncio.Event] = None,
                              close_on_stop: bool = True, label: str = "Direct WS"
                              ) -> Tuple[str, Any]:
    """Send one request on *ws* and read frames until the terminal one.

    Raises: UserCancelled (stop), ServerUnreachableError (socket lost while streaming),
    the typed error from raise_for_error_frame ('error' frame), RuntimeError (SERVER
    'cancelled' frame nobody asked to stop), StreamStalledError (watchdog: no frame within
    the WAIT budget before the answer starts, or the IDLE budget between frames).
    """
    import websockets.exceptions  # explicit submodule: `import websockets` alone does not bind it
    from app.providers import TokenStats

    await ws.send(json.dumps(build_request_payload(
        model, messages, temperature, enable_thinking, conv_id, tools)))

    final_response = None
    token_stats = TokenStats()
    lang_gate = LangTagGate()   # the reply's leading [LANG:xx] header -> {"type": "lang"} frame
    lang_sent = False
    stop_fired_at = None      # event-loop time the user pressed stop (persistent grace)
    loop = asyncio.get_running_loop()
    stop_task = None

    if stop_event:
        async def _stop_watcher():
            nonlocal stop_fired_at
            await stop_event.wait()
            stop_fired_at = loop.time()
            logger.info(f"[CLIENT] Stop event set — {'closing' if close_on_stop else 'stopping'} "
                        f"{label} for conv={conv_id}")
            try:
                await ws.send(json.dumps({"type": "stop", "conv_id": conv_id or ""}))
            except Exception:
                pass  # Connection may already be half-closed, ignore
            if close_on_stop:
                # The watcher MUST close the socket itself: the disconnect is what makes the
                # SERVER abort generation immediately (sending only "stop" left it running).
                try:
                    await ws.close()
                except Exception:
                    pass  # already closed - fine

        stop_task = asyncio.create_task(_stop_watcher())

    msg_count = 0
    # STREAM WATCHDOG (M3): every frame is proof of life. Instead of one ws.recv() wait of
    # the whole provider budget (9300 s), silence is bounded per phase:
    #   WAIT - request sent, the SERVER has not started answering yet (it may be queued
    #          behind another generation): stream_wait_timeout.
    #   IDLE - the answer started: stream_idle_timeout between frames.
    # provider._timeout stays the hard ceiling for the whole call.
    wait_budget = float(getattr(provider, "stream_wait_timeout", PROVIDER_STREAM_WAIT_TIMEOUT_SEC))
    idle_budget = float(getattr(provider, "stream_idle_timeout", PROVIDER_STREAM_IDLE_TIMEOUT_SEC))
    overall_budget = float(getattr(provider, "_timeout", 0) or 0)
    deadline = loop.time() + overall_budget if overall_budget > 0 else None
    last_frame_at = loop.time()
    answering = False          # the SERVER started answering THIS request
    try:
        while True:
            now = loop.time()
            phase = "idle" if answering else "wait"
            phase_budget = idle_budget if answering else wait_budget
            overall_left = None if deadline is None else deadline - now
            if overall_left is not None and overall_left <= 0:
                raise StreamStalledError(
                    f"Provider call exceeded its overall budget of {int(overall_budget)}s "
                    f"without finishing (conv {conv_id or '-'}).",
                    phase=phase, seconds=now - last_frame_at,
                )
            wait_timeout = phase_budget if overall_left is None else min(phase_budget, overall_left)
            overall_is_the_bound = overall_left is not None and overall_left <= phase_budget
            if stop_fired_at is not None and not close_on_stop:
                remaining = STOP_GRACE_SEC - (loop.time() - stop_fired_at)
                if remaining <= 0:
                    raise UserCancelled("User cancelled generation.")
                wait_timeout = min(wait_timeout, remaining)
            try:
                raw_msg = await asyncio.wait_for(ws.recv(), timeout=wait_timeout)
            except asyncio.TimeoutError:
                if stop_fired_at is not None and not close_on_stop:
                    raise UserCancelled("User cancelled generation.") from None
                silence = loop.time() - last_frame_at
                if overall_is_the_bound:
                    raise StreamStalledError(
                        f"Provider call exceeded its overall budget of {int(overall_budget)}s "
                        f"without finishing (conv {conv_id or '-'}).",
                        phase=phase, seconds=silence,
                    ) from None
                if answering:
                    text = (f"SERVER stopped answering mid-stream: no frame for "
                            f"{int(round(silence))}s while generating (conv {conv_id or '-'}). "
                            f"The connection was closed.")
                else:
                    text = (f"SERVER never started answering: no frame for "
                            f"{int(round(silence))}s after the request was sent "
                            f"(conv {conv_id or '-'}). The connection was closed.")
                raise StreamStalledError(text, phase=phase, seconds=silence) from None
            last_frame_at = loop.time()
            msg = json.loads(raw_msg)
            t = msg.get("type", "")
            if not answering and t in _ANSWER_STARTED_FRAMES:
                answering = True
            msg_count += 1
            logger.debug(f"[CLIENT] {label} frame #{msg_count}: type={t}")

            if t == "done":
                if stop_fired_at is not None and not close_on_stop:
                    # The SERVER finished winding down after our stop: clean and reusable.
                    raise UserCancelled("User cancelled generation.", socket_clean=True) from None
                logger.info(f"[CLIENT] Received done after {msg_count} frames")
                break
            if t == "cancelled":
                # SERVER dropped the request (stopped while queued / worker abort): terminal.
                if stop_event is not None and stop_event.is_set():
                    raise UserCancelled("User cancelled generation.", socket_clean=True) from None
                raise RuntimeError("SERVER cancelled the request before it ran")
            if t == "error":
                if stop_fired_at is not None and not close_on_stop:
                    raise UserCancelled("User cancelled generation.") from None
                # Recoverable outage (engine down/restarting) -> typed error; anything
                # else stays RuntimeError. Shared helper keeps both transports identical.
                from .errors import raise_for_error_frame
                raise_for_error_frame(msg)

            if stop_fired_at is not None and not close_on_stop:
                continue  # draining after stop: nothing is kept or forwarded to the UI

            if t == "content":
                # The model's [LANG:xx] header opens the FINAL answer: the gate holds back
                # at most a possible header prefix, reports the language as its own frame
                # (BEFORE the answer text), and the header itself never reaches the UI.
                parts = lang_gate.feed(msg.get("content", ""))
                if lang_gate.lang and not lang_sent:
                    lang_sent = True
                    await _emit(ui_websocket, {"type": "lang", "lang": lang_gate.lang})
                for part in parts:
                    await _emit(ui_websocket, {"type": "content", "content": part})
            elif t == "thinking":
                chunk = msg.get("content", "")
                if chunk:
                    await _emit(ui_websocket, {"type": "thinking", "content": chunk})
            elif t == "response":
                # Flush text the gate held back (an unfinished header prefix), then strip
                # the header from the authoritative final text.
                for part in lang_gate.finish():
                    await _emit(ui_websocket, {"type": "content", "content": part})
                header_lang, final_response = strip_lang_tag(msg.get("content", ""))
                if header_lang and not lang_sent:
                    lang_sent = True
                    await _emit(ui_websocket, {"type": "lang", "lang": header_lang})
                logger.info(f"[CLIENT] Received final response via {label}")
            elif t == "token_stats":
                # Refresh the in-memory license cache from the SERVER payload
                # carried on every stats frame.
                try:
                    import app.license_cache as _lic
                    if msg.get("license") is not None:
                        _lic.update_from_frame(msg["license"])
                except Exception:  # pragma: no cover - display-only, never break streaming
                    pass
                token_stats = TokenStats(
                    prompt_tokens=msg.get("prompt_tokens", 0),
                    generated_tokens=msg.get("generated_tokens", 0),
                    generation_speed=msg.get("generation_speed"),
                    total_duration=msg.get("total_duration", 0.0),
                    provider_name="coolems_server", model=model,
                    context_window=msg.get("context_window", 131072),
                    truncated=bool(msg.get("truncated", False)),
                    discarded_tool_calls=bool(msg.get("discarded_tool_calls", False)),
                )
            elif t == "tool_calls":
                final_response = json.dumps(msg)
                logger.info(f"[CLIENT] Received tool_calls via {label}")
            # any other frame (queue_start / queue_status / fleet_status / ...) is ignored
    except websockets.exceptions.ConnectionClosed as e:
        # Check if this was caused by user clicking stop — NOT an error then
        if stop_event and stop_event.is_set():
            logger.info(f"[CLIENT] {label} closed due to user stop (conv={conv_id})")
            raise UserCancelled("User cancelled generation.") from None
        # Server disconnected without us requesting stop — this IS an issue.
        # (2026-11 outage) the SERVER died or restarted: recoverable, so the resume loop can
        # wait for it and re-send the in-flight messages.
        logger.warning(f"[CLIENT] {label} closed unexpectedly: {e}")
        raise ServerUnreachableError(f"SERVER connection lost: {e}") from None
    finally:
        if stop_task and not stop_task.done():
            stop_task.cancel()
            try:
                await stop_task
            except (asyncio.CancelledError, Exception):
                pass

    for part in lang_gate.finish():   # reply ended on a held prefix (no response frame)
        await _emit(ui_websocket, {"type": "content", "content": part})

    result = final_response if final_response is not None else ""
    return result, token_stats

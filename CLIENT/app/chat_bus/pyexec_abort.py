"""Abort registry for running python_exec calls.

One threading.Event per live python_exec tool call, keyed by (conv_id, call_id).
The UI's Abort button POSTs /api/pyexec-abort/{conv_id}/{call_id}; the endpoint
sets the event; python_exec's poll loop (tools/exec_tools/python_exec.py, running
on the worker thread via asyncio.to_thread) sees it, kills the child process tree
and returns an "EXECUTION ABORTED BY USER" result instead of waiting out the full
FILE_EXEC_TIMEOUT.

The event travels to the tool through the SAME context bridge the network-consent
relay uses: ToolExecutor registers it here and hands it to
RemoteToolOrchestrator.execute_tool(abort_event=...), which stores it on the
per-call threading.local context that python_exec reads. A plain Event is safe to
share across threads - no asyncio plumbing needed.
"""

import logging
import threading

logger = logging.getLogger("COOLEMS.ChatBus.PyExecAbort")

_lock = threading.Lock()
_events: dict = {}   # (conv_id, call_id) -> threading.Event


def register(conv_id: str, call_id: str) -> threading.Event:
    """Create + register the abort Event for one live python_exec call."""
    ev = threading.Event()
    with _lock:
        _events[(conv_id, call_id)] = ev
    return ev


def register_event(conv_id: str, call_id: str, event: threading.Event) -> threading.Event:
    """Register a caller-owned Event for one live python_exec call.

    Background jobs own their Event so the job registry can signal cancel/timeout;
    registering it here as well keeps the UI Abort button and chat-stop abort_all
    working for the same live call."""
    with _lock:
        _events[(conv_id, call_id)] = event
    return event


def unregister(conv_id: str, call_id: str) -> None:
    """Drop the entry once the call returned (idempotent)."""
    with _lock:
        _events.pop((conv_id, call_id), None)


def abort(conv_id: str, call_id: str) -> bool:
    """Signal the running call to stop. True when a live call was found."""
    with _lock:
        ev = _events.get((conv_id, call_id))
    if ev is None:
        logger.info(f"[PYEXEC-ABORT] conv={conv_id} call={call_id} -> no running call")
        return False
    ev.set()
    logger.info(f"[PYEXEC-ABORT] conv={conv_id} call={call_id} -> abort signalled")
    return True


def abort_all(conv_id: str) -> int:
    """Signal EVERY live python_exec call of one conversation; returns how many.

    Used by the stop path (ChatBus.stop / stop_all): a chat Stop must also kill the code
    the AI is running right now, otherwise the turn unwinds while the child process keeps
    working in the background. Conversation-scoped: other chats keep running.
    """
    with _lock:
        targets = [(key[1], ev) for key, ev in _events.items() if key[0] == conv_id]
    for call_id, ev in targets:
        ev.set()
        logger.info(f"[PYEXEC-ABORT] conv={conv_id} call={call_id} -> abort signalled (chat stop)")
    return len(targets)

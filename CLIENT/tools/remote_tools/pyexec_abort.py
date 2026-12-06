"""User-abort registry for running python_exec calls (CLIENT side).

One threading.Event per conversation that currently has a python_exec child
process alive. The orchestrator registers the event right before dispatching
the tool and unregisters it in finally; the tool's subprocess poll loop checks
it every tick and kills the child like a timeout would. The HTTP endpoint
POST /api/abort-python-exec/{conv_id} (app/routers/agent/python_exec_approval.py)
calls signal() from the uvicorn thread -- Event.set() is cross-thread safe, so
no locking beyond the dict itself is needed.
"""

import threading

_lock = threading.Lock()
_events = {}   # conv_id -> threading.Event


def register(conv_id):
    """Create (or replace) the abort event for one conversation. Returns it."""
    ev = threading.Event()
    with _lock:
        _events[conv_id] = ev
    return ev


def signal(conv_id):
    """Set the live abort event for *conv_id*. True when something was aborted."""
    with _lock:
        ev = _events.get(conv_id)
    if ev is None:
        return False
    ev.set()
    return True


def unregister(conv_id, ev=None):
    """Drop the entry -- only when it is still THIS run's event (never clobbers
    a newer run that re-registered under the same conv id)."""
    with _lock:
        cur = _events.get(conv_id)
        if cur is not None and (ev is None or cur is ev):
            del _events[conv_id]

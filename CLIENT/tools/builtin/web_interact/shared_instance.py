"""Shared WebInteract instance for remote tool execution.

When tools are compiled via exec() by RemoteToolOrchestrator, they cannot receive
a 'self' parameter. This module provides a global singleton that all web_interact
tools can import and use instead of 'self'.

CROSS-COPY ANCHOR (reliability -- the 'goto: No page available' bug):
  The CLIENT loader re-executes this source once PER TOOL COMPILATION as a shared_dep
  (install_shared_deps), so a live client process can hold SEVERAL module copies of it,
  each with its own private '_instance'. connect() populated copy #1 while goto()'s
  bound functions closed over copy #2 -- which was empty -- and every tool that tried to
  auto-reconnect hit an unbound name (same-package imports are neutralized by the source
  under a fixed sys.modules key. Every exec'd copy of this file reads/writes that ONE
  anchor, so all tools -- whatever copy they closed over -- always see the same
  WebInteract instance and the same registered connect() function.
"""

import logging
import sys as _sys
import types as _types

logger = logging.getLogger("COOLEMS.Tools.WebInteract")

# Module-level alias (kept for backward compatibility with code that reads it directly).
_instance = None

_ANCHOR_KEY = "_coolems_web_interact_anchor"


def _ensure_anchor():
    """Return the process-wide anchor module (created once, shared by every copy)."""
    m = _sys.modules.get(_ANCHOR_KEY)
    if m is None:
        m = _types.ModuleType(_ANCHOR_KEY)
        m.instance = None      # the ONE WebInteract instance for this process
        m.connect_fn = None    # the compiled connect() tool, registered at its exec time
        _sys.modules[_ANCHOR_KEY] = m
    return m


# Runs once per exec'd copy; idempotent -- later copies reuse the same anchor.
_anchor = _ensure_anchor()

# ── Console / network capture (Phase 3, 2026-12-29) ─────────────────────────────────
# Buffers live on the anchor, not in this module: the loader re-execs shared_instance.py
# once per tool compile, so a module-level list would diverge between copies (the same
# 'goto: No page available' trap as the instance itself). Listeners are attached exactly
# once per Page / Context via id() registries on the anchor -- reconnects and repeated
# ensure_page() calls must never double-register (that duplicated every entry).
CAPTURE_LIMIT = 500  # ring-buffer cap per stream (console and network independently)


def _ensure_capture_state():
    """Create the capture state on the anchor (idempotent across exec'd copies)."""
    if not hasattr(_anchor, "console_messages"):
        _anchor.console_messages = []
        _anchor.network_requests = []
        _anchor._captured_pages = set()     # id(page) already wired
        _anchor._captured_contexts = set()  # id(context) already wired
        _anchor._pending_requests = {}      # id(request) -> network entry awaiting a response
    return _anchor


def _push_capped(buffer, entry):
    buffer.append(entry)
    if len(buffer) > CAPTURE_LIMIT:
        del buffer[:len(buffer) - CAPTURE_LIMIT]


def _timing_values(timing):
    """Playwright Request.timing() values: numeric ms (float/int), dropping the
    unfilled -1 sentinel and anything non-numeric. Real timing dicts have many
    keys; keep the dict bounded to the numeric entries."""
    return {
        key: value for key, value in timing.items()
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value != -1
    }


def _safe_str(value, cap=500):
    """Stringify a captured value defensively; capture handlers must never raise."""
    try:
        text = str(value)
    except Exception:
        return "<unprintable>"
    return text if len(text) <= cap else text[:cap] + "... [truncated]"


def _console_handler(page):
    def _on_console(msg):
        try:
            entry = {"type": msg.type, "text": _safe_str(msg.text), "url": page.url}
            _push_capped(_ensure_capture_state().console_messages, entry)
        except Exception:
            pass  # capture must never break page operation
    return _on_console


def _pageerror_handler(page):
    def _on_pageerror(error):
        try:
            entry = {"type": "pageerror", "text": _safe_str(error), "url": page.url}
            _push_capped(_ensure_capture_state().console_messages, entry)
        except Exception:
            pass
    return _on_pageerror


def _request_handler(page):
    def _on_request(request):
        try:
            state = _ensure_capture_state()
            entry = {
                "method": request.method,
                "url": request.url,
                "resource_type": request.resource_type,
                "status": None,
                "headers": {},
                "timing": {},
                "page_url": page.url,
            }
            _push_capped(state.network_requests, entry)
            state._pending_requests[id(request)] = entry
        except Exception:
            pass
    return _on_request


def _response_handler(page):
    def _on_response(response):
        try:
            state = _ensure_capture_state()
            entry = state._pending_requests.pop(id(response.request), None)
            if entry is None:
                return  # request predates attach (e.g. navigation that started earlier)
            entry["status"] = response.status
            try:
                entry["headers"] = dict(response.headers)
            except Exception:
                entry["headers"] = {}
            try:
                entry["timing"] = _timing_values(response.request.timing())
            except Exception:
                entry["timing"] = {}
        except Exception:
            pass
    return _on_response


def attach_capture_listeners(page):
    """Attach console/pageerror/request/response listeners to *page* (once per page).

    Returns True when newly attached, False when already wired. Call for every page
    after acquire -- including new tabs from context.on('page').
    """
    if page is None:
        return False
    state = _ensure_capture_state()
    if id(page) in state._captured_pages:
        return False
    try:
        page.on("console", _console_handler(page))
        page.on("pageerror", _pageerror_handler(page))
        page.on("request", _request_handler(page))
        page.on("response", _response_handler(page))
    except Exception as e:
        logger.debug(f"attach_capture_listeners: failed for page {page.url}: {e}")
        return False
    state._captured_pages.add(id(page))
    return True


def attach_context_listener(context):
    """Wire context.on('page') so popup/new tabs get capture listeners (once per context)."""
    if context is None:
        return False
    state = _ensure_capture_state()
    if id(context) in state._captured_contexts:
        return False

    def _on_new_page(new_page):
        attach_capture_listeners(new_page)

    try:
        context.on("page", _on_new_page)
    except Exception as e:
        logger.debug(f"attach_context_listener: failed: {e}")
        return False
    state._captured_contexts.add(id(context))
    return True


def attach_capture_for_current():
    """Wire capture for the current instance (wi.context + wi.page). Safe to call often."""
    try:
        wi = get_web_interact()
        if wi is None:
            return False
        attach_context_listener(getattr(wi, "context", None))
        return attach_capture_listeners(getattr(wi, "page", None))
    except Exception:
        return False


def get_console_messages():
    """Copy of the captured console/pageerror buffer (oldest first)."""
    return list(_ensure_capture_state().console_messages)


def get_network_requests():
    """Copy of the captured network buffer (oldest first, headers included)."""
    return list(_ensure_capture_state().network_requests)


def clear_capture_buffers():
    """Empty both capture buffers (listeners stay attached)."""
    state = _ensure_capture_state()
    state.console_messages.clear()
    state.network_requests.clear()
    state._pending_requests.clear()


def get_web_interact():
    """Get or create the global WebInteract instance (anchor-backed,).

        Returns:
            WebInteract instance, or None if not available.
    """
    global _instance

    # Fast path 1: this copy already holds it.
    if _instance is not None:
        return _instance

    # Fast path 2: another exec'd copy of this module created it (the common case on
    # the CLIENT, where each tool compile re-executes this source).
    if getattr(_anchor, "instance", None) is not None:
        _instance = _anchor.instance
        return _instance

    try:
        # Absolute form on purpose: after the CLIENT source transform it becomes
        # 'WI = web_interact.WebInteract', and the sibling module object named
        # 'web_interact' is injected into EVERY exec context of this file (both the
        # shared-module install and the per-tool dep installs). A relative import here
        # would be neutralized to nothing and leave 'WebInteract' unbound in some copies.
        from tools.web_interact import WebInteract as WI
        _instance = WI()  # __init__ calls set_web_interact -> updates the anchor too
        try:
            _ensure_anchor().instance = _instance  # explicit anchor write: never rely on a side effect alone
        except Exception:
            pass
        logger.info("shared_instance: Created new WebInteract singleton")
    except Exception as e:
        logger.warning(f"shared_instance: Could not create WebInteract instance: {e}")
        return None

    return _instance


def set_web_interact(instance):
    """Set the global WebInteract instance (used by __init__.py discovery)."""
    global _instance
    _instance = instance
    try:
        _ensure_anchor().instance = instance
    except Exception:
        pass
    logger.info("shared_instance: WebInteract singleton set externally")


def reset_web_interact():
        """Reset the global instance (for cleanup/reconnection).

        (get_event_loop/close) which was both pointless and unsafe. It now only
        drops the reference -- callers that want a clean browser teardown should
        `await instance.disconnect()` BEFORE resetting.
        also clears the anchor so no copy can resurrect a stale instance.
        """
        global _instance
        if _instance is not None:
            # Best-effort release of playwright state without blocking; real
            # disconnection is an async operation the caller must await first.
            _instance = None
        try:
            _ensure_anchor().instance = None
        except Exception:
            pass
        logger.info("shared_instance: WebInteract singleton reset")


def set_connect_function(fn):
    """Register the compiled connect() tool so sibling tools can trigger (re)connects.

    Called at module level by connect.py right after it is exec'd on the CLIENT.
    Same-package imports are neutralized by the source transform, so ensure_connected /
    ensure_page CANNOT import connect directly -- they resolve it through this anchor
    instead (for the unbound 'do_connect' NameError path).
    """
    try:
        _ensure_anchor().connect_fn = fn
    except Exception as e:
        logger.warning(f"shared_instance: could not register connect function: {e}")


async def do_connect_fallback():
    """Call the registered connect() (if any) and return its result string.

    Used by ensure_connected()/ensure_page() when no live page exists. Returns a
    'Failed to connect...' message instead of raising when connect was never loaded in
    this session -- callers treat any non-success as False/None gracefully.
    """
    import asyncio as _aio

    fn = getattr(_anchor, "connect_fn", None)
    if fn is None:
        return "Failed to connect: connect function not available yet (call the connect tool first)"
    try:
        result = fn()
        if _aio.iscoroutine(result):
            result = await result
        return str(result)
    except Exception as e:
        logger.warning(f"shared_instance: do_connect_fallback raised: {e}")
        return f"Failed to connect: {e}"


async def _acquire_live_page(wi):
    """Best effort: return a LIVE Page from *wi*'s current state, or None.

    Tries in order, because one failed step does not mean the state is unusable:
      1. wi.page still alive            -> fast path (title check)
      2. any other open tab in the same browser/context is alive -> re-acquire it
      3. create a fresh page in the existing context (up to 3 tries with a short
         settle wait -- right after a CDP attach the first new_page() can race the
         target registration)

    A None return means "no usable page from THIS state" -- the caller decides
    whether a full reconnect is warranted. Never raises, never closes anything.
    """
    import asyncio as _aio

    # 1. fast path: existing page still alive
    if wi.page is not None:
        try:
            await wi.page.title()
            return wi.page
        except Exception:
            pass  # page died (crash/navigation) - fall through

    if wi.context is None or getattr(wi, "browser", None) is None:
        return None

    # 2. re-acquire from existing context pages
    try:
        for p in list(wi.context.pages):
            try:
                await p.title()
                wi.page = p
                return p
            except Exception:
                continue
    except Exception as e:
        logger.debug(f"ensure_page: context.pages scan failed: {e}")

    # 3. create a fresh page in the existing context (retried)
    # 2026-11-06 latency fix: the settle wait was a fixed 0.5s per attempt (up to +1.5s on a
    # cold attach). The target-registration race resolves in milliseconds, so 0.15s is enough.
    for _attempt in range(3):
        try:
            wi.page = await wi.context.new_page()
            await wi.page.title()
            return wi.page
        except Exception as e:
            logger.warning(f"ensure_page: could not create new page (attempt {_attempt + 1}/3): {e}")
            await _aio.sleep(0.15)

    return None


async def ensure_page():
        """Ensure a usable Playwright Page exists and return it.
        Handles every known edge case:
          * wi.page already valid           -> fast path (title check)
          * wi.page is None but context has open pages -> re-acquire first live page
          * browser/context gone            -> full reconnect via the registered connect
        """
        wi = get_web_interact()
        if wi is None:
            return None

        p = await _acquire_live_page(wi)
        if p is not None:
            attach_capture_for_current()  # Phase 3: listeners once per page/context
            return p

        # browser/context gone -> full reconnect (connect probes liveness + resets stale state)
        result = await do_connect_fallback()
        if "Failed to connect" in str(result):
            logger.warning(f"ensure_page: reconnect failed: {result}")
            return None

        wi = get_web_interact()
        if wi is None:
            return None
        p = await _acquire_live_page(wi)
        if p is not None:
            attach_capture_for_current()
        return p

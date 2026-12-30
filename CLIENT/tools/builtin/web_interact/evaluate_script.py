"""Evaluate script function - runs JavaScript in the current page (admin only)"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "evaluate_script",
        "description": "Run a JavaScript expression or function in the current page and return its value (JSON, capped at 5000 chars). ADMIN ONLY - arbitrary JS can read the DOM/cookies and submit forms in the real, logged-in Chrome. Prefer get_page_content for reading.",
        "parameters": {
            "type": "object",
            "properties": {
                "script": {"type": "string", "description": "JavaScript to evaluate: an expression ('document.title') or a function string ('() => document.body.innerText.length')."}
            },
            "required": ["script"]
        }
    }
}

import json
import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")

#: Result cap - a page dump must never flood the chat context (get_page_content uses 5k/10k).
_MAX_RESULT_CHARS = 5000


async def evaluate_script(script: str) -> str:
    """Evaluate *script* in the current page and return the capped JSON result.

    Playwright's async Page.evaluate() takes no timeout kwarg in playwright 1.63;
    the page's own default timeout applies.
    """
    from .ensure_connected import ensure_connected
    from .shared_instance import get_web_interact

    if not await ensure_connected():
        return "❌ Not connected to Chrome."

    from .shared_instance import ensure_page
    await ensure_page()  # self-heal: re-acquire or create a live page
    wi = get_web_interact()
    if not wi or wi.page is None:
        return "❌ No page available."
    try:
        value = await wi.page.evaluate(script)
    except Exception as e:
        return f"❌ Evaluate failed: {str(e)}"
    try:
        text = json.dumps(value, default=str)
    except Exception as e:
        return f"❌ Evaluate result could not be serialized: {e}"
    if len(text) > _MAX_RESULT_CHARS:
        text = text[:_MAX_RESULT_CHARS] + "... [truncated]"
    return f"✅ Result:\n{text}"

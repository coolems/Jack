"""Fill function - sets the value of an input/textarea by selector"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "fill",
        "description": "Set the value of an <input> or <textarea> by CSS selector (Playwright selector engines such as 'text=...' also work). Filling never submits a form - pressing Submit is a separate click.",
        "parameters": {
            "type": "object",
            "properties": {
                "selector": {"type": "string", "description": "CSS or Playwright selector for the input to fill."},
                "value": {"type": "string", "description": "Value to set in the input."},
                "timeout": {"type": "integer", "description": "Max wait ms for the element.", "default": 5000}
            },
            "required": ["selector", "value"]
        }
    }
}

import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def fill(selector: str, value: str, timeout: int = 5000) -> str:
    """Set the value of the element matching *selector*."""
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
        await wi.page.locator(selector).fill(value, timeout=timeout)
        return f"✅ Filled: {selector}"
    except Exception as e:
        return f"❌ Fill failed: {str(e)}"

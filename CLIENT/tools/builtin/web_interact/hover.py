"""Hover function - moves the mouse over an element by selector"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "hover",
        "description": "Move the mouse over the element matching the CSS selector (Playwright selector engines such as 'text=...' also work). Useful for revealing menus and tooltips. Does not click.",
        "parameters": {
            "type": "object",
            "properties": {
                "selector": {"type": "string", "description": "CSS or Playwright selector for the element to hover."},
                "timeout": {"type": "integer", "description": "Max wait ms for the element.", "default": 5000}
            },
            "required": ["selector"]
        }
    }
}

import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def hover(selector: str, timeout: int = 5000) -> str:
    """Hover over the element matching *selector*."""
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
        await wi.page.locator(selector).first.hover(timeout=timeout)
        return f"✅ Hovered: {selector}"
    except Exception as e:
        return f"❌ Hover failed: {str(e)}"

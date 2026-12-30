"""Click function - clicks an element by selector on the current page"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "click",
        "description": "Click an element by CSS selector (Playwright selector engines such as 'text=...' or 'role=button' also work). Waits for the element to be actionable. Clicking a Submit button submits the form - no auto-submit, the caller chooses what to click.",
        "parameters": {
            "type": "object",
            "properties": {
                "selector": {"type": "string", "description": "CSS or Playwright selector for the element to click."},
                "button": {"type": "string", "description": "Mouse button: left, right, or middle.", "default": "left"},
                "timeout": {"type": "integer", "description": "Max wait ms for the element.", "default": 5000}
            },
            "required": ["selector"]
        }
    }
}

import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def click(selector: str, button: str = "left", timeout: int = 5000) -> str:
    """Click the element matching *selector*."""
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
        await wi.page.click(selector, button=button, timeout=timeout)
        return f"✅ Clicked: {selector}"
    except Exception as e:
        return f"❌ Click failed: {str(e)}"

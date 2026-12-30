"""Wait for function - waits for an element state, a text, or a load state"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "wait_for",
        "description": "Wait for a selector to reach a state ('visible', 'attached', 'hidden', 'detached'), for text to appear on the page, or for a page load state ('domcontentloaded', 'load', 'networkidle'). Provide one of selector, text, or load_state.",
        "parameters": {
            "type": "object",
            "properties": {
                "selector": {"type": "string", "description": "CSS selector to wait for."},
                "state": {"type": "string", "description": "Element state: visible, attached, hidden, or detached.", "default": "visible"},
                "text": {"type": "string", "description": "Text that must appear on the page."},
                "load_state": {"type": "string", "description": "Page load state: domcontentloaded, load, or networkidle."},
                "timeout": {"type": "integer", "description": "Max wait ms.", "default": 5000}
            },
            "required": []
        }
    }
}

import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def wait_for(selector: str = None, state: str = "visible", text: str = None,
                   load_state: str = None, timeout: int = 5000) -> str:
    """Wait for one condition: an element *state*, visible *text*, or *load_state*."""
    modes = sum(1 for mode in (selector, text, load_state) if mode)
    if modes != 1:
        return "❌ Provide exactly one of selector, text, or load_state."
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
        if selector:
            await wi.page.wait_for_selector(selector, state=state, timeout=timeout)
            return f"✅ Selector '{selector}' reached state '{state}'."
        if text:
            await wi.page.get_by_text(text).first.wait_for(state="visible", timeout=timeout)
            return f"✅ Text appeared: {text}"
        await wi.page.wait_for_load_state(load_state, timeout=timeout)
        return f"✅ Load state reached: {load_state}"
    except Exception as e:
        return f"❌ Wait failed: {str(e)}"

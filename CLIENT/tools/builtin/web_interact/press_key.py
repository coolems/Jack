"""Press key function - presses one key or a chord on the focused element"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "press_key",
        "description": "Press a key (e.g. 'Enter', 'Tab', 'Escape') or a chord (e.g. 'Control+A', 'Shift+Tab') on the focused element. Pressing Enter in a form can submit it - the caller chooses the key.",
        "parameters": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Key name or chord, e.g. 'Enter' or 'Control+A'."}
            },
            "required": ["key"]
        }
    }
}

import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def press_key(key: str) -> str:
    """Press *key* (or a chord) on the focused element.

    Keyboard.press() has no timeout kwarg in playwright 1.63 (only delay).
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
        await wi.page.keyboard.press(key)
        return f"✅ Pressed key: {key}"
    except Exception as e:
        return f"❌ Press key failed: {str(e)}"

"""Type text function - types into whatever field currently has focus"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "type_text",
        "description": "Type text with the keyboard into the currently focused element. Focus the target first with click() or wait_for(). Does not press Enter or submit anything.",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to type."},
                "delay": {"type": "integer", "description": "Milliseconds to pause between key presses.", "default": 0}
            },
            "required": ["text"]
        }
    }
}

import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def type_text(text: str, delay: int = 0) -> str:
    """Type *text* into the focused element."""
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
        await wi.page.keyboard.type(text, delay=delay)
        return f"✅ Typed {len(text)} character(s)."
    except Exception as e:
        return f"❌ Type failed: {str(e)}"

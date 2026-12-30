"""Switch page function - makes an existing tab the current page"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "switch_page",
        "description": "Make an existing tab (by index from list_pages()) the current page. Never opens or closes a tab.",
        "parameters": {
            "type": "object",
            "properties": {
                "index": {"type": "integer", "description": "Zero-based tab index from list_pages()."}
            },
            "required": ["index"]
        }
    }
}

import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def switch_page(index: int) -> str:
    """Make the tab at *index* the current page."""
    from .ensure_connected import ensure_connected
    from .shared_instance import get_web_interact

    if not await ensure_connected():
        return "❌ Not connected to Chrome."

    from .shared_instance import ensure_page
    await ensure_page()  # self-heal: re-acquire or create a live page
    wi = get_web_interact()
    if not wi or not wi.context:
        return "❌ No page available."
    pages = list(wi.context.pages)
    if index < 0 or index >= len(pages):
        return f"❌ No tab at index {index} ({len(pages)} open). Use list_pages() to see them."
    wi.page = pages[index]
    try:
        title = await wi.page.title()
    except Exception:
        title = ""
    return f"✅ Switched to tab {index}: {title}\n🔗 URL: {wi.page.url}"

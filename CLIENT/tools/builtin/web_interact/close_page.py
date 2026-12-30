"""Close page function - closes one tab, never the only one"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "close_page",
        "description": "Close one tab by index (default: the current tab). Refuses to close the only open tab. If the current tab is closed, a live tab is re-acquired as current.",
        "parameters": {
            "type": "object",
            "properties": {
                "index": {"type": "integer", "description": "Zero-based tab index from list_pages(). Defaults to the current tab."}
            },
            "required": []
        }
    }
}

import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def close_page(index: int = None) -> str:
    """Close the tab at *index* (or the current tab when omitted)."""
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
    if len(pages) <= 1:
        return "❌ Refusing to close the only open tab."
    if index is None:
        target = wi.page
        if target not in pages:
            return "❌ Current page is not in the open tab list."
    else:
        if index < 0 or index >= len(pages):
            return f"❌ No tab at index {index} ({len(pages)} open). Use list_pages() to see them."
        target = pages[index]
    try:
        await target.close()
    except Exception as e:
        return f"❌ Close page failed: {str(e)}"
    was_current = target is wi.page
    if was_current:
        wi.page = None
        await ensure_page()
    message = f"✅ Closed tab ({len(pages) - 1} remaining)."
    if was_current and wi.page is not None:
        message += f" Current tab re-acquired: {wi.page.url}"
    return message

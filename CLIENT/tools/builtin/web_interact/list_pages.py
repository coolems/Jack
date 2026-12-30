"""List pages function - enumerates open tabs in the shared browser context"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "list_pages",
        "description": "List all open tabs in the shared Chrome context: index, title, URL, and which one is current. Use switch_page() to change the current tab.",
        "parameters": {"type": "object", "properties": {}, "required": []}
    }
}

import json
import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def list_pages() -> str:
    """List open tabs, marking the current one."""
    from .ensure_connected import ensure_connected
    from .shared_instance import get_web_interact

    if not await ensure_connected():
        return "❌ Not connected to Chrome."

    from .shared_instance import ensure_page
    await ensure_page()  # self-heal: re-acquire or create a live page
    wi = get_web_interact()
    if not wi or not wi.context:
        return "❌ No page available."
    pages = []
    for index, page in enumerate(list(wi.context.pages)):
        try:
            title = await page.title()
        except Exception:
            title = ""
        pages.append({"index": index, "title": title, "url": page.url, "current": page is wi.page})
    current_index = next((entry["index"] for entry in pages if entry["current"]), -1)
    return json.dumps({"success": True, "current_index": current_index, "pages": pages}, indent=2)

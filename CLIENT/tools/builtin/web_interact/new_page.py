"""New page function - opens a fresh tab and makes it current"""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "new_page",
        "description": "Open a new tab in the shared Chrome context and make it the current page. Existing tabs are untouched.",
        "parameters": {"type": "object", "properties": {}, "required": []}
    }
}

import logging

logger = logging.getLogger("COOLEMS.Tools.WebInteract")


async def new_page() -> str:
    """Open a new tab and make it the current page."""
    from .ensure_connected import ensure_connected
    from .shared_instance import attach_capture_for_current, get_web_interact

    if not await ensure_connected():
        return "❌ Not connected to Chrome."

    wi = get_web_interact()
    if not wi or not wi.context:
        return "❌ No page available."
    try:
        wi.page = await wi.context.new_page()
        # Capture listeners directly, not only via context.on('page'): ensure_connected()
        # alone does not install that hook, so a new tab could otherwise go unrecorded.
        attach_capture_for_current()
        return f"✅ New tab opened.\n📄 Title: {await wi.page.title()}\n🔗 URL: {wi.page.url}"
    except Exception as e:
        return f"❌ New page failed: {str(e)}"
